"""SMTP sending — ports of SmtpProvider.php + SmtpServerPool.php.

- One server: smtplib SMTP / SMTP_SSL, STARTTLS for ``tls``,
  plain for ``none``; 15s timeout so the pool can fail over fast.
- Pool: rotates through the owner's active servers (global pool =
  owner_user_id IS NULL for admins, own pool otherwise — same scope
  rule as SmtpServerController::ownerScope). A server-level error
  (connection / auth / timeout / 4xx greeting) rotates to the next
  server inline; a message-level rejection (bad recipient, content)
  does NOT rotate and does NOT count toward quarantine.
- 3 consecutive server failures quarantines a server
  (status='quarantined'); Reactivate resets it to active.
- No Brevo: the web app's Brevo path is a hosted API integration;
  on desktop the SMTP pool is the only sender (see README gap table).
"""
from __future__ import annotations

import smtplib
import socket
from email.message import EmailMessage
from email.utils import formataddr

from .security import decrypt_secret, encrypt_secret

SERVER_LEVEL_MARKERS = (
    "connection", "timed out", "timeout", "refused", "unreachable",
    "authentication failed", "535", "530", "421", "451", "454",
    "temporary failure", "try again", "service not available",
    "ssl", "eof", "broken pipe", "reset by peer", "name or service",
)
QUARANTINE_AFTER = 3


def is_server_level_error(error: str) -> bool:
    text = (error or "").lower()
    if any(m in text for m in SERVER_LEVEL_MARKERS):
        return True
    # SMTP 4xx codes are transient/server-side; 5xx are message-level.
    import re
    m = re.search(r"\b(4\d\d)\b", text)
    return bool(m)


