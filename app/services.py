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
from datetime import datetime, timezone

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


# ---------------------------------------------------------------- dashboard
def dashboard_summary(conn, user_id: int) -> dict:
    c = conn.execute(
        "SELECT COUNT(*) total,"
        " SUM(status IN ('queued','running')) running,"
        " SUM(status='completed') completed, SUM(status='draft') draft,"
        " SUM(total_recipients) total_recipients,"
        " SUM(submitted_count) submitted, SUM(failed_count) failed,"
        " SUM(bounced_count) bounced FROM campaigns WHERE user_id=?",
        (user_id,)).fetchone()
    return {
        "total": c[0] or 0, "running": c[1] or 0, "completed": c[2] or 0,
        "draft": c[3] or 0, "total_recipients": c[4] or 0,
        "submitted": c[5] or 0, "failed": c[6] or 0, "bounced": c[7] or 0,
    }


def recent_campaigns(conn, user_id: int, limit: int = 10):
    return _rows(conn,
                 "SELECT * FROM campaigns WHERE user_id=? ORDER BY updated_at DESC, id DESC LIMIT ?",
                 (user_id, limit))


def analytics_summary(conn, user_id: int) -> dict:
    """Local analytics (web Phase 8 webhooks not built; counts come from
    campaign_recipients / email_jobs, i.e. real local data only)."""
    r = conn.execute(
        "SELECT status, COUNT(*) n FROM campaign_recipients cr"
        " JOIN campaigns c ON c.id=cr.campaign_id WHERE c.user_id=?"
        " GROUP BY status", (user_id,)).fetchall()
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


# ---------------------------------------------------------------- contacts
def list_contacts(conn, user_id, search="", status="", limit=500, list_id=None,
                  offset=0):
    """Web: GET /api/contacts/list.php — q/status/list_id filters, 25/page.
    Desktop default limit 500 keeps the table usable; callers needing a
    page pass limit=25 + offset."""
    sql = "SELECT * FROM contacts WHERE user_id=?"
    params: list = [user_id]
    if list_id:
        sql += (" AND id IN (SELECT contact_id FROM contact_list_members"
                " WHERE list_id=?)")
        params.append(list_id)
    if search:
        sql += " AND (email LIKE ? OR first_name LIKE ? OR last_name LIKE ?)"
        params += [f"%{search}%"] * 3
    if status:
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
    if status:
        sql += " AND status=?"
        params.append(status)
    return conn.execute(sql, params).fetchone()[0]


