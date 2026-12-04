"""Business logic — ports of the web Controllers + Services.

Ownership scoping: every query is scoped by user_id exactly as the
web repositories do (a second user sees empty lists / not-found, never
another user's rows). Campaign lifecycle mirrors
CampaignLifecycleService; queue/recipient rules mirror QueueService.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

from .config import ATTACHMENTS_DIR, load_settings
from .csv_import import is_valid_email, sanitize_export_cell
from .personalization import render, variables_for_contact
from .security import decrypt_secret, encrypt_secret
from .smtp_sender import SmtpPool, validate_server_input

NOW = "CURRENT_TIMESTAMP"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

CAMPAIGN_STATUSES = ["draft", "scheduled", "queued", "running",
                     "paused", "completed", "cancelled", "failed"]
RECIPIENT_STATUSES = ["pending", "submitted", "sent", "delivered",
                      "deferred", "bounced", "blocked", "unsubscribed", "failed"]
CONTACT_STATUSES = ["subscribed", "unsubscribed", "bounced", "blocked"]
ALLOWED_ATTACHMENT_MIMES = {
    "application/pdf", "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "text/csv", "text/plain", "image/png", "image/jpeg", "image/gif",
    "application/zip",
}
ALLOWED_ATTACHMENT_EXTS = {".pdf", ".doc", ".docx", ".xls", ".xlsx",
                           ".csv", ".txt", ".png", ".jpg", ".jpeg", ".gif", ".zip"}


def _row(conn, sql, params=()):
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def _rows(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params)]


def _audit(conn, user_id, action, entity_type=None, entity_id=None, meta=None):
    conn.execute(
        "INSERT INTO audit_logs (user_id, action, entity_type, entity_id, metadata)"
        " VALUES (?,?,?,?,?)",
        (user_id, action, entity_type, entity_id,
         json.dumps(meta) if meta else None))


# ================================================================ dashboard
def dashboard_summary(conn, user_id: int) -> dict:
    c = conn.execute(
        "SELECT COUNT(*) total,"
        " SUM(status IN ('queued','running')) running,"
        " SUM(status='completed') completed, SUM(status='draft') draft,"
        " SUM(total_recipients) total_recipients,"
        " SUM(submitted_count) submitted, SUM(failed_count) failed,"
        " SUM(bounced_count) bounced, SUM(delivered_count) delivered FROM campaigns WHERE user_id=?",
        (user_id,)).fetchone()
    total = c[4] or 0
    submitted = c[5] or 0
    delivered = c[8] or 0
    return {
        "total": c[0] or 0, "running": c[1] or 0, "completed": c[2] or 0,
        "draft": c[3] or 0, "total_recipients": total,
        "submitted": submitted, "failed": c[6] or 0, "bounced": c[7] or 0,
        "delivered": delivered,
        # Web CampaignRepository::summaryForUser: delivery_rate =
        # delivered / submitted, null when submitted == 0.
        "delivery_rate": round(100.0 * delivered / submitted, 1) if submitted else None,
    }


def recent_campaigns(conn, user_id: int, limit: int = 5):
    """Web: CampaignRepository::recentForUser — limit 5, ORDER BY created_at."""
    return _rows(conn,
                 "SELECT * FROM campaigns WHERE user_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
                 (user_id, limit))


def analytics_summary(conn, user_id: int) -> dict:
    """Local analytics (web Phase 8 webhooks not built; counts come from
    campaign_recipients / email_jobs, i.e. real local data only)."""
    r = conn.execute(
        "SELECT cr.status, COUNT(*) n FROM campaign_recipients cr"
        " JOIN campaigns c ON c.id=cr.campaign_id WHERE c.user_id=?"
        " GROUP BY cr.status", (user_id,)).fetchall()
    by_status = {row[0]: row[1] for row in r}
    total = sum(by_status.values())
    per_campaign = _rows(conn,
                         "SELECT c.id, c.name, c.status, c.total_recipients,"
                         " c.sent_count, c.failed_count, c.delivered_count,"
                         " c.bounced_count FROM campaigns c WHERE c.user_id=?"
                         " ORDER BY c.updated_at DESC", (user_id,))
    return {"total": total, "by_status": by_status,
            "sent": by_status.get("sent", 0) + by_status.get("delivered", 0),
            "delivered": by_status.get("delivered", 0),
            "failed": by_status.get("failed", 0),
            "bounced": by_status.get("bounced", 0),
            "pending": by_status.get("pending", 0),
            "per_campaign": per_campaign}


# ================================================================ contacts
def list_contacts(conn, user_id, search="", status="", limit=500, list_id=None,
                  offset=0):
    """Web: GET /api/contacts/list.php — q/status/list_id filters, 25/page.
    Desktop default limit 500 keeps the table usable; callers needing a
    page pass limit=25 + offset. An invalid status is ignored (web
    ContactRepository validates against the enum the same way)."""
    sql = "SELECT * FROM contacts WHERE user_id=?"
    params: list = [user_id]
    if list_id:
        sql += (" AND id IN (SELECT contact_id FROM contact_list_members"
                " WHERE list_id=?)")
        params.append(list_id)
    if search:
        sql += " AND (email LIKE ? OR first_name LIKE ? OR last_name LIKE ?)"
        params += [f"%{search}%"] * 3
    if status in CONTACT_STATUSES:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
    params += [limit, offset]
    return _rows(conn, sql, params)


def count_contacts(conn, user_id, search="", status="", list_id=None):
    sql = "SELECT COUNT(*) FROM contacts WHERE user_id=?"
    params: list = [user_id]
    if list_id:
        sql += (" AND id IN (SELECT contact_id FROM contact_list_members"
                " WHERE list_id=?)")
        params.append(list_id)
    if search:
        sql += " AND (email LIKE ? OR first_name LIKE ? OR last_name LIKE ?)"
        params += [f"%{search}%"] * 3
    if status in CONTACT_STATUSES:
        sql += " AND status=?"
        params.append(status)
    return conn.execute(sql, params).fetchone()[0]


def create_contact(conn, user_id, email, first_name=None, last_name=None,
                   status="subscribed", custom_data=None, list_id=None,
                   new_list_name=None):
    """Web: POST /api/contacts/create.php (ContactController::create).
    - custom_data keys are any valid variable name (letters, numbers
      and underscores, starting with a letter), each <= 1000 chars.
    - first/last names are trimmed to 100 chars.
    - status is NOT a web create field: a suppressed email is created
      unsubscribed, otherwise subscribed (ContactService::create).
    - list_id: the new contact is added to that list.
    - new_list_name: a list by that name is created first (409 if it
      already exists); the contact goes into the new list.
    - an existing contact + a list: no error — the existing contact is
      added to the list (web returns already_exists=true). Only a
      duplicate with NO list is an error."""
    email = (email or "").strip().lower()
    if not is_valid_email(email):
        return False, "Enter a valid email address.", None
    first_name = (first_name or "").strip()[:100] or None
    last_name = (last_name or "").strip()[:100] or None
    custom = {}
    for key, value in (custom_data or {}).items():
        if not re.match(r"^[a-z_][a-z0-9_]*$", str(key)):
            return False, "Variable names must start with a letter and contain only letters, numbers and underscores.", None
        # Web coerces scalar values to strings; only non-scalars are rejected.
        if value is None or isinstance(value, (dict, list)):
            return False, "Variable values must be text.", None
        value = str(value).strip()
        if len(value) > 1000:
            return False, "Each personalization variable must be at most 1000 characters.", None
        if value:
            custom[key] = value
    # Resolve the destination list first (web validates it before the
    # duplicate check, so a bad list never silently drops the contact).
    target_list_id = None
    if new_list_name is not None:
        name = new_list_name.strip()
        if not name or len(name) > 190:
            return False, "Enter a list name up to 190 characters.", None
        existing_list = _row(conn, "SELECT * FROM contact_lists WHERE user_id=? AND name=?",
                             (user_id, name))
        if existing_list:
            return False, "A list with this name already exists. Select the existing list instead.", None
        target_list_id = create_contact_list(conn, user_id, name)[2]
    elif list_id:
        if not _row(conn, "SELECT * FROM contact_lists WHERE id=? AND user_id=?",
                    (list_id, user_id)):
            return False, "Selected list was not found.", None
        target_list_id = list_id
    existing = _row(conn, "SELECT * FROM contacts WHERE user_id=? AND email=?",
                    (user_id, email))
    if existing:
        if target_list_id is None:
            return False, "A contact with this email already exists. Choose a list to add the existing contact to it.", None
        _ok, msg, n = add_members(conn, user_id, target_list_id, [existing["id"]])
        if n > 0:
            return True, "Existing contact added to the selected list.", existing["id"]
        return True, "This contact is already in the selected list.", existing["id"]
    # Web: status is NOT a create field — a suppressed email is created
    # unsubscribed, otherwise subscribed (ContactService::create). The
    # caller-supplied `status` argument is ignored on purpose.
    status = "unsubscribed" if is_suppressed(conn, user_id, email) else "subscribed"
    cur = conn.execute(
        "INSERT INTO contacts (user_id, email, first_name, last_name, status,"
        " custom_data, consent_source, consent_timestamp)"
        " VALUES (?,?,?,?,?,?,'manual_entry',CURRENT_TIMESTAMP)",
        (user_id, email, first_name, last_name, status,
         json.dumps(custom) if custom else None))
    contact_id = cur.lastrowid
    if target_list_id is not None:
        conn.execute(
            "INSERT OR IGNORE INTO contact_list_members (list_id, contact_id)"
            " VALUES (?,?)", (target_list_id, contact_id))
    conn.commit()
    if target_list_id is not None:
        return True, "Contact added to the selected list.", contact_id
    return True, "Contact created.", contact_id


def known_variables(conn, user_id) -> list[str]:
    """Distinct custom variable names across the user's contacts, for
    the {{variable}} hints in the template and campaign forms."""
    keys = set()
    for (raw,) in conn.execute(
            "SELECT custom_data FROM contacts WHERE user_id=? AND custom_data IS NOT NULL",
            (user_id,)):
        try:
            data = json.loads(raw)
        except Exception:
            continue
        if isinstance(data, dict):
            keys.update(str(k) for k in data)
    return sorted(keys)


def update_contact(conn, user_id, contact_id, **fields):
    """Web: POST /api/contacts/update.php — email is NOT editable (the
    web edit form disables it); only first_name (<=100), last_name
    (<=100) and status change."""
    contact = _row(conn, "SELECT * FROM contacts WHERE id=? AND user_id=?",
                   (contact_id, user_id))
    if not contact:
        return False, "Contact not found."
    email = contact["email"]
    status = fields.get("status") or contact["status"]
    if status not in CONTACT_STATUSES:
        return False, "Invalid contact status."
    old_status = contact["status"]
    new_first = ((fields["first_name"] or "").strip()[:100] or None
                 if "first_name" in fields else contact["first_name"])
    new_last = ((fields["last_name"] or "").strip()[:100] or None
                if "last_name" in fields else contact["last_name"])
    new_custom = contact["custom_data"]
    if "custom_data" in fields:
        data = fields["custom_data"]
        new_custom = json.dumps(data) if data else None
    if (new_first == contact["first_name"] and new_last == contact["last_name"]
            and status == old_status and new_custom == contact["custom_data"]):
        return True, "No changes were made."
    conn.execute(
        "UPDATE contacts SET first_name=?, last_name=?, status=?, custom_data=?,"
        " updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (new_first, new_last, status, new_custom, contact_id))
    # ContactService::update keeps status <-> unsubscribe_list in sync both ways.
    if status in ("unsubscribed", "bounced", "blocked") and old_status == "subscribed":
        conn.execute(
            "INSERT OR IGNORE INTO unsubscribe_list (user_id, email, reason, source)"
            " VALUES (?,?,?, 'manual')",
            (user_id, email, f"Marked {status} via contact edit"))
    elif status == "subscribed" and old_status != "subscribed":
        conn.execute("DELETE FROM unsubscribe_list WHERE user_id=? AND email=?",
                     (user_id, email))
    conn.commit()
    return True, "Contact updated."


def delete_contact(conn, user_id, contact_id):
    conn.execute("DELETE FROM contact_list_members WHERE contact_id=?",
                 (contact_id,))
    cur = conn.execute("DELETE FROM contacts WHERE id=? AND user_id=?",
                       (contact_id, user_id))
    conn.commit()
    return cur.rowcount > 0


def delete_many_contacts(conn, user_id, ids):
    """Web: POST /api/contacts/delete-many.php — 1–500 ids, all must be
    integers > 0, one DELETE … IN (…) returning the deleted count."""
    clean = []
    for cid in ids or []:
        try:
            n = int(cid)
        except (TypeError, ValueError):
            return 0
        if n <= 0:
            return 0
        clean.append(n)
    if not clean or len(clean) > 500:
        return 0
    placeholders = ",".join("?" * len(clean))
    cur = conn.execute(
        f"DELETE FROM contacts WHERE user_id=? AND id IN ({placeholders})",
        [user_id, *clean])
    conn.execute(
        f"DELETE FROM contact_list_members WHERE contact_id IN ({placeholders})",
        clean)
    conn.commit()
    return cur.rowcount


def _contact_export_rows(conn, user_id):
    """All contacts for export: header plus sanitised rows."""
    headers = ["email", "first_name", "last_name", "status", "created_at"]
    cur = conn.execute(
        "SELECT email, first_name, last_name, status, created_at"
        " FROM contacts WHERE user_id=? ORDER BY created_at DESC, id DESC",
        (user_id,))
    rows = [[sanitize_export_cell(r["email"]),
             sanitize_export_cell(r["first_name"]),
             sanitize_export_cell(r["last_name"]),
             sanitize_export_cell(r["status"]),
             sanitize_export_cell(r["created_at"])] for r in cur]
    return headers, rows


def export_contacts(conn, user_id, path) -> int:
    """Export all contacts to .csv or .xlsx, by file extension."""
    from .spreadsheet import write_xlsx
    headers, rows = _contact_export_rows(conn, user_id)
    if path.lower().endswith(".xlsx"):
        write_xlsx(path, headers, rows)
    else:
        import csv
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(headers)
            w.writerows(rows)
    return len(rows)


def export_contacts_csv(conn, user_id, path) -> int:
    """Web: ContactService::streamExport — ALL contacts, streamed (no
    row cap); columns email,first_name,last_name,status,created_at."""
    return export_contacts(conn, user_id, path)


def is_suppressed(conn, user_id, email) -> bool:
    return conn.execute(
        "SELECT 1 FROM unsubscribe_list WHERE email=? AND (user_id IS NULL OR user_id=?)",
        (email.lower(), user_id)).fetchone() is not None


def eligible_for_list(conn, list_id, user_id):
    """subscribed AND not in unsubscribe_list (web defence-in-depth)."""
    return _rows(conn,
                 "SELECT c.* FROM contacts c"
                 " JOIN contact_list_members m ON m.contact_id=c.id"
                 " WHERE m.list_id=? AND c.user_id=? AND c.status='subscribed'"
                 " AND NOT EXISTS (SELECT 1 FROM unsubscribe_list u WHERE u.email=c.email"
                 "   AND (u.user_id IS NULL OR u.user_id=?))"
                 " ORDER BY c.id",
                 (list_id, user_id, user_id))


# ============================================================= contact lists
def list_contact_lists(conn, user_id):
    return _rows(conn,
                 "SELECT l.*, (SELECT COUNT(*) FROM contact_list_members m"
                 " WHERE m.list_id=l.id) member_count FROM contact_lists l"
                 " WHERE l.user_id=? ORDER BY l.created_at DESC, l.id DESC", (user_id,))


def create_contact_list(conn, user_id, name, description=None):
    """Web ContactListController::create — name required ≤190,
    description ≤500, 409 on duplicate name (also enforced by the
    UNIQUE index added in database.init_db)."""
    name = (name or "").strip()
    if not name:
        return False, "List name is required.", None
    if len(name) > 190:
        return False, "List name must be at most 190 characters.", None
    if description and len(description) > 500:
        return False, "Description must be at most 500 characters.", None
    if _row(conn, "SELECT * FROM contact_lists WHERE user_id=? AND name=?",
            (user_id, name)):
        return False, "A list with this name already exists.", None
    try:
        cur = conn.execute(
            "INSERT INTO contact_lists (user_id, name, description) VALUES (?,?,?)",
            (user_id, name, description or None))
    except Exception:
        return False, "A list with this name already exists.", None
    conn.commit()
    return True, "List created.", cur.lastrowid


def update_contact_list(conn, user_id, list_id, name, description=None):
    name = (name or "").strip()
    if not name:
        return False, "List name is required."
    if len(name) > 190:
        return False, "List name must be at most 190 characters."
    if description and len(description) > 500:
        return False, "Description must be at most 500 characters."
    clash = _row(conn, "SELECT * FROM contact_lists WHERE user_id=? AND name=? AND id<>?",
                 (user_id, name, list_id))
    if clash:
        return False, "A list with this name already exists."
    cur = conn.execute(
        "UPDATE contact_lists SET name=?, description=?, updated_at=CURRENT_TIMESTAMP"
        " WHERE id=? AND user_id=?", (name, description or None, list_id, user_id))
    conn.commit()
    return (True, "List updated.") if cur.rowcount else (False, "List not found.")


def delete_contact_list(conn, user_id, list_id):
    conn.execute("DELETE FROM contact_list_members WHERE list_id=?", (list_id,))
    cur = conn.execute("DELETE FROM contact_lists WHERE id=? AND user_id=?",
                       (list_id, user_id))
    conn.commit()
    return cur.rowcount > 0


def list_members(conn, user_id, list_id):
    lst = _row(conn, "SELECT * FROM contact_lists WHERE id=? AND user_id=?",
               (list_id, user_id))
    if not lst:
        return None, []
    return lst, _rows(conn,
                      "SELECT c.* FROM contacts c JOIN contact_list_members m"
                      " ON m.contact_id=c.id WHERE m.list_id=? ORDER BY c.email",
                      (list_id,))


def add_members(conn, user_id, list_id, contact_ids):
    lst = _row(conn, "SELECT * FROM contact_lists WHERE id=? AND user_id=?",
               (list_id, user_id))
    if not lst:
        return False, "List not found.", 0
    n = 0
    for cid in contact_ids:
        ok = conn.execute("SELECT 1 FROM contacts WHERE id=? AND user_id=?",
                          (cid, user_id)).fetchone()
        if ok:
            cur = conn.execute(
                "INSERT OR IGNORE INTO contact_list_members (list_id, contact_id)"
                " VALUES (?,?)", (list_id, cid))
            n += cur.rowcount
    conn.commit()
    return True, f"{n} member(s) added.", n


def remove_member(conn, user_id, list_id, contact_id):
    if not _row(conn, "SELECT * FROM contact_lists WHERE id=? AND user_id=?",
                (list_id, user_id)):
        return False
    cur = conn.execute(
        "DELETE FROM contact_list_members WHERE list_id=? AND contact_id=?",
        (list_id, contact_id))
    conn.commit()
    return cur.rowcount > 0


# ================================================================ templates
def list_templates(conn, user_id):
    return _rows(conn, "SELECT * FROM email_templates WHERE user_id=?"
                       " ORDER BY updated_at DESC, id DESC", (user_id,))


def create_template(conn, user_id, name, subject=None, html_body=None,
                    plain_text_body=None):
    """Web TemplateController::create — name required ≤190, html_body
    required, 409 on duplicate name."""
    name = (name or "").strip()
    if not name:
        return False, "Template name is required.", None
    if len(name) > 190:
        return False, "Template name must be at most 190 characters.", None
    if not (html_body or "").strip():
        return False, "HTML body is required.", None
    if _row(conn, "SELECT * FROM email_templates WHERE user_id=? AND name=?",
            (user_id, name)):
        return False, "A template with this name already exists.", None
    try:
        cur = conn.execute(
            "INSERT INTO email_templates (user_id, name, subject, html_body, plain_text_body)"
            " VALUES (?,?,?,?,?)",
            (user_id, name, subject, html_body, plain_text_body))
    except Exception:
        return False, "A template with this name already exists.", None
    conn.commit()
    return True, "Template created.", cur.lastrowid


def update_template(conn, user_id, template_id, name, subject, html_body,
                    plain_text_body):
    name = (name or "").strip()
    if not name:
        return False, "Template name is required."
    if len(name) > 190:
        return False, "Template name must be at most 190 characters."
    if not (html_body or "").strip():
        return False, "HTML body is required."
    clash = _row(conn, "SELECT * FROM email_templates WHERE user_id=? AND name=? AND id<>?",
                 (user_id, name, template_id))
    if clash:
        return False, "A template with this name already exists."
    cur = conn.execute(
        "UPDATE email_templates SET name=?, subject=?, html_body=?,"
        " plain_text_body=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?",
        (name, subject, html_body, plain_text_body, template_id, user_id))
    conn.commit()
    return (True, "Template updated.") if cur.rowcount else (False, "Template not found.")


def duplicate_template(conn, user_id, template_id):
    """Web TemplateController::duplicate — "<name> (Copy)", then
    " (Copy) 2", " (Copy) 3"… until the name is unique."""
    t = _row(conn, "SELECT * FROM email_templates WHERE id=? AND user_id=?",
             (template_id, user_id))
    if not t:
        return False, "Template not found.", None
    base = f"{t['name']} (Copy)"
    name, n = base, 2
    while _row(conn, "SELECT * FROM email_templates WHERE user_id=? AND name=?",
               (user_id, name)):
        name = f"{base} {n}"
        n += 1
    return create_template(conn, user_id, name, t["subject"],
                           t["html_body"], t["plain_text_body"])


def delete_template(conn, user_id, template_id):
    conn.execute("DELETE FROM campaign_templates WHERE template_id=?",
                 (template_id,))
    cur = conn.execute("DELETE FROM email_templates WHERE id=? AND user_id=?",
                       (template_id, user_id))
    conn.commit()
    return cur.rowcount > 0


def campaign_template_pool(conn, campaign_id):
    """Templates attached to a campaign for rotation, in attach order.
    The JOIN drops templates deleted since they were attached."""
    return _rows(conn,
                 "SELECT t.* FROM email_templates t"
                 " JOIN campaign_templates ct ON ct.template_id=t.id"
                 " WHERE ct.campaign_id=? ORDER BY t.id", (campaign_id,))


def list_campaign_templates(conn, user_id, campaign_id):
    if not get_campaign(conn, user_id, campaign_id):
        return []
    return campaign_template_pool(conn, campaign_id)


def set_campaign_templates(conn, user_id, campaign_id, template_ids):
    """Replace a campaign's rotation pool. Draft/paused only (same rule
    as editing the campaign); every template must belong to the user.
    An empty pool means the campaign uses its own body."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] not in ("draft", "paused"):
        return False, "Templates can only be changed while the campaign is a draft or paused."
    unique = []
    for tid in (template_ids or []):
        tid = int(tid)
        if tid not in unique:
            unique.append(tid)
    for tid in unique:
        if not _row(conn, "SELECT * FROM email_templates WHERE id=? AND user_id=?",
                    (tid, user_id)):
            return False, "One of the selected templates was not found."
    conn.execute("DELETE FROM campaign_templates WHERE campaign_id=?", (campaign_id,))
    for tid in unique:
        conn.execute("INSERT INTO campaign_templates (campaign_id, template_id)"
                     " VALUES (?,?)", (campaign_id, tid))
    conn.commit()
    if not unique:
        return True, "Template rotation off — the campaign will use its own body."
    return True, f"{len(unique)} template(s) will rotate randomly for this campaign."


