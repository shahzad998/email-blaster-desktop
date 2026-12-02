"""CSV import — port of CsvImportService.php (preview -> commit).

Rules carried over exactly:
- file must be .csv, <= 5 MB, <= 20,000 data rows (config)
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


def analyze_csv(path: str, user_id: int, conn) -> dict:
    """Preview pass. Returns counts + the valid rows (for commit)."""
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
        header_map = {}
        for i, col in enumerate(header):
            header_map[str(col).strip().lower()] = i
        if "email" not in header_map:
            return {"ok": False,
                    "error": 'The CSV is missing a required "email" column. '
                             'Expected format: email,first_name,last_name'}
        email_idx = header_map["email"]
        first_idx = header_map.get("first_name")
        last_idx = header_map.get("last_name")
        var_cols = {c: i for c, i in header_map.items() if _VAR_RE.match(c)}

        rows = list(reader)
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
                if idx < len(row) and row[idx].strip():
                    custom[col] = row[idx].strip()
            valid[email] = {
                "row": n, "email": email,
                "first_name": (row[first_idx].strip() if first_idx is not None
                               and first_idx < len(row) else "") or None,
                "last_name": (row[last_idx].strip() if last_idx is not None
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
            "invalid": invalid[:DETAIL_CAP],
            "invalid_count": len(invalid),
            "duplicate_in_file": dup_file[:DETAIL_CAP],
            "duplicate_in_file_count": len(dup_file),
            "duplicate_in_db": dup_db[:DETAIL_CAP],
            "duplicate_in_db_count": len(dup_db),
            "valid_rows": list(valid.values()),
        }


def commit_rows(conn, user_id: int, valid_rows: list[dict],
                list_id: int | None = None, existing_ids: list[int] | None = None,
                ignore_existing: bool = False) -> dict:
    """Insert previewed valid rows; optionally add them to a list.
    Web (CsvImportService::commit): contacts that already existed are
    ALSO added to the chosen list unless ignore_existing is set."""
    created, skipped = 0, 0
    ids = []
    for data in valid_rows:
        status = "unsubscribed" if data.get("suppressed") else "subscribed"
        try:
            cur = conn.execute(
                "INSERT INTO contacts (user_id, email, first_name, last_name,"
                " custom_data, status) VALUES (?,?,?,?,?,?)",
                (user_id, data["email"], data.get("first_name"),
                 data.get("last_name"), data.get("custom_data"), status))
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
    conn.commit()
    return {"created": created, "skipped": skipped, "ids": ids,
            "added_existing_to_list": added_existing}
