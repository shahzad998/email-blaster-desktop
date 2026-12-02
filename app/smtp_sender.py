"""SMTP sending — ports of SmtpProvider.php + SmtpServerPool.php.

- One server: smtplib SMTP / SMTP_SSL, STARTTLS for ``tls``,
  plain for ``none``; 15s timeout so the pool can fail over fast.
- Pool: rotates through the owner's active servers (own-only when the
  user has any active own servers, otherwise the shared/global pool —
  ProviderSettingsService::makeActiveProvider). A server-level error
  (connection / auth / timeout / 4xx greeting) rotates to the next
  server inline; a message-level rejection (bad recipient, content)
  does NOT rotate and does NOT count toward quarantine.
- From is the sending server's own identity; the campaign sender is
  Reply-To when different (SmtpProvider::sendEmail).
- 3 consecutive server failures quarantines a server
  (status='quarantined'); Reactivate resets it to active.
- No Brevo: the web app's Brevo path is a hosted API integration;
  on desktop the SMTP pool is the only sender (see README gap table).
"""
from __future__ import annotations

import smtplib
import socket
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from .security import decrypt_secret, encrypt_secret

SERVER_LEVEL_MARKERS = (
    # Web SmtpServerPool::isServerLevelError needles (adapted: smtplib
    # raises plain text, PHPMailer surfaces an SMTP code — the code
    # regex below is the desktop equivalent of that code parameter).
    # NOTE: a bare "550" is NOT a recipient failure here — web treats it
    # as server-level (e.g. Gmail daily-limit 550 rotates + quarantines).
    "smtp connect() failed", "smtp -> error", "could not authenticate",
    "authentication failed", "535", "530", "421", "451", "454",
    "connection", "timed out", "timeout", "refused", "unreachable",
    "failed to connect", "could not instantiate mail function",
    "starttls", "certificate", "ssl", "ssl operation failed",
    "network is unreachable", "name or service not known",
    "eof", "broken pipe", "reset by peer",
    "data not accepted", "message blocked", "temporarily rejected",
    "rate limit", "quota exceeded", "too many messages", "sending limit",
    "relay access denied", "temporary failure", "try again",
    "service not available", "too many connections", "greylisted",
)
# Web recipient-failure needles — checked FIRST, they win over any
# 4xx/5xx code (SmtpServerPool::isServerLevelError).
RECIPIENT_FAILURE_MARKERS = (
    "invalid address", "address not found", "recipient address rejected",
    "unknown recipient", "recipient not found", "bad recipient",
    "user unknown", "no such user", "mailbox unavailable",
    "mailbox does not exist", "5.1.1",
)
QUARANTINE_AFTER = 3


def is_server_level_error(error: str) -> bool:
    """Web SmtpServerPool::isServerLevelError: recipient-failure needles
    win over any SMTP code; otherwise a 4xx/5xx code or a
    connection/auth/TLS/rate-limit marker means server-level."""
    text = (error or "").lower()
    if any(m in text for m in RECIPIENT_FAILURE_MARKERS):
        return False
    if any(m in text for m in SERVER_LEVEL_MARKERS):
        return True
    import re
    return re.search(r"\b([45]\d\d)\b", text) is not None