def create_contact(conn, user_id, email, first_name=None, last_name=None,
                   status="subscribed", custom_data=None, list_id=None,
                   new_list_name=None):
    """Web: POST /api/contacts/create.php (ContactController::create).
    - custom_data keys must be variable1..variable10, each <= 1000 chars.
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
        if not re.match(r"^variable(?:10|[1-9])$", str(key)) or not isinstance(value, str):
            return False, "Personalization variables must be variable1 through variable10.", None
        value = value.strip()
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
    if is_suppressed(conn, user_id, email):
        status = "unsubscribed"
    elif status not in CONTACT_STATUSES:
        return False, "Invalid contact status.", None
    cur = conn.execute(
        "INSERT INTO contacts (user_id, email, first_name, last_name, status, custom_data)"
        " VALUES (?,?,?,?,?,?)",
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
    conn.execute(
        "UPDATE contacts SET first_name=?, last_name=?, status=?,"
        " updated_at=CURRENT_TIMESTAMP WHERE id=?",
        ((fields.get("first_name") or "").strip()[:100] or None,
         (fields.get("last_name") or "").strip()[:100] or None,
         status, contact_id))
    # ContactService::update keeps status <-> unsubscribe_list in sync both ways.
    if status in ("unsubscribed", "bounced", "blocked") and old_status == "subscribed":
        conn.execute(
            "INSERT OR IGNORE INTO unsubscribe_list (user_id, email, source)"
            " VALUES (?,?, 'manual')", (user_id, email))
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
    n = 0
    for cid in ids:
        if delete_contact(conn, user_id, cid):
            n += 1
    return n


def export_contacts_csv(conn, user_id, path) -> int:
    import csv
    rows = list_contacts(conn, user_id, limit=100000)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["email", "first_name", "last_name", "status", "created_at"])
        for r in rows:
            w.writerow([sanitize_export_cell(r["email"]),
                        sanitize_export_cell(r.get("first_name")),
                        sanitize_export_cell(r.get("last_name")),
                        sanitize_export_cell(r["status"]),
                        sanitize_export_cell(r.get("created_at"))])
    return len(rows)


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


# ------------------------------------------------------------- contact lists
def list_contact_lists(conn, user_id):
    return _rows(conn,
                 "SELECT l.*, (SELECT COUNT(*) FROM contact_list_members m"
                 " WHERE m.list_id=l.id) member_count FROM contact_lists l"
                 " WHERE l.user_id=? ORDER BY l.created_at DESC, l.id DESC", (user_id,))


def create_contact_list(conn, user_id, name, description=None):
    if not name.strip():
        return False, "List name is required.", None
    cur = conn.execute(
        "INSERT INTO contact_lists (user_id, name, description) VALUES (?,?,?)",
        (user_id, name.strip(), description or None))
    conn.commit()
    return True, "List created.", cur.lastrowid


def update_contact_list(conn, user_id, list_id, name, description=None):
    if not name.strip():
        return False, "List name is required."
    cur = conn.execute(
        "UPDATE contact_lists SET name=?, description=?, updated_at=CURRENT_TIMESTAMP"
        " WHERE id=? AND user_id=?", (name.strip(), description or None, list_id, user_id))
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


# ---------------------------------------------------------------- templates
def list_templates(conn, user_id):
    return _rows(conn, "SELECT * FROM email_templates WHERE user_id=?"
                       " ORDER BY created_at DESC, id DESC", (user_id,))


def create_template(conn, user_id, name, subject=None, html_body=None,
                    plain_text_body=None):
    if not name.strip():
        return False, "Template name is required.", None
    cur = conn.execute(
        "INSERT INTO email_templates (user_id, name, subject, html_body, plain_text_body)"
        " VALUES (?,?,?,?,?)",
        (user_id, name.strip(), subject, html_body, plain_text_body))
    conn.commit()
    return True, "Template created.", cur.lastrowid


def update_template(conn, user_id, template_id, name, subject, html_body,
                    plain_text_body):
    if not name.strip():
        return False, "Template name is required."
    cur = conn.execute(
        "UPDATE email_templates SET name=?, subject=?, html_body=?,"
        " plain_text_body=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?",
        (name.strip(), subject, html_body, plain_text_body, template_id, user_id))
    conn.commit()
    return (True, "Template updated.") if cur.rowcount else (False, "Template not found.")


def duplicate_template(conn, user_id, template_id):
    t = _row(conn, "SELECT * FROM email_templates WHERE id=? AND user_id=?",
             (template_id, user_id))
    if not t:
        return False, "Template not found.", None
    return create_template(conn, user_id, f"{t['name']} (copy)", t["subject"],
                           t["html_body"], t["plain_text_body"])


def delete_template(conn, user_id, template_id):
    cur = conn.execute("DELETE FROM email_templates WHERE id=? AND user_id=?",
                       (template_id, user_id))
    conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------- campaigns
def validate_campaign(data: dict) -> str | None:
    """CampaignService::validate — name<=190, subject<=255 required,
    sender_name<=150, sender_email valid <=190, html_body required."""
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


def list_campaigns(conn, user_id):
    return _rows(conn, "SELECT * FROM campaigns WHERE user_id=?"
                       " ORDER BY updated_at DESC, id DESC", (user_id,))


def get_campaign(conn, user_id, campaign_id):
    return _row(conn, "SELECT * FROM campaigns WHERE id=? AND user_id=?",
                (campaign_id, user_id))


def create_campaign(conn, user_id, data: dict):
    err = validate_campaign(data)
    if err:
        return False, err, None
    cfg = load_settings()
    cur = conn.execute(
        "INSERT INTO campaigns (user_id, contact_list_id, smtp_server_id,"
        " send_interval_seconds, batch_size, name, subject, sender_name,"
        " sender_email, html_body, plain_text_body)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (user_id, data.get("contact_list_id"), data.get("smtp_server_id"),
         int(data.get("send_interval_seconds") or 30),
         int(data.get("batch_size") or cfg["queue_batch_size"]),
         data["name"].strip(), data["subject"], data.get("sender_name") or "",
         data.get("sender_email") or "", data["html_body"],
         data.get("plain_text_body")))
    conn.commit()
    return True, "Campaign created.", cur.lastrowid


def update_campaign(conn, user_id, campaign_id, data: dict):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] not in ("draft", "paused"):
        return False, "Only draft or paused campaigns can be edited."
    err = validate_campaign(data)
    if err:
        return False, err
    conn.execute(
        "UPDATE campaigns SET contact_list_id=?, smtp_server_id=?,"
        " send_interval_seconds=?, batch_size=?, name=?, subject=?,"
        " sender_name=?, sender_email=?, html_body=?, plain_text_body=?,"
        " updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (data.get("contact_list_id"), data.get("smtp_server_id"),
         int(data.get("send_interval_seconds") or 30),
         int(data.get("batch_size") or 1), data["name"].strip(),
         data["subject"], data.get("sender_name") or "",
         data.get("sender_email") or "", data["html_body"],
         data.get("plain_text_body"), campaign_id))
    conn.commit()
    return True, "Campaign updated."


def delete_campaign(conn, user_id, campaign_id):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] not in ("draft", "paused", "completed", "cancelled", "failed"):
        return False, "Only draft, paused or ended campaigns can be deleted."
    conn.execute("DELETE FROM attachments WHERE campaign_id=?", (campaign_id,))
    conn.execute("DELETE FROM email_jobs WHERE campaign_id=?", (campaign_id,))
    conn.execute("DELETE FROM campaign_recipients WHERE campaign_id=?", (campaign_id,))
    conn.execute("DELETE FROM campaigns WHERE id=?", (campaign_id,))
    conn.commit()
    return True, "Campaign deleted."


def delete_many_campaigns(conn, user_id, ids):
    """Web: POST /api/campaigns/delete.php with ids[] — deletes what it
    can, skips active/in-flight campaigns."""
    deleted, skipped = 0, 0
    for cid in ids:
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


def update_recipient_override(conn, user_id, campaign_id, recipient_id,
                              subject_override=None, html_body_override=None,
                              plain_text_body_override=None):
    """Web: POST /api/campaigns/recipient-update.php
    (CampaignRecipientOverrideService::update). Only a PAUSED campaign,
    only a still-pending recipient; an enabled override must not be
    empty (subject <=255, bodies <=500000 chars); clearing an override
    (None) falls back to the campaign content."""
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
    conn.commit()
    return True, "This recipient email was updated. Other pending emails are unchanged."


def campaign_stats(conn, user_id, campaign_id):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return None
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM campaign_recipients"
        " WHERE campaign_id=? GROUP BY status", (campaign_id,))}
    return {"campaign": camp, "recipients_by_status": counts,
            "total": sum(counts.values())}


def _set_status(conn, campaign_id, status, extra=""):
    conn.execute(f"UPDATE campaigns SET status=?, updated_at=CURRENT_TIMESTAMP"
                 f"{extra} WHERE id=?", (status, campaign_id))
    conn.commit()


def start_campaign(conn, user_id, campaign_id, smtp_factory=None):
    """CampaignLifecycleService::start — draft only, subject+body required,
    list required, at least one active SMTP server, at least one eligible
    recipient; snapshots recipients + creates one email_job each."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] != "draft":
        return False, "This campaign has already been started."
    if not (camp["subject"] or "").strip() or not camp["html_body"]:
        return False, "Subject and HTML body are required before starting."
    if not camp["contact_list_id"]:
        return False, "Select a recipient list before starting this campaign."
    pool = (smtp_factory or SmtpPool)(conn, user_id,
                                      camp.get("smtp_server_id"))
    if pool.active_server_count() == 0:
        return False, "No active SMTP server is configured yet. Add one in SMTP Servers."
    eligible = eligible_for_list(conn, camp["contact_list_id"], user_id)
    if not eligible:
        return False, ("No eligible recipients in the selected list — everyone may be"
                       " unsubscribed/bounced/blocked, or the list is empty.")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    recipient_ids = []
    for c in eligible:
        custom = c.get("custom_data")
        name = f"{c.get('first_name') or ''} {c.get('last_name') or ''}".strip()
        cur = conn.execute(
            "INSERT INTO campaign_recipients (campaign_id, contact_id,"
            " email_snapshot, name_snapshot, custom_data_snapshot)"
            " VALUES (?,?,?,?,?)",
            (campaign_id, c["id"], c["email"], name or None, custom))
        recipient_ids.append(cur.lastrowid)
        conn.execute(
            "INSERT INTO email_jobs (campaign_id, campaign_recipient_id,"
            " smtp_server_id) VALUES (?,?,?)",
            (campaign_id, cur.lastrowid, camp.get("smtp_server_id")))
    conn.execute(
        "UPDATE campaigns SET status='queued', total_recipients=?,"
        " started_at=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (len(recipient_ids), now, campaign_id))
    _audit(conn, user_id, "campaign_started", "campaign", campaign_id,
           {"recipient_count": len(recipient_ids)})
    conn.commit()
    return True, (f"Campaign queued — {len(recipient_ids)} recipient(s)."
                  " The worker will begin sending shortly.")


def pause_campaign(conn, user_id, campaign_id):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp or camp["status"] not in ("queued", "running"):
        return False, "Campaign not found or not currently running."
    # If nothing is left to send, the web service marks it completed instead.
    left = conn.execute(
        "SELECT COUNT(*) FROM email_jobs WHERE campaign_id=? AND status IN"
        " ('pending','processing')", (campaign_id,)).fetchone()[0]
    if left == 0:
        _set_status(conn, campaign_id, "completed",
                    ", completed_at=CURRENT_TIMESTAMP")
        return True, "Campaign was already finished and is now marked completed."
    _set_status(conn, campaign_id, "paused")
    _audit(conn, user_id, "campaign_paused", "campaign", campaign_id)
    conn.commit()
    return True, "Campaign paused. No new sends will start until resumed."


def resume_campaign(conn, user_id, campaign_id):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp or camp["status"] != "paused":
        return False, "Campaign not found or not currently paused."
    conn.execute(
        "UPDATE email_jobs SET available_at=CURRENT_TIMESTAMP WHERE campaign_id=?"
        " AND status='pending'", (campaign_id,))
    _set_status(conn, campaign_id, "queued")
    _audit(conn, user_id, "campaign_resumed", "campaign", campaign_id)
    conn.commit()
    return True, "Campaign resumed and queued for the worker."


def cancel_campaign(conn, user_id, campaign_id):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp or camp["status"] in ("completed", "cancelled"):
        return False, "Campaign not found or already ended."
    if camp["status"] == "draft":
        return False, "A draft campaign cannot be cancelled — delete it instead."
    cur = conn.execute(
        "UPDATE email_jobs SET status='cancelled' WHERE campaign_id=?"
        " AND status IN ('pending','processing')", (campaign_id,))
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
        return False, "Cannot retry a draft or cancelled campaign."
    failed = conn.execute(
        "SELECT cr.id FROM campaign_recipients cr JOIN email_jobs j"
        " ON j.campaign_recipient_id=cr.id WHERE cr.campaign_id=?"
        " AND j.status='failed'", (campaign_id,)).fetchall()
    if not failed:
        return False, "There are no failed sends to retry."
    for (rid,) in failed:
        conn.execute(
            "UPDATE email_jobs SET status='pending', attempts=0,"
            " available_at=CURRENT_TIMESTAMP, last_error=NULL"
            " WHERE campaign_recipient_id=? AND status='failed'", (rid,))
        conn.execute(
            "UPDATE campaign_recipients SET status='pending', error_message=NULL"
            " WHERE id=?", (rid,))
    if camp["status"] in ("completed", "failed"):
        conn.execute(
            "UPDATE campaigns SET status='queued', completed_at=NULL,"
            " updated_at=CURRENT_TIMESTAMP WHERE id=?", (campaign_id,))
    conn.execute(
        "UPDATE campaigns SET failed_count=(SELECT COUNT(*) FROM campaign_recipients"
        " WHERE campaign_id=? AND status='failed') WHERE id=?",
        (campaign_id, campaign_id))
    _audit(conn, user_id, "campaign_retry_failed", "campaign", campaign_id,
           {"retried": len(failed)})
    conn.commit()
    return True, f"{len(failed)} failed send(s) reset to pending."


def restart_campaign(conn, user_id, campaign_id):
    """Restart an ended campaign as a fresh draft (web restartAsDraft)."""
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if camp["status"] not in ("completed", "failed", "cancelled"):
        return False, "Only an ended campaign can be restarted."
    conn.execute("DELETE FROM email_jobs WHERE campaign_id=?", (campaign_id,))
    conn.execute("DELETE FROM campaign_recipients WHERE campaign_id=?",
                 (campaign_id,))
    conn.execute(
        "UPDATE campaigns SET status='draft', total_recipients=0,"
        " submitted_count=0, sent_count=0, failed_count=0, delivered_count=0,"
        " bounced_count=0, started_at=NULL, completed_at=NULL,"
        " updated_at=CURRENT_TIMESTAMP WHERE id=?", (campaign_id,))
    conn.commit()
    return True, "Campaign restarted as a draft."


def test_send(conn, user_id, campaign_id, to_email, smtp_factory=None):
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found."
    if not is_valid_email((to_email or "").strip().lower()):
        return False, "Enter a valid test email address."
    pool = (smtp_factory or SmtpPool)(conn, user_id, camp.get("smtp_server_id"))
    # Web: prefer a contact with the same email, else sample the
    # campaign's recipient list, so {{first_name}} etc. render real data.
    sample = {"first_name": "Test", "last_name": "User", "email": to_email}
    contact = _row(conn, "SELECT * FROM contacts WHERE user_id=? AND email=?",
                   (user_id, to_email.strip().lower()))
    if contact is None and camp.get("contact_list_id"):
        eligible = eligible_for_list(conn, camp["contact_list_id"], user_id)
        contact = eligible[0] if eligible else None
    if contact is not None:
        sample = variables_for_contact(contact)
        sample["email"] = contact.get("email") or to_email
    ok, _sid, err = pool.send_email(
        camp.get("sender_name") or "", camp.get("sender_email") or "",
        to_email, render(camp["subject"], sample),
        render(camp["html_body"], sample), render(camp.get("plain_text_body"), sample))
    return (True, "Test email sent.") if ok else (False, f"Test send failed: {err}")


def refresh_campaign_counts(conn, campaign_id):
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM campaign_recipients"
        " WHERE campaign_id=? GROUP BY status", (campaign_id,))}
    sent = counts.get("sent", 0) + counts.get("delivered", 0)
    conn.execute(
        "UPDATE campaigns SET sent_count=?, failed_count=?, delivered_count=?,"
        " bounced_count=?, submitted_count=?, updated_at=CURRENT_TIMESTAMP"
        " WHERE id=?",
        (sent, counts.get("failed", 0), counts.get("delivered", 0),
         counts.get("bounced", 0), counts.get("submitted", 0), campaign_id))
    conn.commit()