# ================================================================ campaigns
def _active_server_ids(conn, user_id, preferred_id=None) -> list:
    """ProviderSettingsService::activeServerIds — if the user has ANY
    active own servers, the pool is own-only; otherwise the shared/global
    pool. Preferred server first, then least-recently-used (last_used_at
    NULL first, ASC), matching SmtpServerRepository::activeIds."""
    own = _rows(conn,
                "SELECT id FROM smtp_servers WHERE status='active'"
                " AND owner_user_id=? ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END,"
                " last_used_at IS NOT NULL, last_used_at ASC, id ASC",
                (user_id, preferred_id or 0))
    if own:
        return [r["id"] for r in own]
    glob = _rows(conn,
                 "SELECT id FROM smtp_servers WHERE status='active'"
                 " AND owner_user_id IS NULL ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END,"
                 " last_used_at IS NOT NULL, last_used_at ASC, id ASC",
                 (preferred_id or 0,))
    return [r["id"] for r in glob]


def _clamp_interval_seconds(value) -> int:
    try:
        return max(30, min(int(value or 30), 86400))
    except (TypeError, ValueError):
        return 30


def _clamp_batch_size(value) -> int:
    try:
        return max(1, min(int(value or 1), 200))
    except (TypeError, ValueError):
        return 1


