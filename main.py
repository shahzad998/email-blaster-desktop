"""MailerPro Desktop — exact desktop port of the web Email Blaster (MailerPro).

Run:  python main.py        (Python 3.10+, install requirements.txt first)
"""
import os
import sys
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.config import ATTACHMENTS_DIR, DB_PATH  # noqa: E402
from app.database import connect, init_db  # noqa: E402
from app.ui.auth_window import run_login  # noqa: E402


def main():
    os.makedirs(ATTACHMENTS_DIR, exist_ok=True)
    conn = connect(DB_PATH)
    init_db(conn)
    root = tk.Tk()
    # Paid app: the license gate runs before the login window. With no
    # server URL configured (development) it is skipped entirely.
    from app import licensing as lic_mod  # noqa: E402
    from app.config import LICENSE_SERVER_URL  # noqa: E402
    status, message = lic_mod.gate_status(LICENSE_SERVER_URL, conn)
    if status == lic_mod.NEED_ACTIVATION:
        from app.ui.license_window import show_license_window  # noqa: E402
        if not show_license_window(root, LICENSE_SERVER_URL, message, conn):
            root.destroy()
            return
    # 24-hour session: a valid saved login skips the login form
    # entirely (see auth.create_session); otherwise sign in as usual.
    from app import auth as auth_mod  # noqa: E402
    user = auth_mod.load_session(conn)
    if user:
        from app.ui.app import App  # noqa: E402
        App(root, conn, user)
        root.mainloop()
    else:
        run_login(root, conn)


if __name__ == "__main__":
    main()
