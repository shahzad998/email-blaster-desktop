"""Auth — port of AuthController.php rules.

- First account on an empty install becomes admin; afterwards
  registration is closed unless ``allow_registration`` is on
  (admin creates further users from the Users page instead).
- A self-registered account is ``pending`` until an admin approves
  it (Users page → Approve); pending accounts cannot sign in.
  Admin-created accounts are active immediately. The first account
  is admin and active, so there is always someone who can approve.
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


def _public_user(row) -> dict | None:
    """User::toArray() — never hand a password_hash to the caller."""
    if row is None:
        return None
    user = dict(row)
    user.pop("password_hash", None)
    return user


def _require_admin(conn, admin_id):
    """AdminMiddleware::requireAdmin — the desktop functions take an
    admin_id but previously never verified it."""
    row = conn.execute("SELECT role FROM users WHERE id=?", (admin_id,)).fetchone()
    return bool(row and row["role"] == "admin")


def register(conn, name: str, email: str, password: str):
    # Web AuthController checks closed-registration BEFORE validation.
    if not registration_open(conn):
        return False, "Registration is currently disabled. Contact an administrator.", None
    name, email = name.strip(), email.strip().lower()
    if not name:
        return False, "Name is required.", None
    if len(name) > 150:
        return False, "Name must be at most 150 characters.", None
    if not EMAIL_RE.match(email) or len(email) > 190:
        return False, "Enter a valid email address.", None
    if len(password) < 8:
        return False, "Password must be at least 8 characters.", None
    if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        return False, "An account with that email already exists.", None
    is_first = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    role = "admin" if is_first else "user"
    # The first account is admin and active, so there is always someone
    # who can approve. Every later self-registration waits for an
    # admin to approve it (Users page -> Approve).
    status = "active" if is_first else "pending"
    cur = conn.execute(
        "INSERT INTO users (name, email, password_hash, role, can_manage_own_smtp, status)"
        " VALUES (?,?,?,?,?,?)",
        (name, email, hash_password(password), role, 1 if role == "admin" else 0, status))
    conn.commit()
    user = get_user(conn, cur.lastrowid)
    _audit(conn, user["id"], "user_registered", "user", user["id"])
    if is_first:
        return True, "Account created (admin).", user
    return True, "Account created. An admin must approve it before you can sign in.", user


def create_user_by_admin(conn, admin_id, name, email, password, role="user"):
    if not _require_admin(conn, admin_id):
        return False, "Only an admin can create users.", None
    name, email = name.strip(), email.strip().lower()
    if not name or len(name) > 150 or not EMAIL_RE.match(email) or len(email) > 190 or len(password) < 8:
        return False, "Name, a valid email and a password of at least 8 characters are required.", None
    if conn.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        return False, "An account with that email already exists.", None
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
    if row["status"] == "pending":
        _audit(conn, row["id"], "login_blocked", "user", row["id"],
               {"email": email, "status": "pending"})
        return False, "Your account is pending admin approval. Please wait for an admin to approve it.", None
    if row["status"] != "active":
        _audit(conn, row["id"], "login_blocked", "user", row["id"],
               {"email": email, "status": row["status"]})
        return False, "This account is not active. Contact an administrator.", None
    _audit(conn, row["id"], "login_success")
    return True, "Welcome back.", _public_user(row)


def logout(conn, user_id):
    """Web POST /api/auth/logout.php — audits the logout. Desktop has no
    session cookie to destroy; the app exits after this (see App.logout)."""
    _audit(conn, user_id, "logout", "user", user_id)


# ================================================================== sessions
# Desktop equivalent of the web PHP session cookie: after a successful
# login the app stays signed in for 24 hours, so the login form does
# not appear on every launch. A random token is created per login;
# only its SHA-256 hash is stored in the DB (user_sessions table) and
# the token value itself lives in the gitignored .session.json file
# next to the DB. No password is ever written to the session file.
def create_session(conn, user_id: int, session_path=None) -> str:
    import hashlib
    import json
    import os
    import secrets
    from .config import SESSION_HOURS, SESSION_PATH
    session_path = session_path or SESSION_PATH
    token = secrets.token_hex(32)
    expires = (datetime.now(timezone.utc)
               + timedelta(hours=SESSION_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("DELETE FROM user_sessions WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM user_sessions WHERE expires_at <= ?",
                 (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),))
    conn.execute("INSERT INTO user_sessions (token_hash, user_id, expires_at)"
                 " VALUES (?,?,?)",
                 (hashlib.sha256(token.encode()).hexdigest(), user_id, expires))
    conn.commit()
    try:
        with open(session_path, "w", encoding="utf-8") as f:
            json.dump({"user_id": user_id, "token": token}, f)
        os.chmod(session_path, 0o600)
    except OSError:
        pass
    return token


def load_session(conn, session_path=None):
    """Return the signed-in user if a valid, unexpired session exists,
    else None. A missing/corrupt/tampered/expired session, or a user
    who no longer exists or is no longer active, all mean None —
    the login form is shown instead."""
    import hashlib
    import json
    import os
    from .config import SESSION_PATH
    session_path = session_path or SESSION_PATH
    try:
        with open(session_path, encoding="utf-8") as f:
            saved = json.load(f)
        token, user_id = saved["token"], int(saved["user_id"])
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    row = conn.execute(
        "SELECT * FROM user_sessions WHERE token_hash=?",
        (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
    if not row or int(row["user_id"]) != user_id:
        return None
    if (row["expires_at"] or "") <= datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"):
        destroy_session(conn, session_path)
        return None
    user = get_user(conn, user_id)
    if not user or user.get("status") != "active":
        return None
    return user


def destroy_session(conn, session_path=None):
    """Remove the session row and the local session file (log out)."""
    import hashlib
    import json
    import os
    from .config import SESSION_PATH
    session_path = session_path or SESSION_PATH
    try:
        with open(session_path, encoding="utf-8") as f:
            token = json.load(f).get("token")
        if token:
            conn.execute("DELETE FROM user_sessions WHERE token_hash=?",
                         (hashlib.sha256(token.encode()).hexdigest(),))
            conn.commit()
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        pass
    try:
        os.remove(session_path)
    except OSError:
        pass


def get_user(conn, user_id: int):
    row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _public_user(row)


def list_users(conn):
    """Web UserController::list — newest first, password_hash excluded."""
    return [_public_user(r) for r in conn.execute(
        "SELECT * FROM users ORDER BY created_at DESC, id DESC")]


def set_smtp_permission(conn, admin_id, user_id, allowed: bool):
    """Web UserController::setSmtpPermission guards: target must exist
    (404), admins already have full access, and you cannot change your
    own permissions this way."""
    if not _require_admin(conn, admin_id):
        return False, "Only an admin can change SMTP permissions."
    target = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if target is None:
        return False, "User not found."
    if target["role"] == "admin":
        return False, "Admins already have full access to SMTP servers."
    if user_id == admin_id:
        return False, "You cannot change your own permissions this way."
    conn.execute("UPDATE users SET can_manage_own_smtp=? WHERE id=?",
                 (1 if allowed else 0, user_id))
    conn.commit()
    _audit(conn, admin_id, "smtp_permission_changed", "user", user_id,
           {"can_manage_own_smtp": allowed})
    return True, ("User can now add their own SMTP servers." if allowed
                  else "SMTP permission revoked for this user.")


def approve_user(conn, admin_id, user_id):
    """Admin approval for a self-registered account: pending -> active.
    Only pending accounts can be approved; anything else is refused
    with the reason (an admin-created account is already active)."""
    if not _require_admin(conn, admin_id):
        return False, "Only an admin can approve accounts."
    target = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if target is None:
        return False, "User not found."
    if target["status"] != "pending":
        return False, (f"Only pending accounts can be approved "
                       f"(this account is {target['status']}).")
    conn.execute("UPDATE users SET status='active' WHERE id=?", (user_id,))
    conn.commit()
    _audit(conn, admin_id, "user_approved", "user", user_id)
    return True, f"Account '{target['name']}' approved — they can now sign in."


def set_user_status(conn, admin_id, user_id, status: str):
    if not _require_admin(conn, admin_id):
        return False
    if status not in ("active", "inactive", "suspended"):
        return False
    conn.execute("UPDATE users SET status=? WHERE id=?", (status, user_id))
    conn.commit()
    _audit(conn, admin_id, "user_status_changed", "user", user_id, {"status": status})
    return True


def update_user_by_admin(conn, admin_id, user_id, name, email, role):
    """Desktop-only (the web app has no user edit): an admin edits
    another user's name, email and role. The password never changes
    here. Demoting the last admin is refused."""
    if not _require_admin(conn, admin_id):
        return False, "Only an admin can edit users."
    target = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if target is None:
        return False, "User not found."
    name, email = (name or "").strip(), (email or "").strip().lower()
    if not name or len(name) > 150 or not EMAIL_RE.match(email) or len(email) > 190:
        return False, "Name and a valid email are required."
    if role not in ("user", "admin"):
        return False, "Role must be user or admin."
    if conn.execute("SELECT 1 FROM users WHERE email=? AND id!=?",
                    (email, user_id)).fetchone():
        return False, "Another account already uses that email."
    if target["role"] == "admin" and role == "user":
        admins = conn.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]
        if admins <= 1:
            return False, "You cannot demote the last admin."
    conn.execute(
        "UPDATE users SET name=?, email=?, role=?,"
        " can_manage_own_smtp=CASE WHEN ?='admin' THEN 1 ELSE can_manage_own_smtp END"
        " WHERE id=?", (name, email, role, role, user_id))
    conn.commit()
    _audit(conn, admin_id, "user_updated", "user", user_id, {"role": role})
    return True, "User updated."


def delete_user_by_admin(conn, admin_id, user_id):
    """Desktop-only (the web app has no user delete): an admin deletes
    a user — never yourself, never the last admin. The user's own SMTP
    servers are removed first (with the same reference clearing as
    deleting a server directly) and their login sessions are revoked.
    Contributed backups keep their stored contributor name/email;
    the deleted user's campaigns, contacts and templates stay in the
    database but belong to no visible account."""
    if not _require_admin(conn, admin_id):
        return False, "Only an admin can delete users."
    if user_id == admin_id:
        return False, "You cannot delete your own account."
    target = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if target is None:
        return False, "User not found."
    if target["role"] == "admin":
        admins = conn.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]
        if admins <= 1:
            return False, "You cannot delete the last admin."
    for (sid,) in conn.execute(
            "SELECT id FROM smtp_servers WHERE owner_user_id=?", (user_id,)).fetchall():
        conn.execute("UPDATE campaigns SET smtp_server_id=NULL WHERE smtp_server_id=?", (sid,))
        conn.execute("UPDATE email_jobs SET smtp_server_id=NULL WHERE smtp_server_id=?", (sid,))
        conn.execute("UPDATE campaign_recipients SET smtp_server_id=NULL WHERE smtp_server_id=?", (sid,))
        conn.execute("DELETE FROM campaign_smtp_pacing WHERE smtp_server_id=?", (sid,))
        conn.execute("DELETE FROM smtp_servers WHERE id=?", (sid,))
    conn.execute("DELETE FROM user_sessions WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    _audit(conn, admin_id, "user_deleted", "user", user_id)
    conn.commit()
    return True, f"User '{target['name']}' deleted."


def can_manage_smtp(user: dict) -> bool:
    return user["role"] == "admin" or bool(user.get("can_manage_own_smtp"))