def _reschedule_pending(conn, campaign_id, user_id, interval_seconds, batch_size,
                        server_ids):
    """EmailJobRepository::reschedulePending — rebuild the remaining send
    slots after resume: jobs are re-staggered in waves of
    len(server_ids) * batch_size, each wave `interval` seconds after the
    previous, never earlier than their current available_at (so an
    overdue job sends once now, then the pace resumes — no catch-up burst).
    Assigned SMTP rotates round-robin per batch within each wave."""
    interval = _clamp_interval_seconds(interval_seconds)
    batch = _clamp_batch_size(batch_size)
    servers = [s for s in (server_ids or []) if s]
    if not servers:
        servers = [None]
    jobs = _rows(conn,
                 "SELECT id, available_at FROM email_jobs WHERE campaign_id=?"
                 " AND status='pending' AND pacing_reserved=0 ORDER BY id",
                 (campaign_id,))
    now = datetime.now(timezone.utc)
    jobs_per_interval = len(servers) * batch
    for index, job in enumerate(jobs):
        wave = index // jobs_per_interval
        within = index % jobs_per_interval
        smtp_index = within // batch
        delay = wave * interval
        new_at = now + timedelta(seconds=delay)
        cur = datetime.strptime(job["available_at"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc) if job.get("available_at") else now
        available = max(cur, new_at).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE email_jobs SET smtp_server_id=?, available_at=?"
            " WHERE id=? AND status='pending' AND pacing_reserved=0",
            (servers[smtp_index], available, job["id"]))
    conn.commit()


def _validate_delivery_settings(conn, user_id, data: dict) -> str | None:
    """CampaignService::resolveDeliverySettings — interval must be
    30–86400, batch 1–200, and a preferred SMTP server (if any) must be
    active in the user's pool; otherwise the web error is
    'Choose an active SMTP server and valid sending pace.'"""
    try:
        interval = int(data.get("send_interval_seconds") or 30)
        batch = int(data.get("batch_size") or 1)
    except (TypeError, ValueError):
        return "Send interval must be 30–86400 seconds and batch size 1–200."
    if not (30 <= interval <= 86400) or not (1 <= batch <= 200):
        return "Send interval must be 30–86400 seconds and batch size 1–200."
    smtp_id = data.get("smtp_server_id")
    if smtp_id:
        if int(smtp_id) not in _active_server_ids(conn, user_id, int(smtp_id)):
            return "The selected SMTP server is not active in your pool."
    return None


def validate_campaign(data: dict) -> str | None:
    """CampaignService::validate — name<=190, subject<=255 required,
    sender_name<=150, html_body required. sender_email is no longer
    collected at all (the mail goes out from the SMTP server's own
    identity); a legacy stored value is still format-checked if present."""
    if not (data.get("name") or "").strip():
        return "Campaign name is required."
    if len(data["name"]) > 190:
        return "Campaign name must be at most 190 characters."
    if not (data.get("subject") or "").strip():
        return "Subject is required."
    if len(data["subject"]) > 255:
        return "Subject must be at most 255 characters."
    if len(data.get("sender_name") or "") > 150:
        return "Sender name must be at most 150 characters."
    sender_email = data.get("sender_email") or ""
    if sender_email and (not EMAIL_RE.match(sender_email) or len(sender_email) > 190):
        return "Sender email is not a valid email address."
    if not (data.get("html_body") or "").strip():
        return "HTML body is required."
    return None


def list_campaigns(conn, user_id, page=None, per_page=25):
    """Web list.php: paginated, page/per_page (default 25). page=None
    returns all rows (backwards-compatible for existing callers)."""
    sql = ("SELECT * FROM campaigns WHERE user_id=?"
           " ORDER BY updated_at DESC, id DESC")
    if page is None:
        return _rows(conn, sql, (user_id,))
    page = max(1, int(page))
    return _rows(conn, sql + " LIMIT ? OFFSET ?",
                 (user_id, per_page, (page - 1) * per_page))


def list_campaigns_count(conn, user_id):
    return conn.execute("SELECT COUNT(*) FROM campaigns WHERE user_id=?",
                        (user_id,)).fetchone()[0]


def running_campaign(conn, user_id):
    """The campaign currently sending (queued/running), if any — for the
    live 'Now Sending' strip on the Campaigns page. Newest first: the
    one the user just started."""
    return _row(conn,
                "SELECT * FROM campaigns WHERE user_id=?"
                " AND status IN ('queued','running') ORDER BY id DESC LIMIT 1",
                (user_id,))


def get_campaign(conn, user_id, campaign_id):
    return _row(conn, "SELECT * FROM campaigns WHERE id=? AND user_id=?",
                (campaign_id, user_id))


