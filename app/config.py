"""MailerPro Desktop — configuration.

Mirrors config/app.php from the web app (MailerPro / MailX).
Defaults: queue batch 25, max attempts 5, lock timeout 300s,
send delay 250 ms, max backoff 30 min, CSV max 5 MB / 20,000 rows.
Settings are stored in settings.json next to main.py and edited
from the Settings page (no .env needed on desktop).
"""
from __future__ import annotations

import json
import os
import sys

APP_NAME = "MailerPro"
APP_VERSION = "1.0.0"

DEFAULTS = {
    "app_name": "MailerPro",
    "queue_batch_size": 25,
    "queue_max_attempts": 5,
    "queue_lock_timeout_seconds": 300,
    "queue_send_delay_ms": 250,
    "queue_max_backoff_minutes": 30,
    "csv_max_size_bytes": 5 * 1024 * 1024,
    "csv_max_rows": 20000,
    "allow_registration": False,  # web default: closed after first (admin) account
    "timezone": "UTC",
    "attachment_max_file_bytes": 4 * 1024 * 1024,
    "attachment_max_total_bytes": 7 * 1024 * 1024,
}

def _base_dir() -> str:
    """Where the DB, settings, session and license files live.

    PyInstaller onefile and Nuitka onefile both unpack to a temp dir
    that is deleted when the app exits, so the data must live next to
    the .exe instead, otherwise every launch would start with an empty
    DB. Nuitka does NOT set sys.frozen (its marker is the module
    attribute __compiled__), and in a Nuitka onefile build
    sys.executable points at the unpacked temp binary, so the exe
    folder comes from sys.argv[0], the path the user launched."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    if globals().get("__compiled__") is not None:
        launched = sys.argv[0] if sys.argv and sys.argv[0] else sys.executable
        return os.path.dirname(os.path.abspath(launched))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


BASE_DIR = _base_dir()
SETTINGS_PATH = os.path.join(BASE_DIR, "settings.json")
DB_PATH = os.path.join(BASE_DIR, "email_blaster.db")
# Login session (24 h): a random token whose hash lives in the DB
# (user_sessions) and whose value lives in this gitignored file next
# to the DB. The file alone is useless without the DB row, and the
# row alone is useless without the file.
SESSION_PATH = os.path.join(BASE_DIR, ".session.json")
SESSION_HOURS = 24
ATTACHMENTS_DIR = os.path.join(BASE_DIR, "storage", "attachments")
# License server (paid app): the base URL of the backend/api folder,
# e.g. "https://licenses.example.com/api" or, on XAMPP,
# "http://localhost/email-blaster-license/api". Set this before
# building the exe you sell. Empty means NO license check at all
# (development only): the app runs without a key.
LICENSE_SERVER_URL = "http://localhost/email-blaster-desktop/backend/api"

# License state (key, plan, expiry, last successful check) lives in
# this gitignored file next to the DB. The app checks online on
# launch; without internet it keeps working for this many days after
# the last successful check, then asks to go online again.
LICENSE_PATH = os.path.join(BASE_DIR, ".license.json")
LICENSE_OFFLINE_GRACE_DAYS = 7


def load_settings() -> dict:
    cfg = dict(DEFAULTS)
    try:
        if os.path.exists(SETTINGS_PATH):
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def save_settings(cfg: dict) -> None:
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
