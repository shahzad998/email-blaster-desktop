"""Passwords + reversible SMTP credential storage (stdlib only).

Web app: passwords via password_hash()/password_verify(); SMTP/Brevo
secrets AES-256-GCM keyed by APP_KEY. Desktop equivalent:
- Login passwords: PBKDF2-HMAC-SHA256, 200k iterations, per-user salt
  (``pbkdf2$iterations$salt_hex$hash_hex``) — one-way, never reversible.
- SMTP passwords: must be reversible to log in to the server, so they are
  obfuscated with a repeating-key XOR stream keyed by a local key file
  (``.smtp_key``, gitignored, generated on first use) and base64-encoded.
  This is NOT as strong as AES-GCM — it only keeps passwords out of plain
  sight in the SQLite file on a single-user local machine. Do not share
  email_blaster.db with anyone.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

from .config import BASE_DIR

_KEY_PATH = os.path.join(BASE_DIR, ".smtp_key")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return f"pbkdf2$200000${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt_hex, hash_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"),
            bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def _key() -> bytes:
    if os.path.exists(_KEY_PATH):
        with open(_KEY_PATH, "rb") as f:
            key = f.read().strip()
        if len(key) >= 16:
            return key
    key = secrets.token_bytes(32)
    with open(_KEY_PATH, "wb") as f:
        f.write(key)
    return key


def _xor(data: bytes) -> bytes:
    key = _key()
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def encrypt_secret(plain: str) -> str:
    return base64.b64encode(_xor(plain.encode("utf-8"))).decode("ascii")


def decrypt_secret(encoded: str) -> str:
    if not encoded:
        return ""
    try:
        return _xor(base64.b64decode(encoded.encode("ascii"))).decode("utf-8")
    except Exception:
        return ""  # value stored by an older/other key — treat as unreadable