def create_campaign(conn, user_id, data: dict):
    err = validate_campaign(data)
    if err:
        return False, err, None
    err = _validate_delivery_settings(conn, user_id, data)
    if err:
        return False, err, None
    if data.get("contact_list_id"):
        if not _row(conn, "SELECT * FROM contact_lists WHERE id=? AND user_id=?",
                    (data["contact_list_id"], user_id)):
            return False, "Selected recipient list was not found.", None
    cur = conn.execute(
        "INSERT INTO campaigns (user_id, contact_list_id, smtp_server_id,"
        " send_interval_seconds, batch_size, name, subject, sender_name,"
        " sender_email, html_body, plain_text_body)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (user_id, data.get("contact_list_id"), data.get("smtp_server_id"),
         _clamp_interval_seconds(data.get("send_interval_seconds")),
         _clamp_batch_size(data.get("batch_size")),
         data["name"].strip(), data["subject"], data.get("sender_name") or "",
         data.get("sender_email") or "", data["html_body"],
         data.get("plain_text_body")))
    conn.commit()
    return True, "Campaign saved.", cur.lastrowid


def update_campaign(conn, user_id, campaign_id, data: dict):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    # Web CampaignService::update validates delivery settings BEFORE the
    # draft/paused check, so a bad interval/batch is reported first.
    err = validate_campaign(data)
    if err:
        return False, err
    err = _validate_delivery_settings(conn, user_id, data)
    if err:
        return False, err
    if camp["status"] not in ("draft", "paused"):
        return False, "Only draft or paused campaigns can be edited."
    # Web CampaignService::update — while paused, the recipient list is
    # locked: snapshots already exist, changing the list would only change
    # the label and never replace the recipients.
    list_id = camp["contact_list_id"] if camp["status"] == "paused" else data.get("contact_list_id")
    if camp["status"] == "draft" and list_id:
        if not _row(conn, "SELECT * FROM contact_lists WHERE id=? AND user_id=?",
                    (list_id, user_id)):
            return False, "Selected recipient list was not found."
    conn.execute(
        "UPDATE campaigns SET contact_list_id=?, smtp_server_id=?,"
        " send_interval_seconds=?, batch_size=?, name=?, subject=?,"
        " sender_name=?, sender_email=?, html_body=?, plain_text_body=?,"
        " updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (list_id, data.get("smtp_server_id"),
         _clamp_interval_seconds(data.get("send_interval_seconds")),
         _clamp_batch_size(data.get("batch_size")), data["name"].strip(),
         data["subject"], data.get("sender_name") or "",
         data.get("sender_email") or "", data["html_body"],
         data.get("plain_text_body"), campaign_id))
    conn.commit()
    return True, "Campaign saved."


def delete_campaign(conn, user_id, campaign_id):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] not in ("draft", "paused", "completed", "cancelled", "failed"):
        return False, "Only draft, paused or ended campaigns can be deleted."
    # Web: one atomic DELETE ... AND NOT EXISTS (processing job) — a
    # worker cannot claim a job between the check and the delete.
    cur = conn.execute(
        "DELETE FROM campaigns WHERE id=? AND user_id=? AND status IN"
        " ('draft','paused','completed','cancelled','failed') AND NOT EXISTS"
        " (SELECT 1 FROM email_jobs WHERE campaign_id=? AND status='processing')",
        (campaign_id, user_id, campaign_id))
    if cur.rowcount == 0:
        conn.rollback()
        return False, ("Campaign not found, still active, or currently sending"
                       " an email. Pause/stop it and try again after the"
                       " in-flight send finishes.")
    conn.execute("DELETE FROM attachments WHERE campaign_id=?", (campaign_id,))
    conn.execute("DELETE FROM campaign_templates WHERE campaign_id=?", (campaign_id,))
    conn.execute("DELETE FROM email_jobs WHERE campaign_id=?", (campaign_id,))
    conn.execute("DELETE FROM campaign_recipients WHERE campaign_id=?", (campaign_id,))
    conn.commit()
    return True, "Campaign deleted."


def delete_many_campaigns(conn, user_id, ids):
    """Web: POST /api/campaigns/delete.php with ids[] — max 1000,
    deletes what it can, skips active/in-flight campaigns."""
    seen, unique = set(), []
    for cid in (ids or []):
        if cid not in seen:
            seen.add(cid)
            unique.append(cid)
    deleted, skipped = 0, 0
    for cid in unique[:1000]:
        ok, _msg = delete_campaign(conn, user_id, cid)
        if ok:
            deleted += 1
        else:
            skipped += 1
    return deleted, skipped


def campaign_recipients(conn, user_id, campaign_id, search=""):
    if not get_campaign(conn, user_id, campaign_id):
        return []
    sql = ("SELECT * FROM campaign_recipients WHERE campaign_id=?")
    params: list = [campaign_id]
    if search:
        sql += " AND (email_snapshot LIKE ? OR name_snapshot LIKE ?)"
        params += [f"%{search}%"] * 2
    sql += " ORDER BY id"
    return _rows(conn, sql, params)


def recipient_for_edit(conn, user_id, campaign_id, recipient_id):
    """Web CampaignRecipientOverrideService::recipientForEdit — the edit
    view: paused-only, pending recipient with a pending job (a
    'processing' job gets its own message), returning the recipient plus
    the editor values (override if set, else the campaign content)."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return None, "Campaign not found."
    if camp["status"] != "paused":
        return None, "Pause the campaign before editing an individual email."
    recip = _row(conn,
                 "SELECT * FROM campaign_recipients WHERE id=? AND campaign_id=?",
                 (recipient_id, campaign_id))
    if not recip or recip["status"] != "pending":
        return None, "This email is no longer pending. Refresh the queue and try again."
    job = _row(conn,
               "SELECT * FROM email_jobs WHERE campaign_recipient_id=?",
               (recipient_id,))
    if job and job["status"] == "processing":
        return None, ("This email is currently in progress. Wait for it to"
                      " return to the pending queue.")
    return {"recipient": recip, "job": job,
            "subject": recip.get("subject_override") if recip.get("subject_override") is not None else camp["subject"],
            "html_body": recip.get("html_body_override") if recip.get("html_body_override") is not None else camp["html_body"],
            "plain_text_body": recip.get("plain_text_body_override") if recip.get("plain_text_body_override") is not None else camp.get("plain_text_body")}, None


def update_recipient_override(conn, user_id, campaign_id, recipient_id,
                              subject_override=None, html_body_override=None,
                              plain_text_body_override=None):
    """Web: POST /api/campaigns/recipient-update.php
    (CampaignRecipientOverrideService::update). Only a PAUSED campaign,
    only a still-pending recipient whose job is not in flight; an enabled
    override must not be empty (subject <=255, bodies <=500000 chars);
    clearing an override (None) falls back to the campaign content."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] != "paused":
        return False, "Pause the campaign before editing an individual email."
    recip = _row(conn,
                 "SELECT * FROM campaign_recipients WHERE id=? AND campaign_id=?",
                 (recipient_id, campaign_id))
    if not recip or recip["status"] != "pending":
        return False, "This email is no longer pending. Refresh the queue and try again."
    job = _row(conn,
               "SELECT * FROM email_jobs WHERE campaign_recipient_id=?",
               (recipient_id,))
    if job and job["status"] == "processing":
        return False, ("This email is currently in progress. Wait for it to"
                       " return to the pending queue.")
    if subject_override is not None and (not subject_override.strip()
                                         or len(subject_override) > 255):
        return False, "A custom subject is required and must be 255 characters or fewer."
    if html_body_override is not None and not html_body_override.strip():
        return False, "A custom HTML body is required when the body override is enabled."
    if ((html_body_override or "") and len(html_body_override) > 500000
            or (plain_text_body_override or "") and len(plain_text_body_override) > 500000):
        return False, "The individual email content exceeds the allowed size."
    conn.execute(
        "UPDATE campaign_recipients SET subject_override=?,"
        " html_body_override=?, plain_text_body_override=?,"
        " updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (subject_override, html_body_override, plain_text_body_override,
         recipient_id))
    _audit(conn, user_id, "campaign_recipient_content_updated",
           "campaign_recipient", recipient_id, {"campaign_id": campaign_id})
    conn.commit()
    return True, "This recipient email was updated. Other pending emails are unchanged."


def campaign_stats(conn, user_id, campaign_id):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return None
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM campaign_recipients"
        " WHERE campaign_id=? GROUP BY status", (campaign_id,))}
    job_counts = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM email_jobs"
        " WHERE campaign_id=? GROUP BY status", (campaign_id,))}
    return {"campaign": camp, "recipients_by_status": counts,
            "total": sum(counts.values()),
            # Web stats endpoint shape: job counts + campaign columns.
            "job_counts": job_counts,
            "submitted_count": camp["submitted_count"],
            "sent_count": camp["sent_count"],
            "failed_count": camp["failed_count"],
            "delivered_count": camp["delivered_count"],
            "bounced_count": camp["bounced_count"],
            "started_at": camp["started_at"],
            "completed_at": camp["completed_at"]}


def _set_status(conn, campaign_id, status, extra=""):
    conn.execute(f"UPDATE campaigns SET status=?, updated_at=CURRENT_TIMESTAMP"
                 f"{extra} WHERE id=?", (status, campaign_id))
    conn.commit()


