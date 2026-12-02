"""Main window — sidebar navigation in the web sidebar's exact order.

The sidebar lists the pages in the web order (Dashboard, Campaign
Workspace, Contacts, Contact Lists, Email Templates, Analytics, SMTP
Backup / Contribute SMTP, SMTP Servers, Users, Settings, Status) with
no section headings and no focus border on the selected item. The
worker thread starts on login and stops on exit.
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
                          SmtpServersPage, StatusPage, UsersPage)
from .pages_audience import ContactListsPage, ContactsPage, TemplatesPage
from .pages_campaigns import CampaignsPage, DashboardPage
from .theme import palette


class App:
    def __init__(self, root, conn, user):
        self.root = root
        self.conn = conn
        self.user = user
        self.settings = load_settings()
        self.theme = "light"
        self.pal = palette(self.theme)
        root.title(f"{self.settings.get('app_name', 'MailerPro')} — Desktop")
        root.geometry("1240x800")
        root.minsize(1000, 680)
        root.configure(bg=self.pal["bg"])
        style_for(root, self.pal)
        self.worker = QueueWorker(DB_PATH, on_event=self._on_worker_event)
        self.worker.start()

        shell = ttk.Frame(root)
        shell.pack(fill="both", expand=True)
        sidebar = tk.Frame(shell, width=220, bg="#f8f8fb")
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text=self.settings.get("app_name", "MailerPro"),
                 bg="#f8f8fb", fg=self.pal["accent"], font=("Segoe UI", 16, "bold")).pack(
                     anchor="w", padx=18, pady=(24, 4))
        tk.Label(sidebar, text=f"{user['name']}  ·  {user['role']}",
                 bg="#f8f8fb", fg=self.pal["text2"], font=("Segoe UI", 9)).pack(
                     anchor="w", padx=18, pady=(0, 20))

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
            ("System", [("status", "Status", StatusPage)]),
        ]
        for group_index, (group, items) in enumerate(groups):
            if not items:
                continue
            if group_index:
                # No section headings in the sidebar — just a small gap
                # between the groups so the list still reads in groups.
                tk.Frame(sidebar, height=10, bg="#f8f8fb").pack(fill="x")
            for key, label, cls in items:
                page = cls(container, self)
                page.pack(fill="both", expand=True)
                page.pack_forget()
                self.pages[key] = page
                # takefocus=0: a clicked sidebar button must never take
                # keyboard focus, or the theme draws a dashed border
                # around the selected item.
                btn = ttk.Button(sidebar, text=label,
                                 style="Sidebar.TButton", takefocus=0,
                                 command=lambda k=key: self.show_page(k))
                btn.pack(fill="x", padx=10, pady=1)
                self.buttons[key] = btn
        tk.Label(sidebar, text="Worker running  ·  Local database",
                 bg="#f8f8fb", fg=self.pal["muted"], font=("Segoe UI", 8)).pack(
                     side="bottom", anchor="w", padx=18, pady=(0, 8))
        ttk.Button(sidebar, text="Log out", style="Sidebar.TButton", takefocus=0,
                   command=self.logout).pack(side="bottom", fill="x", padx=10, pady=10)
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

    def show_page(self, key, contact_list_id=None):
        if key not in self.pages:
            return
        # Web: every request revalidates the session against the user row
        # (getCurrentUser loads from DB each time). A suspended admin lock
        # also stops the desktop session here instead of letting it run on.
        fresh = auth.get_user(self.conn, self.user["id"])
        if fresh is None or fresh["status"] != "active":
            from tkinter import messagebox
            messagebox.showerror("Session ended",
                                 "Your account is no longer active. You will be signed out.")
            self.logout()
            return
        self.user = fresh
        if self.current:
            self.pages[self.current].pack_forget()
        self.current = key
        for button_key, button in self.buttons.items():
            button.configure(style="SidebarActive.TButton" if button_key == key
                             else "Sidebar.TButton")
        page = self.pages[key]
        page.pack(fill="both", expand=True)
        if contact_list_id is not None and hasattr(page, "set_list_filter"):
            page.set_list_filter(contact_list_id)
        elif hasattr(page, "refresh"):
            page.refresh()

    def _on_worker_event(self, _event):
        # Worker runs in a background thread: schedule UI refresh on main thread.
        try:
            self.root.after(0, lambda: self.pages[self.current].refresh()
                            if self.current and hasattr(self.pages[self.current], "refresh") else None)
        except Exception:
            pass

    def logout(self):
        # Web POST /api/auth/logout.php — audits "logout" before the
        # session ends. The 24-hour session is destroyed too, so the
        # next launch shows the login form again. The Tk root cannot
        # be reused after destroy, so logging out closes the app;
        # relaunch with `python main.py` to sign in again.
        try:
            auth.logout(self.conn, self.user["id"])
        except Exception:
            pass
        try:
            auth.destroy_session(self.conn)
        except Exception:
            pass
        self.close()

    def close(self):
        try:
            self.worker.stop()
        except Exception:
            pass
        self.root.destroy()
