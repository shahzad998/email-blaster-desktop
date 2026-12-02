"""MailerPro Desktop — exact desktop port of the web Email Blaster (MailerPro).

Run:  python main.py        (Python 3.10+, no pip packages needed)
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
    run_login(root, conn)


if __name__ == "__main__":
    main()