def start_preview(conn, user_id, campaign_id) -> dict | None:
    """Data for the web Start confirmation dialog (campaigns.js):
    `Start "<name>" and send only to "<list>" (<member_count> contacts)?`
    member_count is the list's total members (web), eligible_count is the
    subscribed, non-suppressed subset that will actually be queued."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return None
    lst = _row(conn, "SELECT * FROM contact_lists WHERE id=? AND user_id=?",
               (camp["contact_list_id"], user_id)) if camp["contact_list_id"] else None
    member_count = 0
    eligible_count = 0
    if lst:
        member_count = conn.execute(
            "SELECT COUNT(*) FROM contact_list_members WHERE list_id=?",
            (lst["id"],)).fetchone()[0]
        eligible_count = len(eligible_for_list(conn, lst["id"], user_id))
    servers = _active_server_ids(conn, user_id, camp.get("smtp_server_id"))
    smtp_label = None
    if camp.get("smtp_server_id"):
        # Only show the preferred label while that server is still
        # active; otherwise the dialog falls back to the Automatic text.
        row = _row(conn, "SELECT label FROM smtp_servers WHERE id=? AND status='active'",
                   (camp["smtp_server_id"],))
        smtp_label = row["label"] if row else None
    return {"campaign": camp, "list_name": lst["name"] if lst else None,
            "member_count": member_count, "eligible_count": eligible_count,
            "smtp_label": smtp_label, "smtp_server_count": len(servers),
            "send_interval_seconds": camp["send_interval_seconds"],
            "batch_size": camp["batch_size"]}


def start_campaign(conn, user_id, campaign_id, smtp_factory=None):
    """CampaignLifecycleService::start — draft only, subject+body required,
    list required, at least one active SMTP server, at least one eligible
    recipient; snapshots recipients + creates one email_job each, staggered
    exactly like EmailJobRepository::createForRecipients: jobs are grouped
    in waves of len(active_servers) * batch_size, each wave
    send_interval_seconds after the previous, and each job is assigned its
    SMTP server round-robin within its wave."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] != "draft":
        return False, "This campaign has already been started."
    if not (camp["subject"] or "").strip() or not camp["html_body"]:
        return False, "Subject and HTML body are required before starting. Sender name, sender email, and plain text are optional."
    if not camp["contact_list_id"]:
        return False, "Select a recipient list before starting this campaign."
    server_ids = _active_server_ids(conn, user_id, camp.get("smtp_server_id"))
    if not server_ids:
        return False, "No active SMTP server is configured yet. Ask an administrator to add one in Settings → SMTP Servers."
    eligible = eligible_for_list(conn, camp["contact_list_id"], user_id)
    if not eligible:
        return False, ("No eligible recipients in the selected list — everyone may be"
                       " unsubscribed/bounced/blocked, or the list is empty.")
    interval = _clamp_interval_seconds(camp["send_interval_seconds"])
    batch = _clamp_batch_size(camp["batch_size"])
    servers = server_ids
    jobs_per_interval = len(servers) * batch
    now = datetime.now(timezone.utc)
    recipient_ids = []
    for index, c in enumerate(eligible):
        custom = c.get("custom_data")
        name = f"{c.get('first_name') or ''} {c.get('last_name') or ''}".strip()
        # A contact's own email_body / email_subject wins over the
        # rotating template: it is stored as this recipient's override,
        # so the worker sends the file's body for that recipient and
        # the random template for everyone else.
        subject_override = html_override = None
        if custom:
            try:
                data = json.loads(custom) if isinstance(custom, str) else custom
            except Exception:
                data = {}
            if isinstance(data, dict):
                if (data.get("email_subject") or "").strip():
                    subject_override = data["email_subject"].strip()
                if (data.get("email_body") or "").strip():
                    html_override = data["email_body"].strip()
        cur = conn.execute(
            "INSERT INTO campaign_recipients (campaign_id, contact_id,"
            " email_snapshot, name_snapshot, custom_data_snapshot,"
            " subject_override, html_body_override)"
            " VALUES (?,?,?,?,?,?,?)",
            (campaign_id, c["id"], c["email"], name or None, custom,
             subject_override, html_override))
        recipient_ids.append(cur.lastrowid)
        wave = index // jobs_per_interval
        within = index % jobs_per_interval
        smtp_index = within // batch
        available = (now + timedelta(seconds=wave * interval)).strftime(
            "%Y-%m-%d %H:%M:%S")
        conn.execute(
            "INSERT INTO email_jobs (campaign_id, campaign_recipient_id,"
            " smtp_server_id, available_at) VALUES (?,?,?,?)",
            (campaign_id, cur.lastrowid, servers[smtp_index], available))
    conn.execute(
        "UPDATE campaigns SET status='queued', total_recipients=?,"
        " started_at=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (len(recipient_ids), now.strftime("%Y-%m-%d %H:%M:%S"), campaign_id))
    _audit(conn, user_id, "campaign_started", "campaign", campaign_id,
           {"recipient_count": len(recipient_ids)})
    conn.commit()
    return True, (f"Campaign queued — {len(recipient_ids)} recipient(s)."
                  " The worker will begin sending shortly.")


def pending_queue(conn, user_id, campaign_id, page=1, search="", per_page=25):
    """Web: CampaignRecipientOverrideService::pendingQueue — only
    recipients with status 'pending' AND a pending/processing job,
    email-only search, 25/page, ordered by job id, with has_*_override
    flags for the editor."""
    if not get_campaign(conn, user_id, campaign_id):
        return {"items": [], "total": 0, "page": 1, "per_page": per_page}
    page = max(1, int(page or 1))
    sql = ("SELECT cr.*, j.status AS job_status, j.available_at,"
           " (cr.subject_override IS NOT NULL) AS has_subject_override,"
           " (cr.html_body_override IS NOT NULL) AS has_html_body_override,"
           " (cr.plain_text_body_override IS NOT NULL) AS has_plain_text_body_override"
           " FROM campaign_recipients cr JOIN email_jobs j"
           " ON j.campaign_recipient_id=cr.id"
           " WHERE cr.campaign_id=? AND cr.status='pending'"
           " AND j.status IN ('pending','processing')")
    params: list = [campaign_id]
    if search:
        sql += " AND cr.email_snapshot LIKE ?"
        params += [f"%{search}%"]
    total = conn.execute(
        f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0]
    sql += " ORDER BY j.id LIMIT ? OFFSET ?"
    params += [per_page, (page - 1) * per_page]
    return {"items": _rows(conn, sql, params), "total": total,
            "page": page, "per_page": per_page}


def pause_campaign(conn, user_id, campaign_id):
    """Web CampaignRepository::pause — queued/running -> paused only.
    (No 'already finished -> completed' shortcut: the web service just
    pauses; the worker marks it completed when no jobs are left.)"""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] not in ("queued", "running"):
        return False, (f"Cannot pause — this campaign is {camp['status'].upper()}."
                       " Pause only works while a campaign is queued or running."
                       " Start a draft first, then pause it.")
    _set_status(conn, campaign_id, "paused")
    _audit(conn, user_id, "campaign_paused", "campaign", campaign_id)
    conn.commit()
    return True, "Campaign paused. No new sends will start until resumed."


def resume_campaign(conn, user_id, campaign_id):
    """Web CampaignLifecycleService::resume — clear pacing reservations,
    re-stagger the remaining pending jobs (reschedulePending), set queued.
    If nothing is outstanding, the campaign was already finished: mark it
    completed here instead of leaving it queued forever."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] != "paused":
        return False, (f"Cannot resume — this campaign is {camp['status'].upper()}."
                       " Resume only works on a paused campaign.")
    conn.execute(
        "UPDATE email_jobs SET pacing_reserved=0 WHERE campaign_id=?"
        " AND status IN ('pending','processing')", (campaign_id,))
    _reschedule_pending(conn, campaign_id, user_id,
                        camp["send_interval_seconds"], camp["batch_size"],
                        _active_server_ids(conn, user_id, camp.get("smtp_server_id")))
    left = conn.execute(
        "SELECT COUNT(*) FROM email_jobs WHERE campaign_id=?"
        " AND status IN ('pending','processing')", (campaign_id,)).fetchone()[0]
    if left == 0:
        # Web records ONLY campaign_resumed_completed here (not a plain
        # campaign_resumed as well).
        _set_status(conn, campaign_id, "completed",
                    ", completed_at=CURRENT_TIMESTAMP")
        _audit(conn, user_id, "campaign_resumed_completed", "campaign", campaign_id)
        conn.commit()
        return True, "Campaign was already finished and is now marked completed."
    _set_status(conn, campaign_id, "queued")
    _audit(conn, user_id, "campaign_resumed", "campaign", campaign_id)
    conn.commit()
    return True, "Campaign resumed and queued for the worker."


def cancel_campaign(conn, user_id, campaign_id):
    """Web CampaignRepository::cancel — only queued/running/paused."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] not in ("queued", "running", "paused"):
        return False, (f"Cannot cancel — this campaign is {camp['status'].upper()}"
                       " and already finished.")
    cur = conn.execute(
        "UPDATE email_jobs SET status='cancelled' WHERE campaign_id=?"
        " AND status='pending'", (campaign_id,))
    # Web cancelPendingForCampaign cancels pending jobs ONLY — a job
    # already in flight finishes and records its real outcome, which is
    # why the message below ("Any already in flight will still
    # complete.") is true.
    # Recipients stay 'pending' (never a fake 'failed') — web decision.
    _set_status(conn, campaign_id, "cancelled",
                ", completed_at=CURRENT_TIMESTAMP")
    _audit(conn, user_id, "campaign_cancelled", "campaign", campaign_id,
           {"skipped": cur.rowcount})
    conn.commit()
    return True, (f"Campaign cancelled. {cur.rowcount} not-yet-sent message(s)"
                  " were skipped. Any already in flight will still complete.")


def retry_failed(conn, user_id, campaign_id):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] in ("draft", "cancelled"):
        return False, (f"Cannot retry a {camp['status']} campaign."
                       " Retry works on a completed or failed campaign.")
    failed = conn.execute(
        "SELECT cr.id FROM campaign_recipients cr JOIN email_jobs j"
        " ON j.campaign_recipient_id=cr.id WHERE cr.campaign_id=?"
        " AND j.status='failed'", (campaign_id,)).fetchall()
    if not failed:
        # Web returns success here, not an error: "No failed sends to retry."
        return True, "No failed sends to retry."
    for (rid,) in failed:
        conn.execute(
            "UPDATE email_jobs SET status='pending', attempts=0,"
            " pacing_reserved=0, available_at=CURRENT_TIMESTAMP,"
            " last_error=NULL WHERE campaign_recipient_id=? AND status='failed'", (rid,))
        conn.execute(
            "UPDATE campaign_recipients SET status='pending', error_message=NULL"
            " WHERE id=?", (rid,))
    if camp["status"] in ("completed", "failed"):
        # Web reopenForRetry sets status='running' (not 'queued').
        conn.execute(
            "UPDATE campaigns SET status='running', completed_at=NULL,"
            " updated_at=CURRENT_TIMESTAMP WHERE id=?", (campaign_id,))
    conn.execute(
        "UPDATE campaigns SET failed_count=(SELECT COUNT(*) FROM campaign_recipients"
        " WHERE campaign_id=? AND status='failed') WHERE id=?",
        (campaign_id, campaign_id))
    _audit(conn, user_id, "campaign_retry_failed", "campaign", campaign_id,
           {"retried": len(failed)})
    conn.commit()
    return True, f"{len(failed)} failed send(s) queued for retry."