# -------------------------------------------------------------- attachments
def list_attachments(conn, user_id, campaign_id):
    if not get_campaign(conn, user_id, campaign_id):
        return []
    return _rows(conn, "SELECT * FROM attachments WHERE campaign_id=? ORDER BY id",
                 (campaign_id,))


def add_attachment(conn, user_id, campaign_id, src_path):
    """AttachmentService: 4 MB/file, 7 MB/campaign, allow-list by extension."""
    import mimetypes
    camp = get_campaign(conn, user_id, campaign_id)
    if not camp:
        return False, "Campaign not found.", None
    if camp["status"] != "draft":
        return False, "Attachments can only be added to draft campaigns.", None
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
    os.makedirs(ATTACHMENTS_DIR, exist_ok=True)
    stored = f"{uuid.uuid4().hex}{ext}"
    dest = os.path.join(ATTACHMENTS_DIR, stored)
    with open(src_path, "rb") as src, open(dest, "wb") as out:
        out.write(src.read())
    mime = mimetypes.guess_type(src_path)[0] or "application/octet-stream"
    cur = conn.execute(
        "INSERT INTO attachments (campaign_id, uploaded_by, original_filename,"
        " stored_filename, mime_type, size_bytes, storage_path)"
        " VALUES (?,?,?,?,?,?,?)",
        (campaign_id, user_id, os.path.basename(src_path), stored, mime, size, dest))
    conn.commit()
    return True, "Attachment added.", cur.lastrowid


