"""Contact import — preview -> commit. CSV and Excel (.xlsx) files.

Rules carried over from the web import:
- file must be .csv or .xlsx, <= 5 MB, <= 20,000 data rows (config)
- header row must contain an ``email`` column (case-insensitive);
  optional ``first_name``, ``last_name`` and ``var1``..``var10`` /
  ``variable1``..``variable10`` columns become custom data
- email lower-cased; blank / >190 chars / invalid -> invalid row
- duplicate inside the file -> duplicate_in_file (first wins)
- duplicate of an existing contact (same user) -> duplicate_in_db
- email present in unsubscribe_list -> imported as ``unsubscribed``,
  never silently dropped (web behaviour)
- export neutralises formula injection: cells starting with = + - @
  are prefixed with a leading apostrophe
"""
from __future__ import annotations

import csv
import json
import os
import re

from .config import load_settings
from .spreadsheet import read_rows

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_VAR_RE = re.compile(r"^(?:var|variable)_?(10|[1-9])$")
DETAIL_CAP = 200


def is_valid_email(email: str) -> bool:
    return bool(email) and len(email) <= 190 and EMAIL_RE.match(email) is not None


def sanitize_export_cell(value) -> str:
    s = "" if value is None else str(value)
    if s[:1] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def _analyze_grid(header: list, rows: list, user_id: int, conn,
                  label: str, max_rows: int) -> dict:
    """Validate one header plus data rows. Shared by CSV and Excel."""
    header_map = {}
    for i, col in enumerate(header):
        header_map[str(col).strip().lower()] = i
    if "email" not in header_map:
        return {"ok": False,
                "error": f'The {label} is missing a required "email" column. '
                         'Expected format: email,first_name,last_name'}
    email_idx = header_map["email"]
    first_idx = header_map.get("first_name")
    last_idx = header_map.get("last_name")
    var_cols = {c: i for c, i in header_map.items() if _VAR_RE.match(c)}

    # Blank rows are skipped entirely, not counted as data rows,
    # not invalid, not part of the row cap.
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if len(rows) > max_rows:
        return {"ok": False,
                "error": f"This file has more than {max_rows} rows. "
                         "Please split it into smaller batches."}

    valid, invalid, dup_file, seen = {}, [], [], {}
    for n, row in enumerate(rows, start=2):
        raw = (row[email_idx] if email_idx < len(row) else "").strip()
        email = raw.lower()
        if not email or not is_valid_email(email):
            invalid.append({"row": n, "email": raw,
                            "reason": "Missing email" if not email
                            else "Invalid email format"})
            continue
        if email in seen:
            dup_file.append({"row": n, "email": email})
            continue
        seen[email] = True
        custom = {}
        for col, idx in var_cols.items():
            # Every var spelling is canonicalised to variableN
            # (var1 / var_1 / variable1 all become variable1), so
            # {{variable1}} tokens match imported contacts.
            key = "variable" + _VAR_RE.match(col).group(1)
            if idx < len(row) and row[idx].strip():
                custom[key] = row[idx].strip()[:1000]
        valid[email] = {
            "row": n, "email": email,
            "first_name": (row[first_idx].strip()[:100] if first_idx is not None
                           and first_idx < len(row) else "") or None,
            "last_name": (row[last_idx].strip()[:100] if last_idx is not None
                          and last_idx < len(row) else "") or None,
            "custom_data": json.dumps(custom) if custom else None,
        }

    existing = {r[0]: r[1] for r in conn.execute(
        "SELECT email, id FROM contacts WHERE user_id=?", (user_id,))}
    dup_db = []
    for email, data in list(valid.items()):
        if email in existing:
            dup_db.append({"row": data["row"], "email": email,
                           "contact_id": existing[email]})
            del valid[email]

    suppressed = {r[0] for r in conn.execute(
        "SELECT email FROM unsubscribe_list WHERE user_id IS NULL OR user_id=?",
        (user_id,))}
    for data in valid.values():
        data["suppressed"] = data["email"] in suppressed

    return {
        "ok": True,
        "total_rows": len(rows),
        "suppressed_count": sum(1 for d in valid.values() if d["suppressed"]),
        "valid_count": len(valid),
        "sample_valid": list(valid.values())[:10],
        "invalid": invalid[:DETAIL_CAP],
        "invalid_count": len(invalid),
        "duplicate_in_file": dup_file[:DETAIL_CAP],
        "duplicate_in_file_count": len(dup_file),
        "duplicate_in_db": dup_db[:DETAIL_CAP],
        "duplicate_in_db_count": len(dup_db),
        "valid_rows": list(valid.values()),
    }