def restart_campaign(conn, user_id, campaign_id):
    """Web CampaignLifecycleService::restartAsDraft — creates a NEW
    campaign named "<name> (Restart)" (name truncated to 180 chars first)
    as a draft, preserving subject/bodies/list/SMTP/interval/batch. The
    old run stays in history untouched. Returns (ok, message, new_id)."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found.", None
    if camp["status"] not in ("completed", "failed", "cancelled"):
        return False, "Only an ended campaign can be restarted.", None
    name = (camp["name"] or "")[:180] + " (Restart)"
    cur = conn.execute(
        "INSERT INTO campaigns (user_id, contact_list_id, smtp_server_id,"
        " send_interval_seconds, batch_size, name, subject, sender_name,"
        " sender_email, html_body, plain_text_body, status)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,'draft')",
        (user_id, camp["contact_list_id"], camp["smtp_server_id"],
         camp["send_interval_seconds"], camp["batch_size"], name,
         camp["subject"], camp["sender_name"], camp["sender_email"],
         camp["html_body"], camp.get("plain_text_body")))
    new_id = cur.lastrowid
    _audit(conn, user_id, "campaign_restarted_as_draft", "campaign", new_id,
           {"source_campaign_id": campaign_id})
    conn.commit()
    return True, ("A fresh campaign draft was created. The previous run"
                  " remains in campaign history."), new_id


def test_send(conn, user_id, campaign_id, to_email, smtp_factory=None):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if not is_valid_email((to_email or "").strip().lower()):
        return False, "Enter a valid test email address."
    pool = (smtp_factory or SmtpPool)(conn, user_id, camp.get("smtp_server_id"))
    # Web sampleForCampaign priority: (1) a campaign-recipient snapshot
    # matching the test email, (2) a contact with that email, (3) the
    # first eligible contact of the campaign's list — tier 3 ordered by
    # custom data, then a name, then id. With no sample contact, web
    # renders first/last name as EMPTY strings (no invented "Test User").
    sample = {"first_name": "", "last_name": "", "email": to_email}
    contact = None
    snap = _row(conn, "SELECT * FROM campaign_recipients WHERE campaign_id=?"
                      " AND email_snapshot=?", (campaign_id, to_email.strip().lower()))
    if snap is not None:
        sample = variables_for_contact({
            "first_name": (snap["name_snapshot"] or "").split(" ")[0],
            "last_name": " ".join((snap["name_snapshot"] or "").split(" ")[1:]),
            "email": snap["email_snapshot"],
            "custom_data_snapshot": snap.get("custom_data_snapshot")})
    else:
        contact = _row(conn, "SELECT * FROM contacts WHERE user_id=? AND email=?",
                       (user_id, to_email.strip().lower()))
        if contact is None and camp.get("contact_list_id"):
            eligible = eligible_for_list(conn, camp["contact_list_id"], user_id)
            eligible.sort(key=lambda c: (
                0 if c.get("custom_data") else 1,
                0 if (c.get("first_name") or c.get("last_name")) else 1,
                c["id"]))
            contact = eligible[0] if eligible else None
        if contact is not None:
            sample = variables_for_contact(contact)
    sample = {k: v for k, v in sample.items()
              if re.match(r"^[a-z_][a-z0-9_]*$", k)}
    sample["email"] = to_email
    ok, _sid, err = pool.send_email(
        camp.get("sender_name") or "", camp.get("sender_email") or "",
        to_email, render(camp["subject"], sample),
        render(camp["html_body"], sample), render(camp.get("plain_text_body"), sample))
    return (True, "Test email sent.") if ok else (False, f"Test send failed: {err}")


def refresh_campaign_counts(conn, campaign_id):
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM campaign_recipients"
        " WHERE campaign_id=? GROUP BY status", (campaign_id,))}
    # Web increments BOTH submitted_count and sent_count when a message is
    # accepted (CampaignRepository::incrementSubmitted does both), and the
    # recipient status after success is 'submitted'. submitted_count is a
    # cumulative accept counter — it is NEVER decremented when a
    # recipient later moves to 'delivered' (web summaryForUser divides
    # delivered by that same counter), so delivered rows count here too.
    # Desktop keeps both 'submitted' and 'sent' recipient rows, so both
    # aggregates count them.
    submitted = (counts.get("submitted", 0) + counts.get("sent", 0)
                 + counts.get("delivered", 0))
    sent = submitted
    conn.execute(
        "UPDATE campaigns SET sent_count=?, failed_count=?, delivered_count=?,"
        " bounced_count=?, submitted_count=?, updated_at=CURRENT_TIMESTAMP"
        " WHERE id=?",
        (sent, counts.get("failed", 0), counts.get("delivered", 0),
         counts.get("bounced", 0), submitted, campaign_id))
    conn.commit()


# ============================================================== attachments
def list_attachments(conn, user_id, campaign_id):
    """Web CampaignAttachment::toArray — only id, original_filename,
    mime_type, size_bytes, created_at (no stored filename / path)."""
    if not get_campaign(conn, user_id, campaign_id):
        return []
    return _rows(conn, "SELECT id, original_filename, mime_type, size_bytes,"
                       " created_at FROM attachments WHERE campaign_id=? ORDER BY id",
                 (campaign_id,))


def attachment_file_path(row: dict) -> str:
    """storage_path is stored relative to the attachments dir (web stores
    a relative 'uploads/<name>'); resolve it here so old absolute
    paths keep working too."""
    import os
    path = row["storage_path"]
    if os.path.isabs(path):
        return path
    return os.path.join(ATTACHMENTS_DIR, os.path.basename(path))


def _sniff_mime(path: str, ext: str) -> str:
    """Web AttachmentService detects MIME with finfo (content sniffing),
    not the extension. stdlib equivalent: check magic bytes, fall back
    to the extension guess."""
    import mimetypes
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        head = b""
    if head.startswith(b"%PDF"):
        return "application/pdf"
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"GIF8"):
        return "image/gif"
    if head.startswith(b"PK\x03\x04"):
        return {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}.get(
                    ext, "application/zip")
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return {".doc": "application/msword",
                ".xls": "application/vnd.ms-excel"}.get(ext, "application/octet-stream")
    # No magic matched: a renamed file must still be caught by content.
    # Plain-text content sniffs as text/plain (or text/csv for .csv),
    # whatever the extension claims — finfo behaves the same way.
    if ext == ".csv":
        return "text/csv"
    try:
        text = head.decode("utf-8")
        if text and all(c.isprintable() or c in "\n\r\t" for c in text):
            return "text/plain"
    except UnicodeDecodeError:
        pass
    return mimetypes.guess_type(path)[0] or "application/octet-stream"


def add_attachment(conn, user_id, campaign_id, src_path):
    """AttachmentService: 4 MB/file, 7 MB/campaign, MIME detected from
    file content. No status gate — web allows uploads for a campaign in
    any status (ownership is the only check)."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found.", None
    size = os.path.getsize(src_path)
    cfg = load_settings()
    if size > int(cfg["attachment_max_file_bytes"]):
        return False, "File is too large (max 4 MB per attachment).", None
    total = conn.execute(
        "SELECT COALESCE(SUM(size_bytes),0) FROM attachments WHERE campaign_id=?",
        (campaign_id,)).fetchone()[0]
    if total + size > int(cfg["attachment_max_total_bytes"]):
        return False, "Adding this file would exceed the 7 MB total attachment limit.", None
    ext = os.path.splitext(src_path)[1].lower()
    if ext not in ALLOWED_ATTACHMENT_EXTS:
        return False, ("File type not allowed. Allowed: PDF, Word, Excel, CSV,"
                       " TXT, PNG, JPG, GIF, ZIP."), None
    mime = _sniff_mime(src_path, ext)
    if mime not in ALLOWED_ATTACHMENT_MIMES:
        return False, (f"File type not allowed (detected: {mime}). Allowed:"
                       " PDF, Word, Excel, CSV, TXT, PNG, JPG, GIF, ZIP."), None
    os.makedirs(ATTACHMENTS_DIR, exist_ok=True)
    stored = f"{uuid.uuid4().hex}{ext}"
    dest = os.path.join(ATTACHMENTS_DIR, stored)
    with open(src_path, "rb") as src, open(dest, "wb") as out:
        out.write(src.read())
    cur = conn.execute(
        "INSERT INTO attachments (campaign_id, uploaded_by, original_filename,"
        " stored_filename, mime_type, size_bytes, storage_path)"
        " VALUES (?,?,?,?,?,?,?)",
        (campaign_id, user_id, os.path.basename(src_path), stored, mime, size, stored))
    conn.commit()
    return True, "Attachment added.", cur.lastrowid


def delete_attachment(conn, user_id, campaign_id, attachment_id):
    att = _row(conn, "SELECT * FROM attachments WHERE id=? AND campaign_id=?",
               (attachment_id, campaign_id))
    if not att or not get_campaign(conn, user_id, campaign_id):
        return False
    try:
        os.remove(attachment_file_path(att))
    except OSError:
        pass
    conn.execute("DELETE FROM attachments WHERE id=?", (attachment_id,))
    conn.commit()
    return True


# ============================================================= SMTP servers
def smtp_owner_scope(user: dict):
    """Web SmtpAccessMiddleware / SmtpServerController::ownerScope —
    admin sees the global pool (owner NULL); a user WITH the
    can_manage_own_smtp permission sees their OWN pool only; anyone
    else sees nothing (403 on web). This is the LIST scope — the
    sending pool (SmtpPool.active_servers) is separate: own-if-any,
    else global."""
    if user["role"] == "admin":
        return None
    if user.get("can_manage_own_smtp"):
        return user["id"]
    return False


def _public_server(row: dict) -> dict:
    """SmtpServer::toArray never includes password material."""
    d = dict(row)
    d.pop("encrypted_password", None)
    return d