def delete_attachment(conn, user_id, campaign_id, attachment_id):
    att = _row(conn, "SELECT * FROM attachments WHERE id=? AND campaign_id=?",
               (attachment_id, campaign_id))
    if not att or not get_campaign(conn, user_id, campaign_id):
        return False
    try:
        os.remove(att["storage_path"])
    except OSError:
        pass
    conn.execute("DELETE FROM attachments WHERE id=?", (attachment_id,))
    conn.commit()
    return True


# ------------------------------------------------------------- SMTP servers
def smtp_owner_scope(user: dict):
    """Admins see the global pool (owner NULL); a user with permission
    sees global + their own. Others see nothing (web SmtpAccessMiddleware)."""
    return None if user["role"] == "admin" else user["id"]


def list_smtp_servers(conn, user: dict):
    if user["role"] == "admin":
        return _rows(conn, "SELECT * FROM smtp_servers WHERE owner_user_id IS NULL"
                           " ORDER BY id")
    return _rows(conn,
                 "SELECT * FROM smtp_servers WHERE owner_user_id IS NULL"
                 " OR owner_user_id=? ORDER BY id", (user["id"],))


def create_smtp_server(conn, user: dict, data: dict):
    err = validate_server_input(data)
    if err:
        return False, err, None
    if not data.get("password"):
        return False, "Password is required.", None
    owner = None if user["role"] == "admin" else user["id"]
    cur = conn.execute(
        "INSERT INTO smtp_servers (owner_user_id, label, host, port, encryption,"
        " username, encrypted_password, from_email, from_name)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (owner, data["label"].strip(), data["host"].strip(),
         int(data["port"]), data["encryption"], data["username"].strip(),
         encrypt_secret(data["password"]), data["from_email"].strip(),
         data.get("from_name") or None))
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
    password = (encrypt_secret(data["password"]) if data.get("password")
                else row["encrypted_password"])
    conn.execute(
        "UPDATE smtp_servers SET label=?, host=?, port=?, encryption=?,"
        " username=?, encrypted_password=?, from_email=?, from_name=?,"
        " updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (data["label"].strip(), data["host"].strip(), int(data["port"]),
         data["encryption"], data["username"].strip(), password,
         data["from_email"].strip(), data.get("from_name") or None, server_id))
    conn.commit()
    return True, "SMTP server updated."


