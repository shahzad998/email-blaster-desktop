"""Main window — sidebar navigation in the web sidebar's exact order.

Web sidebar groups: Overview > Dashboard; Campaigns > Campaign Workspace,
Campaign History; Audience > Contacts, Contact Lists; Content > Email
Templates; Administration > SMTP Backup / Contribute SMTP, SMTP Servers
(only if can_manage_smtp), Users (admin only). Analytics (web placeholder
page) is shown as its own group here since the desktop implements it
from local data. The worker thread starts on login and stops on exit.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .. import auth
from ..config import DB_PATH, load_settings
from ..database import connect, init_db
from ..queue_worker import QueueWorker
from .helpers import style_for
from .pages_admin import (AnalyticsPage, SettingsPage, SmtpBackupPage,
                          SmtpServersPage, UsersPage)
from .pages_audience import ContactListsPage, ContactsPage, TemplatesPage
from .pages_campaigns import CampaignsPage, DashboardPage
from .theme import palette


class App:
    def __init__(self, root, conn, user):
        self.root = root
        self.conn = conn
        self.user = user
        self.settings = load_settings()
        self.theme = "dark"
        self.pal = palette(self.theme)
        root.title(f"{self.settings.get('app_name', 'MailerPro')} — Desktop")
        root.geometry("1180x760")
        root.configure(bg=self.pal["bg"])
        style_for(root, self.pal)
        self.worker = QueueWorker(DB_PATH, on_event=self._on_worker_event)
        self.worker.start()

        shell = ttk.Frame(root)
        shell.pack(fill="both", expand=True)
        sidebar = ttk.Frame(shell, width=210)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        ttk.Label(sidebar, text=self.settings.get("app_name", "MailerPro"),
                  font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=12, pady=(12, 2))
        ttk.Label(sidebar, text=f"{user['name']}  ({user['role']})",
                  foreground=self.pal["text2"]).pack(anchor="w", padx=12, pady=(0, 10))
        ttk.Label(sidebar, text=f"Worker: running  •  DB: email_blaster.db",
                  foreground=self.pal["muted"], wraplength=190).pack(anchor="w", padx=12, pady=(0, 8))

        self.pages: dict[str, ttk.Frame] = {}
        self.buttons: dict[str, ttk.Button] = {}
        container = ttk.Frame(shell)
        container.pack(side="right", fill="both", expand=True)
        self.container = container

        groups = [
            ("Overview", [("dashboard", "Dashboard", DashboardPage)]),
            ("Campaigns", [("campaigns", "Campaign Workspace", CampaignsPage)]),
            ("Audience", [("contacts", "Contacts", ContactsPage),
                          ("lists", "Contact Lists", ContactListsPage)]),
            ("Content", [("templates", "Email Templates", TemplatesPage)]),
            ("Insights", [("analytics", "Analytics", AnalyticsPage)]),
            ("Administration", self._admin_items()),
        ]
        for group, items in groups:
            if not items:
                continue
            ttk.Label(sidebar, text=group.upper(), font=("Segoe UI", 9, "bold"),
                      foreground=self.pal["muted"]).pack(anchor="w", padx=12, pady=(10, 2))
            for key, label, cls in items:
                page = cls(container, self)
                page.pack(fill="both", expand=True)
                page.pack_forget()
                self.pages[key] = page
                btn = ttk.Button(sidebar, text=label,
                                 command=lambda k=key: self.show_page(k))
                btn.pack(fill="x", padx=8, pady=1)
                self.buttons[key] = btn
        ttk.Button(sidebar, text="Log out", command=self.logout).pack(
            side="bottom", fill="x", padx=8, pady=10)
        self.current = None
        self.show_page("dashboard")
        root.protocol("WM_DELETE_WINDOW", self.close)

    def _admin_items(self):
        items = [("smtp_backup",
                  "SMTP Backup" if auth.can_manage_smtp(self.user) else "Contribute SMTP",
                  SmtpBackupPage)]
        if auth.can_manage_smtp(self.user):
            items.append(("smtp", "SMTP Servers", SmtpServersPage))
        if self.user["role"] == "admin":
            items.append(("users", "Users", UsersPage))
            items.append(("settings", "Settings", SettingsPage))
        return items

    def show_page(self, key):
        if key not in self.pages:
            return
        if self.current:
            self.pages[self.current].pack_forget()
        self.current = key
        page = self.pages[key]
        page.pack(fill="both", expand=True)
        if hasattr(page, "refresh"):
            page.refresh()

    def _on_worker_event(self, _event):
        # Worker runs in a background thread: schedule UI refresh on main thread.
        try:
            self.root.after(0, lambda: self.pages[self.current].refresh()
                            if self.current and hasattr(self.pages[self.current], "refresh") else None)
        except Exception:
            pass

    def logout(self):
        # The Tk root cannot be reused after destroy, so logging out
        # closes the app; relaunch with `python main.py` to sign in again.
        self.close()

    def close(self):
        try:
            self.worker.stop()
        except Exception:
            pass
        self.root.destroy()