def list_smtp_servers(conn, user: dict):
    scope = smtp_owner_scope(user)
    if scope is False:
        return []
    if scope is None:
        rows = _rows(conn, "SELECT * FROM smtp_servers WHERE owner_user_id IS NULL"
                           " ORDER BY created_at DESC, id DESC")
    else:
        rows = _rows(conn,
                     "SELECT * FROM smtp_servers WHERE owner_user_id=?"
                     " ORDER BY created_at DESC, id DESC", (scope,))
    return [_public_server(r) for r in rows]


def get_smtp_server(conn, user: dict, server_id):
    """Full server row (including encrypted_password) for internal use
    only — test-connection needs the password to log in. The list
    endpoint never returns password material."""
    row = _row(conn, "SELECT * FROM smtp_servers WHERE id=?", (server_id,))
    if not row:
        return None
    if user["role"] == "admin":
        if row["owner_user_id"] is not None:
            return None
    elif row["owner_user_id"] != user["id"]:
        return None
    return row


def create_smtp_server(conn, user: dict, data: dict):
    """Web: SmtpAccessMiddleware — only admins and users with
    can_manage_own_smtp may create servers."""
    if user["role"] != "admin" and not user.get("can_manage_own_smtp"):
        return False, "You do not have permission to manage SMTP servers.", None
    err = validate_server_input(data)
    if err:
        return False, err, None
    if not data.get("password"):
        return False, "Password is required.", None
    if len(data["password"]) > 10000:
        return False, "Password must be at most 10000 characters.", None
    owner = None if user["role"] == "admin" else user["id"]
    cur = conn.execute(
        "INSERT INTO smtp_servers (owner_user_id, label, host, port, encryption,"
        " username, encrypted_password, from_email, from_name)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (owner, data["label"].strip(), data["host"].strip(),
         int(data["port"]), data["encryption"], data["username"].strip(),
         encrypt_secret(data["password"]), data["from_email"].strip(),
         data.get("from_name") or None))
    _audit(conn, user["id"], "smtp_server_created", "smtp_server", cur.lastrowid,
           {"label": data["label"].strip()})
    conn.commit()
    return True, "SMTP server added.", cur.lastrowid


def update_smtp_server(conn, user: dict, server_id, data: dict):
    err = validate_server_input(data)
    if err:
        return False, err
    row = _row(conn, "SELECT * FROM smtp_servers WHERE id=?", (server_id,))
    if not row:
        return False, "Server not found."
    if user["role"] != "admin" and row["owner_user_id"] != user["id"]:
        return False, "Server not found."
    if data.get("password") and len(data["password"]) > 10000:
        return False, "Password must be at most 10000 characters."
    password = (encrypt_secret(data["password"]) if data.get("password")
                else row["encrypted_password"])
    conn.execute(
        "UPDATE smtp_servers SET label=?, host=?, port=?, encryption=?,"
        " username=?, encrypted_password=?, from_email=?, from_name=?,"
        " updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (data["label"].strip(), data["host"].strip(), int(data["port"]),
         data["encryption"], data["username"].strip(), password,
         data["from_email"].strip(), data.get("from_name") or None, server_id))
    _audit(conn, user["id"], "smtp_server_updated", "smtp_server", server_id)
    conn.commit()
    return True, "SMTP server updated."


def delete_smtp_server(conn, user: dict, server_id):
    """Web SmtpServerService::delete — plain DELETE, but a deleted server
    must not stay referenced anywhere: clear it as the preferred server
    on campaigns and on jobs/recipients/pacing rows (web leaves those
    dangling; desktop clears them so nothing keeps pointing at a server
    that no longer exists). Returns (ok, message) so the UI can say
    what happened — the old bool return was ignored by the UI, so a
    refused delete looked exactly like a successful one: the row just
    stayed there with no message at all."""
    row = _row(conn, "SELECT * FROM smtp_servers WHERE id=?", (server_id,))
    if not row:
        return False, "SMTP server not found."
    if user["role"] != "admin" and row["owner_user_id"] != user["id"]:
        return False, "You can only delete your own SMTP servers."
    conn.execute("UPDATE campaigns SET smtp_server_id=NULL WHERE smtp_server_id=?",
                 (server_id,))
    conn.execute("UPDATE email_jobs SET smtp_server_id=NULL WHERE smtp_server_id=?",
                 (server_id,))
    conn.execute("UPDATE campaign_recipients SET smtp_server_id=NULL"
                 " WHERE smtp_server_id=?", (server_id,))
    conn.execute("DELETE FROM campaign_smtp_pacing WHERE smtp_server_id=?",
                 (server_id,))
    cur = conn.execute("DELETE FROM smtp_servers WHERE id=?", (server_id,))
    _audit(conn, user["id"], "smtp_server_deleted", "smtp_server", server_id)
    conn.commit()
    if cur.rowcount:
        return True, f"SMTP server '{row['label']}' deleted."
    return False, "SMTP server not found."


def reactivate_smtp_server(conn, user: dict, server_id):
    row = _row(conn, "SELECT * FROM smtp_servers WHERE id=?", (server_id,))
    if not row or (user["role"] != "admin" and row["owner_user_id"] != user["id"]):
        return False, "Server not found."
    conn.execute(
        "UPDATE smtp_servers SET status='active', consecutive_failures=0,"
        " last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=?", (server_id,))
    _audit(conn, user["id"], "smtp_server_reactivated", "smtp_server", server_id)
    conn.commit()
    return True, "Server reactivated."


# Web SmtpCredentialFileService: header aliases + encryption
# normalisation, shared by the SMTP import and both backup imports.
_SMTP_HEADER_ALIASES = {
    "server": "label", "server_name": "label",
    "smtp_host": "host", "hostname": "host",
    "smtp_port": "port",
    "user": "username", "smtp_user": "username", "login": "username",
    "pass": "password", "smtp_password": "password",
    "sender_email": "from_email", "sender": "from_email",
    "sender_name": "from_name",
}


def _normalise_encryption(value: str) -> str:
    v = (value or "").strip().lower()
    if v in ("starttls", "587", "tls"):
        return "tls"
    if v in ("ssl", "smtps", "465"):
        return "ssl"
    if v in ("none", "plain", "no", "0", ""):
        return "none"
    return v


def _read_credential_csv(path: str, max_rows: int = 5000):
    """Read + validate a credential CSV the web way and return
    (ok, error, rows). Limits: .csv only, 5 MB, max_rows rows.
    Header aliases are applied, encryption is normalised, and the
    first bad row fails the WHOLE file (web fails the file, it does
    not skip rows). Returns normalised row dicts (keys lower-cased)."""
    import csv
    if not path.lower().endswith(".csv"):
        return False, "Only .csv files are accepted.", []
    if os.path.getsize(path) > 5 * 1024 * 1024:
        return False, "File is too large (max 5 MB).", []
    try:
        handle = open(path, newline="", encoding="utf-8-sig")
    except Exception as exc:
        return False, f"Could not read file: {exc}", []
    with handle:
        reader = csv.DictReader(handle)
        raw_headers = [str(h or "").strip().lower() for h in (reader.fieldnames or [])]
        headers = {_SMTP_HEADER_ALIASES.get(h, h) for h in raw_headers}
        missing = {"label", "host", "port", "username", "password",
                   "from_email"} - headers
        if missing:
            return False, f"Missing required column(s): {', '.join(sorted(missing))}.", []
        rows = []
        for n, raw in enumerate(reader, start=2):
            row = {}
            for k, v in raw.items():
                key = _SMTP_HEADER_ALIASES.get((k or "").strip().lower(),
                                               (k or "").strip().lower())
                row[key] = (v or "").strip()
            row["port"] = row.get("port") or "587"
            row["encryption"] = _normalise_encryption(row.get("encryption") or "tls")
            row["from_name"] = row.get("from_name", "")
            err = validate_server_input(row)
            if err or not row.get("password"):
                return False, f"Row {n}: {err or 'Password is required.'}", []
            if len(row["password"]) > 10000:
                return False, f"Row {n}: Password must be at most 10000 characters.", []
            rows.append(row)
        if len(rows) > max_rows:
            return False, f"This file has more than {max_rows} rows.", []
    return True, "", rows


def import_smtp_csv(conn, user: dict, path: str):
    """Web POST /api/settings/smtp/import.php — .csv (+.xlsx on web),
    5 MB / 5,000 rows, header aliases, encryption normalisation; the
    first bad row fails the whole file; the insert is one transaction
    (all-or-nothing) with a per-server audit. .xlsx is not readable
    with stdlib only — CSV only on desktop (see README)."""
    ok, err, rows = _read_credential_csv(path)
    if not ok:
        return False, err, 0
    owner = None if user["role"] == "admin" else user["id"]
    try:
        for row in rows:
            cur = conn.execute(
                "INSERT INTO smtp_servers (owner_user_id, label, host, port,"
                " encryption, username, encrypted_password, from_email, from_name)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (owner, row["label"], row["host"], int(row["port"]),
                 row["encryption"], row["username"],
                 encrypt_secret(row["password"]), row["from_email"],
                 row["from_name"] or None))
            _audit(conn, user["id"], "smtp_server_created", "smtp_server",
                   cur.lastrowid, {"label": row["label"], "import": True})
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return False, f"Import failed, nothing was added: {exc}", 0
    return True, f"{len(rows)} server(s) imported.", len(rows)


# ============================================================== SMTP backup
def _public_backup(row: dict) -> dict:
    """SmtpBackupService::list never includes any password material."""
    d = dict(row)
    d.pop("encrypted_password", None)
    return d