class SmtpPool:
    def __init__(self, conn, owner_user_id: int | None = None,
                 preferred_server_id: int | None = None,
                 smtp_class=None):
        self.conn = conn
        self.owner_user_id = owner_user_id
        self.preferred_server_id = preferred_server_id
        self.smtp_class = smtp_class  # injectable for tests (mock)
        self.last_used_server_id: int | None = None
        # Message-ID of the last successfully sent message (web:
        # PHPMailer getLastMessageID, stored as provider_message_id).
        self.last_message_id: str | None = None
        self._index = 0

    # == pool membership (mirrors ProviderSettingsService::activeServerIds) ==
    def active_servers(self) -> list[dict]:
        """Web pool resolution: if the user has ANY active own servers, the
        pool is own-only; otherwise the shared/global pool. Within the pool,
        preferred first, then least-recently-used (last_used_at NULL first,
        ASC) — SmtpServerRepository::activeIds / pickNextActive."""
        if self.owner_user_id is None:
            rows = self.conn.execute(
                "SELECT * FROM smtp_servers WHERE status='active'"
                " AND owner_user_id IS NULL ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END,"
                " last_used_at IS NOT NULL, last_used_at ASC, id ASC",
                (self.preferred_server_id or 0,)).fetchall()
            return [dict(r) for r in rows]
        own = self.conn.execute(
            "SELECT * FROM smtp_servers WHERE status='active'"
            " AND owner_user_id=? ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END,"
            " last_used_at IS NOT NULL, last_used_at ASC, id ASC",
            (self.owner_user_id, self.preferred_server_id or 0)).fetchall()
        if own:
            return [dict(r) for r in own]
        rows = self.conn.execute(
            "SELECT * FROM smtp_servers WHERE status='active'"
            " AND owner_user_id IS NULL ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END,"
            " last_used_at IS NOT NULL, last_used_at ASC, id ASC",
            (self.preferred_server_id or 0,)).fetchall()
        return [dict(r) for r in rows]

    def active_server_count(self) -> int:
        return len(self.active_servers())

    # == single-server send =================================================
    def _send_via(self, server: dict, msg: EmailMessage) -> None:
        host, port, enc = server["host"], int(server["port"]), server["encryption"]
        if self.smtp_class is not None:
            smtp = self.smtp_class(host, port, timeout=20)
        elif enc == "ssl":
            smtp = smtplib.SMTP_SSL(host, port, timeout=20)
        else:
            smtp = smtplib.SMTP(host, port, timeout=20)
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

    def _build_message(self, server, from_name, from_email, to_email,
                       subject, html_body, plain_body, attachments, reply_to=None):
        """Web SmtpProvider::sendEmail: From is the SENDING SERVER's own
        identity (SMTP accounts reject a mismatched From); the display
        name is the campaign's sender_name when set, else the server's
        from_name. The campaign sender becomes Reply-To when set and
        different. Built per server, since each server has its own From
        identity. A Message-ID is generated here (web: PHPMailer
        getLastMessageID) so it can be stored as provider_message_id."""
        msg = EmailMessage()
        msg["From"] = formataddr((from_name or server.get("from_name") or "",
                                  server["from_email"]))
        if not msg.get("Message-ID"):
            msg["Message-ID"] = make_msgid(domain=server.get("host") or None)
        self.last_message_id = msg["Message-ID"]
        reply_name, reply_email = reply_to or (from_name, from_email)
        if reply_email and reply_email.lower() != (server["from_email"] or "").lower():
            msg["Reply-To"] = formataddr((reply_name or "", reply_email))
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
        return msg

    def send_email(self, from_name, from_email, to_email, subject,
                   html_body, plain_body, attachments=None, reply_to=None):
        """Try each active server in turn. Returns (ok, server_id, error).
        On a message-level rejection the server id IS returned (the
        server accepted the connection, so the message/recipient is at
        fault — web QueueService's permanent-failure rule); on
        server-level failure of every server, server id is None."""
        servers = self.active_servers()
        if not servers:
            return False, None, "No active SMTP server is configured yet."
        last_error = ""
        for server in servers:
            msg = self._build_message(server, from_name, from_email, to_email,
                                      subject, html_body, plain_body,
                                      attachments, reply_to)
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
        """Validate one server (Settings -> Test Connection). Web
        testConnection records the outcome: on failure it counts toward
        quarantine (and quarantines at 3); on success it resets
        consecutive_failures / last_error (if active)."""
        try:
            host, port, enc = server["host"], int(server["port"]), server["encryption"]
            if self.smtp_class is not None:
                smtp = self.smtp_class(host, port, timeout=20)
            elif enc == "ssl":
                smtp = smtplib.SMTP_SSL(host, port, timeout=20)
            else:
                smtp = smtplib.SMTP(host, port, timeout=20)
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
            if server.get("status") == "active":
                self.conn.execute(
                    "UPDATE smtp_servers SET consecutive_failures=0,"
                    " last_error=NULL WHERE id=?", (server["id"],))
                self.conn.commit()
            return True, "Connection OK — server accepted the login."
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
            self._record_server_failure(server, error)
            return False, error

    # == bookkeeping ========================================================
    def _record_success(self, server):
        self.conn.execute(
            "UPDATE smtp_servers SET consecutive_failures=0, total_sent=total_sent+1,"
            " last_used_at=CURRENT_TIMESTAMP, last_error=NULL WHERE id=?",
            (server["id"],))
        self.conn.commit()

    def _record_server_failure(self, server, error):
        """Web SmtpServerRepository::recordFailure — consecutive_failures
        +1, last_error truncated to 2000 chars, last_used_at=NOW(),
        status -> quarantined at >= 3. (delivery_failures is NOT touched
        here; web does not increment it on a server failure.)"""
        fails = int(server.get("consecutive_failures") or 0) + 1
        status = "quarantined" if fails >= QUARANTINE_AFTER else server["status"]
        self.conn.execute(
            "UPDATE smtp_servers SET consecutive_failures=?,"
            " last_error=?, last_used_at=CURRENT_TIMESTAMP, status=?"
            " WHERE id=?",
            (fails, error[:2000], status, server["id"]))
        self.conn.commit()

    def _record_delivery_failure(self, server, error):
        """Web recordConnectionSuccess on a message-level failure: the
        server connected fine, so consecutive failures reset (no
        quarantine risk). Web never increments delivery_failures — no
        PHP code touches that column — so neither does this."""
        self.conn.execute(
            "UPDATE smtp_servers SET consecutive_failures=0,"
            " last_error=?, last_used_at=CURRENT_TIMESTAMP WHERE id=?",
            (error[:2000], server["id"]))
        self.conn.commit()


def validate_server_input(data: dict) -> str | None:
    """Same validation as SmtpServerController::validate — label ≤150,
    host ≤255 without whitespace, username ≤255, from_email a valid
    email ≤190, from_name ≤150, encryption in none/ssl/tls, port 1–65535."""
    label = (data.get("label") or "").strip()
    if not label:
        return "Label is required."
    if len(label) > 150:
        return "Label must be at most 150 characters."
    host = (data.get("host") or "").strip()
    if not host:
        return "Host is required."
    if len(host) > 255 or any(c.isspace() for c in host):
        return "Host must be at most 255 characters with no spaces."
    try:
        port = int(data.get("port") or 0)
    except (TypeError, ValueError):
        return "Port must be a number."
    if not (1 <= port <= 65535):
        return "Port must be between 1 and 65535."
    if data.get("encryption") not in ("none", "ssl", "tls"):
        return "Encryption must be none, ssl or tls."
    username = (data.get("username") or "").strip()
    if not username:
        return "Username is required."
    if len(username) > 255:
        return "Username must be at most 255 characters."
    from_email = (data.get("from_email") or "").strip()
    if not from_email or "@" not in from_email or len(from_email) > 190:
        return "A valid From email is required."
    if len((data.get("from_name") or "").strip()) > 150:
        return "From name must be at most 150 characters."
    return None


def server_to_dict(row: dict, reveal_password: bool = False) -> dict:
    d = dict(row)
    d["password"] = decrypt_secret(row["encrypted_password"]) if reveal_password else ""
    return d


def encrypt_password_field(password: str) -> str:
    return encrypt_secret(password)