def delete_smtp_server(conn, user: dict, server_id):
    row = _row(conn, "SELECT * FROM smtp_servers WHERE id=?", (server_id,))
    if not row or (user["role"] != "admin" and row["owner_user_id"] != user["id"]):
        return False
    cur = conn.execute("DELETE FROM smtp_servers WHERE id=?", (server_id,))
    conn.commit()
    return cur.rowcount > 0


def reactivate_smtp_server(conn, user: dict, server_id):
    row = _row(conn, "SELECT * FROM smtp_servers WHERE id=?", (server_id,))
    if not row or (user["role"] != "admin" and row["owner_user_id"] != user["id"]):
        return False, "Server not found."
    conn.execute(
        "UPDATE smtp_servers SET status='active', consecutive_failures=0,"
        " last_error=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=?", (server_id,))
    conn.commit()
    return True, "Server reactivated."


def import_smtp_csv(conn, user: dict, path: str):
    """Required columns (web template): label,host,port,username,password,
    from_email. Encryption defaults to tls; from_name optional."""
    import csv
    if not path.lower().endswith(".csv"):
        return False, "Only .csv files are accepted.", 0
    owner = None if user["role"] == "admin" else user["id"]
    added, errors = 0, []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = {h.strip().lower() for h in (reader.fieldnames or [])}
        missing = {"label", "host", "username", "password", "from_email"} - headers
        if missing:
            return False, f"Missing required column(s): {', '.join(sorted(missing))}.", 0
        for n, row in enumerate(reader, start=2):
            row = {(k or "").strip().lower(): (v or "").strip()
                   for k, v in row.items()}
            data = {"label": row.get("label", ""), "host": row.get("host", ""),
                    "port": row.get("port") or "587",
                    "encryption": row.get("encryption") or "tls",
                    "username": row.get("username", ""),
                    "password": row.get("password", ""),
                    "from_email": row.get("from_email", ""),
                    "from_name": row.get("from_name", "")}
            err = validate_server_input(data)
            if err or not data["password"]:
                errors.append(f"Row {n}: {err or 'Password is required.'}")
                continue
            conn.execute(
                "INSERT INTO smtp_servers (owner_user_id, label, host, port,"
                " encryption, username, encrypted_password, from_email, from_name)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (owner, data["label"], data["host"], int(data["port"]),
                 data["encryption"], data["username"],
                 encrypt_secret(data["password"]), data["from_email"],
                 data["from_name"] or None))
            added += 1
    conn.commit()
    msg = f"{added} server(s) imported."
    if errors:
        msg += " Skipped: " + "; ".join(errors[:5])
    return True, msg, added