class SmtpPool:
    def __init__(self, conn, owner_user_id: int | None = None,
                 preferred_server_id: int | None = None,
                 smtp_class=None):
        self.conn = conn
        self.owner_user_id = owner_user_id
        self.preferred_server_id = preferred_server_id
        self.smtp_class = smtp_class  # injectable for tests (mock)
        self.last_used_server_id: int | None = None
        self._index = 0

    # -- pool membership (mirrors ProviderSettingsService::activeServerIds) --
    def active_servers(self) -> list[dict]:
        if self.owner_user_id is None:
            rows = self.conn.execute(
                "SELECT * FROM smtp_servers WHERE status='active'"
                " AND owner_user_id IS NULL ORDER BY id").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM smtp_servers WHERE status='active'"
                " AND (owner_user_id IS NULL OR owner_user_id=?) ORDER BY id",
                (self.owner_user_id,)).fetchall()
        servers = [dict(r) for r in rows]
        if self.preferred_server_id:
            servers.sort(key=lambda s: 0 if s["id"] == self.preferred_server_id else 1)
        return servers

    def active_server_count(self) -> int:
        return len(self.active_servers())

    # -- single-server send -------------------------------------------------
    def _send_via(self, server: dict, msg: EmailMessage) -> None:
        host, port, enc = server["host"], int(server["port"]), server["encryption"]
        if self.smtp_class is not None:
            smtp = self.smtp_class(host, port, timeout=15)
        elif enc == "ssl":
            smtp = smtplib.SMTP_SSL(host, port, timeout=15)
        else:
            smtp = smtplib.SMTP(host, port, timeout=15)
        try:
            smtp.ehlo()
            if enc == "tls":
                smtp.starttls()
                smtp.ehlo()
            password = decrypt_secret(server["encrypted_password"])
            if server.get("username"):
                smtp.login(server["username"], password)
            smtp.send_message(msg)
        finally:
            try:
                smtp.quit()
            except Exception:
                pass

    def send_email(self, from_name, from_email, to_email, subject,
                   html_body, plain_body, attachments=None):
        """Try each active server in turn. Returns (ok, server_id, error)."""
        servers = self.active_servers()
        if not servers:
            return False, None, "No active SMTP server is configured yet."
        msg = EmailMessage()
        msg["From"] = formataddr((from_name or "", from_email))
        msg["To"] = to_email
        msg["Subject"] = subject or ""
        if plain_body:
            msg.set_content(plain_body)
        if html_body:
            if plain_body:
                msg.add_alternative(html_body, subtype="html")
            else:
                msg.set_content(html_body, subtype="html")
        for path, filename, mime in (attachments or []):
            try:
                with open(path, "rb") as f:
                    data = f.read()
                maintype, _, subtype = (mime or "application/octet-stream").partition("/")
                msg.add_attachment(data, maintype=maintype or "application",
                                   subtype=subtype or "octet-stream",
                                   filename=filename)
            except Exception:
                continue
        last_error = ""
        for server in servers:
            try:
                self._send_via(server, msg)
            except Exception as exc:
                last_error = str(exc) or exc.__class__.__name__
                if is_server_level_error(last_error):
                    self._record_server_failure(server, last_error)
                    continue  # rotate to next server inline (web behaviour)
                self._record_delivery_failure(server, last_error)
                return False, server["id"], last_error
            self._record_success(server)
            self.last_used_server_id = server["id"]
            return True, server["id"], ""
        return False, None, last_error or "All SMTP servers failed."

    def test_connection(self, server: dict):
        """Validate one server (Settings -> Test Connection)."""
        try:
            host, port, enc = server["host"], int(server["port"]), server["encryption"]
            if self.smtp_class is not None:
                smtp = self.smtp_class(host, port, timeout=15)
            elif enc == "ssl":
                smtp = smtplib.SMTP_SSL(host, port, timeout=15)
            else:
                smtp = smtplib.SMTP(host, port, timeout=15)
            try:
                smtp.ehlo()
                if enc == "tls":
                    smtp.starttls()
                    smtp.ehlo()
                password = decrypt_secret(server["encrypted_password"])
                if server.get("username"):
                    smtp.login(server["username"], password)
            finally:
                try:
                    smtp.quit()
                except Exception:
                    pass
            return True, "Connection OK — server accepted the login."
        except Exception as exc:
            return False, str(exc) or exc.__class__.__name__

    # -- bookkeeping --------------------------------------------------------
    def _record_success(self, server):
        self.conn.execute(
            "UPDATE smtp_servers SET consecutive_failures=0, total_sent=total_sent+1,"
            " last_used_at=CURRENT_TIMESTAMP, last_error=NULL WHERE id=?",
            (server["id"],))
        self.conn.commit()

    def _record_server_failure(self, server, error):
        fails = int(server.get("consecutive_failures") or 0) + 1
        status = "quarantined" if fails >= QUARANTINE_AFTER else server["status"]
        self.conn.execute(
            "UPDATE smtp_servers SET consecutive_failures=?, delivery_failures="
            "delivery_failures+1, last_error=?, status=? WHERE id=?",
            (fails, error[:500], status, server["id"]))
        self.conn.commit()

    def _record_delivery_failure(self, server, error):
        self.conn.execute(
            "UPDATE smtp_servers SET delivery_failures=delivery_failures+1,"
            " last_error=? WHERE id=?", (error[:500], server["id"]))
        self.conn.commit()


def validate_server_input(data: dict) -> str | None:
    """Same validation as SmtpServerController::validate."""
    if not data.get("label", "").strip():
        return "Label is required."
    if not data.get("host", "").strip():
        return "Host is required."
    try:
        port = int(data.get("port") or 0)
    except (TypeError, ValueError):
        return "Port must be a number."
    if not (1 <= port <= 65535):
        return "Port must be between 1 and 65535."
    if data.get("encryption") not in ("none", "ssl", "tls"):
        return "Encryption must be none, ssl or tls."
    if not data.get("username", "").strip():
        return "Username is required."
    if not data.get("from_email", "").strip() or "@" not in data["from_email"]:
        return "A valid From email is required."
    return None


def server_to_dict(row: dict, reveal_password: bool = False) -> dict:
    d = dict(row)
    d["password"] = decrypt_secret(row["encrypted_password"]) if reveal_password else ""
    return d


def encrypt_password_field(password: str) -> str:
    return encrypt_secret(password)