def analyze_csv(path: str, user_id: int, conn) -> dict:
    """Preview pass for a .csv file. Returns counts + valid rows."""
    cfg = load_settings()
    max_size = int(cfg["csv_max_size_bytes"])
    max_rows = int(cfg["csv_max_rows"])
    if not path.lower().endswith(".csv"):
        return {"ok": False, "error": "Only .csv files are accepted."}
    if os.path.getsize(path) > max_size:
        return {"ok": False,
                "error": f"File is too large (max {max_size / 1024 / 1024:.1f} MB)."}
    try:
        handle = open(path, newline="", encoding="utf-8-sig")
    except Exception as exc:
        return {"ok": False, "error": f"Could not read file: {exc}"}
    with handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration:
            return {"ok": False, "error": "The CSV file is empty."}
        return _analyze_grid(header, list(reader), user_id, conn,
                             "CSV", max_rows)


def analyze_file(path: str, user_id: int, conn) -> dict:
    """Preview pass for a .csv or .xlsx file. Same counts as analyze_csv."""
    cfg = load_settings()
    max_size = int(cfg["csv_max_size_bytes"])
    max_rows = int(cfg["csv_max_rows"])
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext not in ("csv", "xlsx"):
        return {"ok": False, "error": "Only .csv and .xlsx files are accepted."}
    if os.path.getsize(path) > max_size:
        return {"ok": False,
                "error": f"File is too large (max {max_size / 1024 / 1024:.1f} MB)."}
    try:
        rows = read_rows(path)
    except Exception as exc:
        return {"ok": False, "error": f"Could not read file: {exc}"}
    if not rows:
        return {"ok": False, "error": "The file is empty."}
    return _analyze_grid(rows[0], rows[1:], user_id, conn, "file", max_rows)


def commit_rows(conn, user_id: int, valid_rows: list[dict],
                list_id: int | None = None, existing_ids: list[int] | None = None,
                ignore_existing: bool = False, new_list_name: str | None = None,
                source: str = "csv_import") -> dict:
    """Insert previewed valid rows; optionally add them to a list.
    Contacts that already existed are ALSO added to the chosen list
    unless ignore_existing is set; a new list can be created here
    (<=190, 409 if it exists); imported rows get consent_source set
    from ``source`` (csv_import or xlsx_import); the import is
    audit-logged (contacts_csv_imported with imported/added/skipped
    counts)."""
    if new_list_name:
        name = new_list_name.strip()
        if not name or len(name) > 190:
            return {"created": 0, "skipped": 0, "ids": [],
                    "added_existing_to_list": 0,
                    "error": "Enter a list name up to 190 characters."}
        clash = conn.execute(
            "SELECT 1 FROM contact_lists WHERE user_id=? AND name=?",
            (user_id, name)).fetchone()
        if clash:
            return {"created": 0, "skipped": 0, "ids": [],
                    "added_existing_to_list": 0,
                    "error": "A list with this name already exists."}
        list_id = conn.execute(
            "INSERT INTO contact_lists (user_id, name) VALUES (?,?)",
            (user_id, name)).lastrowid
    created, skipped = 0, 0
    ids = []
    for data in valid_rows:
        status = "unsubscribed" if data.get("suppressed") else "subscribed"
        try:
            cur = conn.execute(
                "INSERT INTO contacts (user_id, email, first_name, last_name,"
                " custom_data, status, consent_source, consent_timestamp)"
                " VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)",
                (user_id, data["email"],
                 (data.get("first_name") or "")[:100] or None,
                 (data.get("last_name") or "")[:100] or None,
                 data.get("custom_data"), status, source))
            ids.append(cur.lastrowid)
            created += 1
        except Exception:
            skipped += 1
    added_existing = 0
    if list_id:
        for cid in ids:
            conn.execute(
                "INSERT OR IGNORE INTO contact_list_members (list_id, contact_id)"
                " VALUES (?,?)", (list_id, cid))
        if existing_ids and not ignore_existing:
            for cid in existing_ids:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO contact_list_members"
                    " (list_id, contact_id) VALUES (?,?)", (list_id, cid))
                added_existing += cur.rowcount
    conn.execute(
        "INSERT INTO audit_logs (user_id, action, entity_type, metadata)"
        " VALUES (?,?,?,?)",
        (user_id, "contacts_csv_imported", "contact",
         json.dumps({"imported": created, "added_to_list": added_existing,
                     "skipped": skipped, "list_id": list_id})))
    conn.commit()
    return {"created": created, "skipped": skipped, "ids": ids,
            "added_existing_to_list": added_existing, "list_id": list_id}