# -------------------------------------------------------------- SMTP backup
def list_smtp_backups(conn, user: dict):
    if user["role"] == "admin" or user.get("can_manage_own_smtp"):
        return _rows(conn, "SELECT * FROM smtp_server_backups ORDER BY created_at DESC, id DESC")
    return _rows(conn,
                 "SELECT * FROM smtp_server_backups WHERE contributor_user_id=?"
                 " ORDER BY created_at DESC, id DESC", (user["id"],))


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
    conn.commit()
    return True, "SMTP backup submitted. Thank you for contributing.", cur.lastrowid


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
    if user["role"] != "admin" and not user.get("can_manage_own_smtp"):
        return False, "You do not have permission to add servers to the pool."
    row = _row(conn, "SELECT * FROM smtp_server_backups WHERE id=?", (backup_id,))
    if not row:
        return False, "Backup not found."
    if row["status"] == "added":
        return False, "This backup is already in the pool."
    owner = None if user["role"] == "admin" else user["id"]
    cur = conn.execute(
        "INSERT INTO smtp_servers (owner_user_id, label, host, port, encryption,"
        " username, encrypted_password, from_email, from_name)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (owner, row["label"], row["host"], row["port"], row["encryption"],
         row["username"], row["encrypted_password"], row["from_email"],
         row["from_name"]))
    conn.execute(
        "UPDATE smtp_server_backups SET status='added', added_smtp_server_id=?,"
        " added_at=CURRENT_TIMESTAMP WHERE id=?", (cur.lastrowid, backup_id))
    conn.commit()
    return True, "Backup added to the SMTP pool."


