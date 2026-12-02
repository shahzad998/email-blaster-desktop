"""Auth — port of AuthController.php rules.

- First account on an empty install becomes admin; afterwards
  registration is closed unless ``allow_registration`` is on
  (admin creates further users from the Users page instead).
- Password minimum 8 characters; login errors are deliberately generic.
- Failed logins rate-limited: 5 failures / 15 minutes per email
  (backed by audit_logs, as in the web app).
- Inactive/suspended accounts cannot log in.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from .config import load_settings
from .security import hash_password, verify_password

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _audit(conn, user_id, action, entity_type=None, entity_id=None, meta=None):
    import json
    conn.execute(
        "INSERT INTO audit_logs (user_id, action, entity_type, entity_id, metadata)"
        " VALUES (?,?,?,?,?)",
        (user_id, action, entity_type, entity_id,
         json.dumps(meta) if meta else None))
    conn.commit()


def registration_open(conn) -> bool:
    if load_settings().get("allow_registration"):
        return True
    n = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    return n == 0


def register(conn, name: str, email: str, password: str):
    name, email = name.strip(), email.strip().lower()
    if not name:
        return False, "Name is required.", None
    if not EMAIL_RE.match(email):
        return False, "Enter a valid email address.", None
    if len(password) < 8:
        return False, "Password must be at least 8 characters.", None
    if not registration_open(conn):
        return False, "Registration is currently disabled. Contact an administrator.", None
    if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        return False, "An account with this email already exists.", None
    is_first = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    role = "admin" if is_first else "user"
    cur = conn.execute(
        "INSERT INTO users (name, email, password_hash, role, can_manage_own_smtp)"
        " VALUES (?,?,?,?,?)",
        (name, email, hash_password(password), role, 1 if role == "admin" else 0))
    conn.commit()
    user = get_user(conn, cur.lastrowid)
    _audit(conn, user["id"], "user_registered", "user", user["id"])
    return True, f"Account created ({role}).", user


def create_user_by_admin(conn, name, email, password, role="user"):
    name, email = name.strip(), email.strip().lower()
    if not name or not EMAIL_RE.match(email) or len(password) < 8:
        return False, "Name, a valid email and a password of at least 8 characters are required.", None
    if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        return False, "An account with this email already exists.", None
    cur = conn.execute(
        "INSERT INTO users (name, email, password_hash, role, can_manage_own_smtp)"
        " VALUES (?,?,?,?,?)",
        (name, email, hash_password(password), role, 1 if role == "admin" else 0))
    conn.commit()
    return True, "User created.", get_user(conn, cur.lastrowid)


def _failed_recent(conn, email: str) -> int:
    since = (datetime.now(timezone.utc) - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    return conn.execute(
        "SELECT COUNT(*) FROM audit_logs WHERE action='login_failed'"
        " AND created_at>=? AND metadata LIKE ?",
        (since, f'%"{email}"%')).fetchone()[0]


def authenticate(conn, email: str, password: str):
    email = email.strip().lower()
    if not email or not password:
        return False, "Email and password are required.", None
    if _failed_recent(conn, email) >= 5:
        return False, "Too many failed login attempts. Please try again in 15 minutes.", None
    row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if row is None or not verify_password(password, row["password_hash"]):
        _audit(conn, row["id"] if row else None, "login_failed", meta={"email": email})
        return False, "Invalid email or password.", None
    if row["status"] != "active":
        return False, "This account is not active. Contact an administrator.", None
    _audit(conn, row["id"], "login_success")
    return True, "Welcome back.", dict(row)


def get_user(conn, user_id: int):
    row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict(row) if row else None


def list_users(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM users ORDER BY created_at, id")]


def set_smtp_permission(conn, admin_id, user_id, allowed: bool):
    conn.execute("UPDATE users SET can_manage_own_smtp=? WHERE id=?",
                 (1 if allowed else 0, user_id))
    conn.commit()
    _audit(conn, admin_id, "smtp_permission_changed", "user", user_id,
           {"can_manage_own_smtp": allowed})


def set_user_status(conn, admin_id, user_id, status: str):
    if status not in ("active", "inactive", "suspended"):
        return False
    conn.execute("UPDATE users SET status=? WHERE id=?", (status, user_id))
    conn.commit()
    _audit(conn, admin_id, "user_status_changed", "user", user_id, {"status": status})
    return True


def can_manage_smtp(user: dict) -> bool:
    return user["role"] == "admin" or bool(user.get("can_manage_own_smtp"))
