"""License check for the paid desktop app (stdlib only).

Simple by design: the app stores ONLY the license key, in its own
database, and fetches everything else (plan, expiry date, machine
limit) from the license server on every launch. No license file is
created anywhere, so there is nothing on the PC to edit: the server
is the source of truth, and without internet the app cannot check
the license and does not open.
"""
from __future__ import annotations

import hashlib
import json
import platform
import sys
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

# (status, message) states returned by gate_status.
OK = "ok"
DISABLED = "disabled"
NEED_ACTIVATION = "need_activation"


class LicenseNetworkError(Exception):
    """The license server could not be reached at all."""


def machine_id() -> str:
    """Stable fingerprint for this machine: hostname + MAC address +
    platform, hashed. No personal data leaves the machine except
    this hash, sent as the hwid when activating."""
    raw = "|".join([
        platform.node() or "",
        str(uuid.getnode()),
        sys.platform,
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_key(conn) -> str | None:
    """The stored license key, or None when the app was never
    activated on this machine."""
    try:
        row = conn.execute(
            "SELECT key FROM license_key WHERE id = 1").fetchone()
    except Exception:
        return None
    return row[0] if row else None


def save_key(conn, key: str) -> None:
    conn.execute("INSERT OR REPLACE INTO license_key (id, key) VALUES (1, ?)",
                 (key,))
    conn.commit()


def clear_key(conn) -> None:
    conn.execute("DELETE FROM license_key WHERE id = 1")
    conn.commit()


def _api_call(server_url: str, endpoint: str, payload: dict,
              timeout: float = 10.0) -> dict:
    url = server_url.rstrip("/") + "/" + endpoint
    req = Request(url, data=json.dumps(payload).encode("utf-8"),
                  headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as e:
        try:
            data = json.loads(e.read().decode("utf-8"))
        except Exception:
            data = {}
        raise LicenseNetworkError(
            data.get("error") or f"License server answered {e.code}.")
    except URLError:
        raise LicenseNetworkError(
            "Could not reach the license server. Check your internet connection.")
    except (TimeoutError, OSError):
        raise LicenseNetworkError(
            "Could not reach the license server. Check your internet connection.")


def activate_key(server_url: str, key: str, conn) -> tuple[bool, str]:
    """Activate a key on this machine. Only the key itself is stored,
    in the database; the plan and expiry always come from the server."""
    key = (key or "").strip().upper()
    if not key:
        return False, "Enter a license key."
    try:
        data = _api_call(server_url, "activate.php",
                         {"key": key, "hwid": machine_id(),
                          "machine_name": platform.node() or ""})
    except LicenseNetworkError as e:
        return False, str(e)
    if not data.get("valid"):
        return False, data.get("error") or "Activation failed."
    save_key(conn, key)
    return True, _activated_message(data)


def _activated_message(data: dict) -> str:
    expires = data.get("expires_at")
    if expires:
        days = data.get("days_left")
        return f"License activated ({data.get('plan')}). Expires {str(expires)[:10]}" + (
            f" ({days} days left)." if days is not None else ".")
    return f"License activated ({data.get('plan')}). No expiry date."


def _valid_message(data: dict) -> str:
    expires = data.get("expires_at")
    if expires:
        days = data.get("days_left")
        return f"License valid ({data.get('plan')}). Expires {str(expires)[:10]}" + (
            f" ({days} days left)." if days is not None else ".")
    return f"License valid ({data.get('plan')}). No expiry date."


def deactivate_key(server_url: str, conn) -> tuple[bool, str]:
    """Free this machine's slot on the server and forget the key."""
    key = load_key(conn)
    if not key:
        return False, "No license is active on this machine."
    try:
        _api_call(server_url, "deactivate.php",
                  {"key": key, "hwid": machine_id()})
    except LicenseNetworkError as e:
        return False, str(e)
    clear_key(conn)
    return True, "License deactivated on this machine."


def gate_status(server_url: str, conn) -> tuple[str, str]:
    """Run on launch. Returns (OK, message) when the app may start,
    (DISABLED, message) when no server URL is configured, and
    (NEED_ACTIVATION, message) when the license window must open.
    The plan and expiry are fetched from the server every time;
    nothing about them is stored on this machine."""
    if not (server_url or "").strip():
        return DISABLED, "No license server is configured."
    key = load_key(conn)
    if not key:
        return NEED_ACTIVATION, "Enter a license key to use this app."
    try:
        data = _api_call(server_url, "check.php",
                         {"key": key, "hwid": machine_id()})
    except LicenseNetworkError as e:
        return NEED_ACTIVATION, (
            str(e) + " The license is checked online on every launch, "
            "so the app needs internet to open.")
    if not data.get("valid"):
        return NEED_ACTIVATION, data.get("error") or "License is not valid."
    return OK, _valid_message(data)


def license_summary(conn) -> str:
    """One line for the Settings page, or empty when unlicensed.
    Only the key itself is shown, masked; the plan and expiry live
    on the server."""
    key = load_key(conn)
    if not key:
        return "No license key is active on this machine."
    return f"License key: {key[:4]}...{key[-4:]} (plan and expiry are checked online on every launch)."