def bulk_add_backups_to_pool(conn, user: dict, backup_ids):
    """Web: POST /api/smtp-backup/bulk-add-to-pool.php — adds each
    selected backup to the pool, counts successes."""
    added, skipped = 0, 0
    for bid in backup_ids:
        ok, _msg = add_backup_to_pool(conn, user, bid)
        if ok:
            added += 1
        else:
            skipped += 1
    return added, skipped


def delete_smtp_backup(conn, user: dict, backup_id):
    row = _row(conn, "SELECT * FROM smtp_server_backups WHERE id=?", (backup_id,))
    if not row:
        return False
    if user["role"] != "admin" and row["contributor_user_id"] != user["id"]:
        return False
    cur = conn.execute("DELETE FROM smtp_server_backups WHERE id=?", (backup_id,))
    conn.commit()
    return cur.rowcount > 0


def import_backup_csv(conn, user: dict, path: str, as_contributor: bool = False):
    """Backup template columns: label,host,port,encryption,username,password,
    from_email,from_name,giver_name,giver_email."""
    import csv
    if not path.lower().endswith(".csv"):
        return False, "Only .csv files are accepted.", 0
    added = 0
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = {h.strip().lower() for h in (reader.fieldnames or [])}
        missing = {"label", "host", "username", "password", "from_email"} - headers
        if missing:
            return False, f"Missing required column(s): {', '.join(sorted(missing))}.", 0
        for row in reader:
            row = {(k or "").strip().lower(): (v or "").strip()
                   for k, v in row.items()}
            data = {"label": row.get("label", ""), "host": row.get("host", ""),
                    "port": row.get("port") or "587",
                    "encryption": row.get("encryption") or "tls",
                    "username": row.get("username", ""),
                    "password": row.get("password", ""),
                    "from_email": row.get("from_email", ""),
                    "from_name": row.get("from_name", "")}
            if validate_server_input(data) or not data["password"]:
                continue
            name = row.get("giver_name") or user["name"]
            email = row.get("giver_email") or user["email"]
            contributor = user["id"] if as_contributor else None
            conn.execute(
                "INSERT INTO smtp_server_backups (contributor_user_id,"
                " contributor_name, contributor_email, created_by_user_id, label,"
                " host, port, encryption, username, encrypted_password, from_email,"
                " from_name) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (contributor, name, email, user["id"], data["label"],
                 data["host"], int(data["port"]), data["encryption"],
                 data["username"], encrypt_secret(data["password"]),
                 data["from_email"], data["from_name"] or None))
            added += 1
    conn.commit()
    return True, f"{added} backup server(s) imported.", added


# ---------------------------------------------------------------- settings
def get_setting(conn, key, default=None):
    row = _row(conn, "SELECT value FROM app_settings WHERE key=?", (key,))
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES (?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)))
    conn.commit()