def list_smtp_backups(conn, user: dict):
    """Web: any SmtpAccessMiddleware-permitted user sees ALL backups
    (passwords excluded); anyone else sees only their own contributions.
    Status is normalised: an 'added' row whose server is gone reads
    as 'available' again."""
    if user["role"] == "admin" or user.get("can_manage_own_smtp"):
        rows = _rows(conn, "SELECT * FROM smtp_server_backups ORDER BY created_at DESC, id DESC")
    else:
        rows = _rows(conn,
                     "SELECT * FROM smtp_server_backups WHERE contributor_user_id=?"
                     " ORDER BY created_at DESC, id DESC", (user["id"],))
    out = []
    for r in rows:
        d = _public_backup(r)
        if d["status"] == "added" and d.get("added_smtp_server_id") is not None:
            gone = conn.execute("SELECT 1 FROM smtp_servers WHERE id=?",
                                (d["added_smtp_server_id"],)).fetchone() is None
            if gone:
                d["status"] = "available"
        out.append(d)
    return out


def backup_contributors(conn, user: dict):
    """Web SmtpBackupService::list contributors aggregation
    (countsByContributor: email/name/server_count)."""
    if user["role"] != "admin" and not user.get("can_manage_own_smtp"):
        rows = _rows(conn,
                     "SELECT contributor_name, contributor_email, COUNT(*) AS server_count"
                     " FROM smtp_server_backups WHERE contributor_user_id=?"
                     " GROUP BY contributor_name, contributor_email",
                     (user["id"],))
    else:
        rows = _rows(conn,
                     "SELECT contributor_name, contributor_email, COUNT(*) AS server_count"
                     " FROM smtp_server_backups"
                     " GROUP BY contributor_name, contributor_email"
                     " ORDER BY server_count DESC")
    return rows


def my_contributions(conn, user_id):
    """Web GET /api/smtp-backup/my-contributions.php — the caller's own
    contributed backups, passwords excluded."""
    return [_public_backup(r) for r in _rows(
        conn, "SELECT * FROM smtp_server_backups WHERE contributor_user_id=?"
              " ORDER BY created_at DESC, id DESC", (user_id,))]


def my_backup_count(conn, user_id):
    return conn.execute(
        "SELECT COUNT(*) FROM smtp_server_backups WHERE contributor_user_id=?",
        (user_id,)).fetchone()[0]


def submit_smtp_backup(conn, user: dict, data: dict):
    err = validate_server_input(data)
    if err:
        return False, err, None
    if not data.get("password"):
        return False, "Password is required.", None
    if len(data["password"]) > 10000:
        return False, "Password must be at most 10000 characters.", None
    cur = conn.execute(
        "INSERT INTO smtp_server_backups (contributor_user_id, contributor_name,"
        " contributor_email, created_by_user_id, label, host, port, encryption,"
        " username, encrypted_password, from_email, from_name)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (user["id"], user["name"], user["email"], user["id"],
         data["label"].strip(), data["host"].strip(), int(data["port"]),
         data["encryption"], data["username"].strip(),
         encrypt_secret(data["password"]), data["from_email"].strip(),
         data.get("from_name") or None))
    _audit(conn, user["id"], "smtp_backup_contributed", "smtp_server_backup",
           cur.lastrowid, {"label": data["label"].strip()})
    conn.commit()
    return True, "SMTP backup submitted. Thank you for contributing.", cur.lastrowid


def update_smtp_backup(conn, user: dict, backup_id, data: dict):
    """Desktop-only (the web app has no backup edit): an admin edits any
    backup, a contributor edits only their own. Blank password keeps the
    current one; contributor attribution never changes. Note: editing a
    backup does NOT change a server already added to the pool from it —
    that is a separate row; edit it on the SMTP Servers page."""
    err = validate_server_input(data)
    if err:
        return False, err
    row = _row(conn, "SELECT * FROM smtp_server_backups WHERE id=?", (backup_id,))
    if not row:
        return False, "Backup not found."
    if user["role"] != "admin" and row["contributor_user_id"] != user["id"]:
        return False, "You can only edit your own contributed backups."
    if data.get("password") and len(data["password"]) > 10000:
        return False, "Password must be at most 10000 characters."
    password = (encrypt_secret(data["password"]) if data.get("password")
                else row["encrypted_password"])
    conn.execute(
        "UPDATE smtp_server_backups SET label=?, host=?, port=?, encryption=?,"
        " username=?, encrypted_password=?, from_email=?, from_name=?"
        " WHERE id=?",
        (data["label"].strip(), data["host"].strip(), int(data["port"]),
         data["encryption"], data["username"].strip(), password,
         data["from_email"].strip(), data.get("from_name") or None, backup_id))
    _audit(conn, user["id"], "smtp_backup_updated", "smtp_server_backup", backup_id)
    conn.commit()
    msg = "Backup updated."
    if row["status"] == "added":
        msg += (" The server already added to the pool from this backup is"
                " unchanged — edit it on the SMTP Servers page.")
    return True, msg


def reveal_backup_password(conn, user: dict, backup_id):
    if user["role"] != "admin":
        return False, "Only an admin can reveal a backup password.", None
    row = _row(conn, "SELECT * FROM smtp_server_backups WHERE id=?", (backup_id,))
    if not row:
        return False, "Backup not found.", None
    _audit(conn, user["id"], "smtp_backup_password_revealed",
           "smtp_server_backup", backup_id)
    conn.commit()
    return True, "Password revealed (audit-logged).", decrypt_secret(row["encrypted_password"])


def add_backup_to_pool(conn, user: dict, backup_id):
    """Web SmtpBackupService::addToPool — ADMIN ONLY, creates a
    GLOBAL-pool server (owner_user_id=NULL). Only 'available' backups,
    or 'added' ones whose server is gone (added_smtp_server_id NULL),
    can be added. Audited."""
    if user["role"] != "admin":
        return False, "Only an admin can add a backup to the pool."
    row = _row(conn, "SELECT * FROM smtp_server_backups WHERE id=?", (backup_id,))
    if not row:
        return False, "Backup not found."
    if row["status"] == "added" and row.get("added_smtp_server_id") is not None:
        return False, "This backup is already in the pool."
    cur = conn.execute(
        "INSERT INTO smtp_servers (owner_user_id, label, host, port, encryption,"
        " username, encrypted_password, from_email, from_name)"
        " VALUES (NULL,?,?,?,?,?,?,?,?)",
        (row["label"], row["host"], row["port"], row["encryption"],
         row["username"], row["encrypted_password"], row["from_email"],
         row["from_name"]))
    conn.execute(
        "UPDATE smtp_server_backups SET status='added', added_smtp_server_id=?,"
        " added_at=CURRENT_TIMESTAMP WHERE id=?", (cur.lastrowid, backup_id))
    _audit(conn, user["id"], "smtp_backup_added_to_pool", "smtp_server_backup",
           backup_id, {"smtp_server_id": cur.lastrowid})
    conn.commit()
    return True, "Backup added to the SMTP pool."


def bulk_add_backups_to_pool(conn, user: dict, backup_ids):
    """Web: POST /api/smtp-backup/bulk-add-to-pool.php — max 200 ids,
    per-item results with failures[] (id + message). Returns
    (added, skipped, failures)."""
    ids = list(backup_ids or [])[:200]
    added, skipped, failures = 0, 0, []
    for bid in ids:
        ok, msg = add_backup_to_pool(conn, user, bid)
        if ok:
            added += 1
        else:
            skipped += 1
            failures.append({"id": bid, "message": msg})
    return added, skipped, failures


def delete_smtp_backup(conn, user: dict, backup_id):
    """Web: POST /api/smtp-backup/delete.php — admin only (AdminMiddleware)."""
    if user["role"] != "admin":
        return False
    row = _row(conn, "SELECT * FROM smtp_server_backups WHERE id=?", (backup_id,))
    if not row:
        return False
    cur = conn.execute("DELETE FROM smtp_server_backups WHERE id=?", (backup_id,))
    _audit(conn, user["id"], "smtp_backup_deleted", "smtp_server_backup", backup_id)
    conn.commit()
    return cur.rowcount > 0


def import_backup_csv(conn, user: dict, path: str, as_contributor: bool = False):
    """Two web endpoints, one function:
    - import-mine (as_contributor=True, any logged-in user): every row
      is forced to the actor as contributor; audit
      smtp_backup_imported_by_contributor.
    - admin import (as_contributor=False, admin only): every row needs
      a valid giver_email; the contributor is resolved by email
      (UserRepository::findByEmail, NULL if unknown); audit
      smtp_backup_imported.
    Both use the shared credential-file rules (5 MB / 5,000 rows /
    aliases / encryption normalisation / first bad row fails the file)
    and insert in one transaction."""
    ok, err, rows = _read_credential_csv(path)
    if not ok:
        return False, err, 0
    if not as_contributor and user["role"] != "admin":
        return False, "Only an admin can import backups for other contributors.", 0
    if not as_contributor:
        for n, row in enumerate(rows, start=2):
            giver = row.get("giver_email", "")
            if not giver or "@" not in giver or len(giver) > 190:
                return False, f"Row {n}: a valid giver_email is required.", 0
    try:
        for row in rows:
            if as_contributor:
                contributor, name, email = user["id"], user["name"], user["email"]
            else:
                found = conn.execute(
                    "SELECT id FROM users WHERE email=?",
                    (row["giver_email"].strip().lower(),)).fetchone()
                contributor = found[0] if found else None
                name = row.get("giver_name") or row["giver_email"]
                email = row["giver_email"]
            conn.execute(
                "INSERT INTO smtp_server_backups (contributor_user_id,"
                " contributor_name, contributor_email, created_by_user_id, label,"
                " host, port, encryption, username, encrypted_password, from_email,"
                " from_name) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (contributor, name, email, user["id"], row["label"],
                 row["host"], int(row["port"]), row["encryption"],
                 row["username"], encrypt_secret(row["password"]),
                 row["from_email"], row["from_name"] or None))
        _audit(conn, user["id"],
               "smtp_backup_imported_by_contributor" if as_contributor
               else "smtp_backup_imported", "smtp_server_backup", None,
               {"imported": len(rows)})
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return False, f"Import failed, nothing was added: {exc}", 0
    return True, f"{len(rows)} backup server(s) imported.", len(rows)


# ================================================================ settings
def get_setting(conn, key, default=None):
    row = _row(conn, "SELECT value FROM app_settings WHERE key=?", (key,))
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES (?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)))
    conn.commit()
