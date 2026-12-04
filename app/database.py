"""SQLite schema mirroring database/mailerpro.sql (MySQL) from the web app.

Same table and column names wherever SQLite allows it. MySQL-only
constructs are adapted: ENUM -> TEXT + CHECK, JSON -> TEXT (valid JSON
stored as text), bigint UNSIGNED -> INTEGER, timestamp defaults ->
TEXT with CURRENT_TIMESTAMP. The web dump contains 15 tables
(README says 13 — the dump is authoritative); all 15 are recreated
here, plus a small ``app_settings`` table for the desktop Settings page
(web settings live in .env / provider_settings).
"""
from __future__ import annotations

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin','user')),
  can_manage_own_smtp INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','inactive','suspended','pending')),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS user_sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS license_key (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  action TEXT NOT NULL,
  entity_type TEXT,
  entity_id INTEGER,
  ip_address TEXT,
  metadata TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS campaigns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  contact_list_id INTEGER,
  smtp_server_id INTEGER,
  send_interval_seconds INTEGER NOT NULL DEFAULT 30,
  batch_size INTEGER NOT NULL DEFAULT 1,
  name TEXT NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
  sender_name TEXT NOT NULL DEFAULT '',
  sender_email TEXT NOT NULL DEFAULT '',
  html_body TEXT,
  plain_text_body TEXT,
  status TEXT NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','scheduled','queued','running','paused','completed','cancelled','failed')),
  total_recipients INTEGER NOT NULL DEFAULT 0,
  submitted_count INTEGER NOT NULL DEFAULT 0,
  sent_count INTEGER NOT NULL DEFAULT 0,
  failed_count INTEGER NOT NULL DEFAULT 0,
  delivered_count INTEGER NOT NULL DEFAULT 0,
  bounced_count INTEGER NOT NULL DEFAULT 0,
  scheduled_at TEXT,
  started_at TEXT,
  completed_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS campaign_recipients (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  campaign_id INTEGER NOT NULL,
  contact_id INTEGER,
  email_snapshot TEXT NOT NULL,
  name_snapshot TEXT,
  custom_data_snapshot TEXT,
  subject_override TEXT,
  html_body_override TEXT,
  plain_text_body_override TEXT,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','submitted','sent','delivered','deferred','bounced','blocked','unsubscribed','failed')),
  provider_message_id TEXT,
  smtp_server_id INTEGER,
  error_message TEXT,
  sent_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS campaign_smtp_pacing (
  campaign_id INTEGER NOT NULL,
  smtp_server_id INTEGER NOT NULL,
  slot_at TEXT NOT NULL,
  reserved_count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (campaign_id, smtp_server_id, slot_at)
);
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  email TEXT NOT NULL,
  first_name TEXT,
  last_name TEXT,
  custom_data TEXT,
  status TEXT NOT NULL DEFAULT 'subscribed'
    CHECK (status IN ('subscribed','unsubscribed','bounced','blocked')),
  consent_source TEXT,
  consent_timestamp TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (user_id, email)
);
CREATE TABLE IF NOT EXISTS contact_lists (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  description TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS contact_list_members (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  list_id INTEGER NOT NULL,
  contact_id INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (list_id, contact_id)
);
CREATE TABLE IF NOT EXISTS email_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  campaign_id INTEGER,
  campaign_recipient_id INTEGER,
  provider_event_id TEXT,
  event_type TEXT NOT NULL,
  event_timestamp TEXT,
  event_payload TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS email_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  campaign_id INTEGER NOT NULL,
  campaign_recipient_id INTEGER NOT NULL,
  smtp_server_id INTEGER,
  pacing_reserved INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','processing','submitted','failed','cancelled')),
  attempts INTEGER NOT NULL DEFAULT 0,
  available_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  locked_at TEXT,
  locked_by TEXT,
  completed_at TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS email_templates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  subject TEXT,
  html_body TEXT,
  plain_text_body TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS campaign_templates (
  campaign_id INTEGER NOT NULL,
  template_id INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (campaign_id, template_id)
);
CREATE TABLE IF NOT EXISTS smtp_servers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id INTEGER,
  label TEXT NOT NULL,
  host TEXT NOT NULL,
  port INTEGER NOT NULL DEFAULT 587,
  encryption TEXT NOT NULL DEFAULT 'tls' CHECK (encryption IN ('none','ssl','tls')),
  username TEXT NOT NULL,
  encrypted_password TEXT NOT NULL,
  bounce_imap_host TEXT,
  bounce_imap_port INTEGER NOT NULL DEFAULT 993,
  bounce_imap_encryption TEXT NOT NULL DEFAULT 'ssl' CHECK (bounce_imap_encryption IN ('none','ssl','tls')),
  bounce_imap_username TEXT,
  encrypted_bounce_password TEXT,
  bounce_last_uid INTEGER NOT NULL DEFAULT 0,
  from_email TEXT NOT NULL,
  from_name TEXT,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled','quarantined')),
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  delivery_failures INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  last_used_at TEXT,
  total_sent INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS smtp_server_backups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  contributor_user_id INTEGER,
  contributor_name TEXT NOT NULL,
  contributor_email TEXT,
  created_by_user_id INTEGER,
  label TEXT NOT NULL,
  host TEXT NOT NULL,
  port INTEGER NOT NULL DEFAULT 587,
  encryption TEXT NOT NULL DEFAULT 'tls' CHECK (encryption IN ('none','ssl','tls')),
  username TEXT NOT NULL,
  encrypted_password TEXT NOT NULL,
  from_email TEXT NOT NULL,
  from_name TEXT,
  status TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available','added')),
  added_smtp_server_id INTEGER,
  added_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS unsubscribe_list (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  email TEXT NOT NULL,
  reason TEXT,
  source TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (user_id, email)
);
CREATE TABLE IF NOT EXISTS attachments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  campaign_id INTEGER,
  uploaded_by INTEGER NOT NULL,
  original_filename TEXT NOT NULL,
  stored_filename TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  storage_path TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS app_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

TABLES = [
    "users", "user_sessions", "license_key", "audit_logs", "campaigns", "campaign_recipients",
    "campaign_templates", "campaign_smtp_pacing", "contacts", "contact_lists",
    "contact_list_members", "email_events", "email_jobs",
    "email_templates", "smtp_servers", "smtp_server_backups",
    "unsubscribe_list", "attachments", "app_settings",
]


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # Admin approval (2026-12-02): users.status gained 'pending'. A DB
    # created before that has the old CHECK, which would reject a
    # pending insert — rebuild the table once, keeping every row.
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if row and "'pending'" not in (row[0] or ""):
        start = SCHEMA.index("CREATE TABLE IF NOT EXISTS users (")
        end = SCHEMA.index(");", start) + 2
        conn.execute("ALTER TABLE users RENAME TO users_old")
        conn.execute(SCHEMA[start:end])
        conn.execute("INSERT INTO users SELECT * FROM users_old")
        conn.execute("DROP TABLE users_old")
    # Web mailerpro.sql UNIQUEs that CREATE TABLE IF NOT EXISTS cannot
    # add to an existing database: one list/template name per user.
    # (CREATE UNIQUE INDEX fails on a DB that already has duplicates —
    # the service layer rejects duplicates first, so this is defence
    # in depth; ignore the error rather than breaking first launch.)
    for sql in (
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_lists_user_name"
            " ON contact_lists(user_id, name)",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_templates_user_name"
            " ON email_templates(user_id, name)",
            # Web uq_campaign_contact — one snapshot row per contact per
            # campaign (start is draft-only, so this is defence in depth).
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_campaign_recipient_unique"
            " ON campaign_recipients(campaign_id, contact_id)"):
        try:
            conn.execute(sql)
        except Exception:
            pass
    conn.commit()


def table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]
