"""License check for the paid desktop app (stdlib only).

The license server (backend/) is the source of truth: it issues keys,
binds them to machines and reports the expiry date. This module asks
the server on launch, stores the answer in .license.json next to the
DB, and lets the app keep working offline for LICENSE_OFFLINE_GRACE_DAYS
after the last successful check. The PC clock is never trusted alone:
a clock rolled back before the last check forces an online check.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import sys
import uuid
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import LICENSE_OFFLINE_GRACE_DAYS, LICENSE_PATH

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


def load_license(path: str = LICENSE_PATH) -> dict | None:
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("key"):
                return data
    except Exception:
        pass
    return None


def save_license(data: dict, path: str = LICENSE_PATH) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def clear_license(path: str = LICENSE_PATH) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc)
    except Exception:
        return None


def _fmt_dt(value) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value or "")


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


def activate_key(server_url: str, key: str,
                 path: str = LICENSE_PATH) -> tuple[bool, str]:
    """Activate a key on this machine. Saves the license on success."""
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
    now = datetime.now(timezone.utc)
    save_license({
        "key": key,
        "plan": data.get("plan"),
        "expires_at": data.get("expires_at"),
        "max_machines": data.get("max_machines"),
        "machines_used": data.get("machines_used"),
        "last_check": _fmt_dt(now),
    }, path)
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


def deactivate_key(server_url: str, path: str = LICENSE_PATH) -> tuple[bool, str]:
    """Free this machine's slot on the server and forget the key."""
    stored = load_license(path)
    if not stored:
        return False, "No license is active on this machine."
    try:
        _api_call(server_url, "deactivate.php",
                  {"key": stored["key"], "hwid": machine_id()})
    except LicenseNetworkError as e:
        return False, str(e)
    clear_license(path)
    return True, "License deactivated on this machine."


def evaluate_offline(stored: dict | None, now: datetime) -> tuple[str, str]:
    """Decide from the stored license alone (no internet). Pure
    function, so the rules are unit tested without a server."""
    if not stored:
        return NEED_ACTIVATION, "Enter a license key to use this app."
    expires = _parse_dt(stored.get("expires_at"))
    if expires is not None and now > expires:
        return NEED_ACTIVATION, (
            f"Your license expired on {str(stored.get('expires_at'))[:10]}. "
            "Enter a new key to continue.")
    last = _parse_dt(stored.get("last_check"))
    if last is not None and now < last:
        return NEED_ACTIVATION, (
            "Your computer clock was moved backwards. Connect to the "
            "internet so the license can be checked again.")
    if last is None:
        return NEED_ACTIVATION, (
            "Your license has never been checked online. Connect to the "
            "internet so the license can be checked.")
    if now - last > timedelta(days=LICENSE_OFFLINE_GRACE_DAYS):
        return NEED_ACTIVATION, (
            f"No internet for over {LICENSE_OFFLINE_GRACE_DAYS} days. "
            "Connect to the internet so the license can be checked again.")
    left = LICENSE_OFFLINE_GRACE_DAYS - (now - last).days
    return OK, f"Offline mode: license last checked {left} day(s) ago."


def gate_status(server_url: str, now: datetime | None = None,
                path: str = LICENSE_PATH) -> tuple[str, str]:
    """Run on launch. Returns (OK, message) when the app may start,
    (DISABLED, message) when no server URL is configured, and
    (NEED_ACTIVATION, message) when the license window must open."""
    if not (server_url or "").strip():
        return DISABLED, "No license server is configured."
    now = now or datetime.now(timezone.utc)
    stored = load_license(path)
    if not stored:
        return NEED_ACTIVATION, "Enter a license key to use this app."
    try:
        data = _api_call(server_url, "check.php",
                         {"key": stored["key"], "hwid": machine_id()})
    except LicenseNetworkError:
        return evaluate_offline(stored, now)
    if not data.get("valid"):
        return NEED_ACTIVATION, data.get("error") or "License is not valid."
    stored.update({
        "plan": data.get("plan"),
        "expires_at": data.get("expires_at"),
        "max_machines": data.get("max_machines"),
        "machines_used": data.get("machines_used"),
        "last_check": _fmt_dt(now),
    })
    try:
        save_license(stored, path)
    except Exception:
        pass
    return OK, _valid_message(data)


def license_summary(path: str = LICENSE_PATH) -> str:
    """One line for the Settings page, or empty when unlicensed."""
    stored = load_license(path)
    if not stored:
        return "No license key is active on this machine."
    expires = stored.get("expires_at")
    plan = stored.get("plan") or "unknown plan"
    if expires:
        return f"License: {plan}, expires {str(expires)[:10]}."
    return f"License: {plan}, no expiry date."
