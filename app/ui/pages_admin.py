"""SMTP Servers, SMTP Backup, Users, Settings, Analytics pages
(sidebar: Administration + Analytics)."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk

from .. import auth, services as svc
from ..config import load_settings, save_settings
from ..smtp_sender import SmtpPool
from .helpers import (FormDialog, clear_tree, confirm, error, info, make_tree,
                      selected_ids, warn)


def _smtp_fields(parent, app, initial=None, require_password=True):
    """Web smtp-servers.js provider presets: Gmail / Brevo / SendGrid /
    Mailgun fill the Host when it is left blank; Other = free host."""
    providers = {"Gmail": "smtp.gmail.com", "Brevo": "smtp-relay.brevo.com",
                 "SendGrid": "smtp.sendgrid.net", "Mailgun": "smtp.mailgun.org"}
    initial = dict(initial or {})
    fields = [("provider", "Provider preset (fills Host if left blank)", "combo",
               ["(other / custom)"] + list(providers)),
              ("label", "Label", "text", None), ("host", "Host", "text", None),
              ("port", "Port", "text", None),
              ("encryption", "Encryption", "combo", ["tls", "ssl", "none"]),
              ("username", "Username", "text", None),
              ("password", "Password (leave blank on edit to keep current)" if not require_password else "Password", "password", None),
              ("from_email", "From email", "text", None),
              ("from_name", "From name", "text", None)]
    initial.setdefault("port", "587")
    initial.setdefault("encryption", "tls")
    host = (initial.get("host") or "").strip().lower()
    initial["provider"] = next((label for label, h in providers.items() if h == host),
                               "(other / custom)")
    dlg = FormDialog(parent, "SMTP Server", fields, initial, app.pal)
    result = dlg.result
    if result and result.get("provider") in providers and not (result.get("host") or "").strip():
        result["host"] = providers[result["provider"]]
    return result


class SmtpServersPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="SMTP Servers", font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Label(top, text="The pool rotates on server-level errors; 3 consecutive server failures quarantines a server.",
                  wraplength=420).pack(side="left", padx=10)
        ttk.Button(top, text="Import CSV", command=self.import_csv).pack(side="right", padx=2)
        ttk.Button(top, text="+ Add Server", style="Accent.TButton", command=self.add_server).pack(side="right", padx=2)
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=2)
        self.tree = make_tree(self, [("id", "ID"), ("label", "Label"), ("host", "Host"),
                                     ("port", "Port"), ("enc", "Encryption"),
                                     ("from", "From email"), ("status", "Status"),
                                     ("sent", "Sent"), ("fails", "Failures")],
                              {"label": 160, "host": 200, "from": 220})
        btns = ttk.Frame(self)
        btns.pack(fill="x", pady=6)
        for label, fn in [("Edit", self.edit_server), ("Test connection", self.test_server),
                          ("Reactivate", self.reactivate), ("Delete", self.delete_server)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)

    def refresh(self):
        clear_tree(self.tree)
        for s in svc.list_smtp_servers(self.app.conn, self.app.user):
            self.tree.insert("", "end", values=(s["id"], s["label"], s["host"], s["port"],
                                                s["encryption"], s["from_email"], s["status"],
                                                s["total_sent"], s["consecutive_failures"]))

    def _selected(self):
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select a server first.")
            return None
        return next((x for x in svc.list_smtp_servers(self.app.conn, self.app.user)
                     if x["id"] == ids[0]), None)

    def add_server(self):
        r = _smtp_fields(self, self.app)
        if r:
            ok, msg, _ = svc.create_smtp_server(self.app.conn, self.app.user, r)
            (info if ok else error)(self, msg)
            self.refresh()

    def edit_server(self):
        s = self._selected()
        if not s:
            return
        r = _smtp_fields(self, self.app, dict(s, password=""), require_password=False)
        if r:
            ok, msg = svc.update_smtp_server(self.app.conn, self.app.user, s["id"], r)
            (info if ok else error)(self, msg)
            self.refresh()

    def delete_server(self):
        s = self._selected()
        if not s:
            return
        if confirm(self, f"Delete SMTP server '{s['label']}'?"):
            svc.delete_smtp_server(self.app.conn, self.app.user, s["id"])
            self.refresh()

    def test_server(self):
        s = self._selected()
        if not s:
            return
        ok, msg = SmtpPool(self.app.conn).test_connection(s)
        (info if ok else error)(self, msg)

    def reactivate(self):
        s = self._selected()
        if not s:
            return
        ok, msg = svc.reactivate_smtp_server(self.app.conn, self.app.user, s["id"])
        (info if ok else error)(self, msg)
        self.refresh()

    def import_csv(self):
        path = filedialog.askopenfilename(filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        ok, msg, _ = svc.import_smtp_csv(self.app.conn, self.app.user, path)
        (info if ok else error)(self, msg)
        self.refresh()


class SmtpBackupPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        title = "SMTP Backup" if auth.can_manage_smtp(app.user) else "Contribute SMTP"
        ttk.Label(top, text=title, font=("Segoe UI", 16, "bold")).pack(side="left")
        self.count_label = ttk.Label(top, text="")
        self.count_label.pack(side="left", padx=10)
        ttk.Button(top, text="Import CSV", command=self.import_csv).pack(side="right", padx=2)
        ttk.Button(top, text="+ Submit Server", style="Accent.TButton", command=self.submit).pack(side="right", padx=2)
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=2)
        self.tree = make_tree(self, [("id", "ID"), ("label", "Label"), ("host", "Host"),
                                     ("user", "Username"), ("contributor", "Contributor"),
                                     ("status", "Status")],
                              {"label": 160, "host": 200, "contributor": 160})
        btns = ttk.Frame(self)
        btns.pack(fill="x", pady=6)
        for label, fn in [("Reveal password (admin)", self.reveal),
                          ("Add to pool", self.add_to_pool),
                          ("Add selected to pool", self.bulk_add_to_pool),
                          ("Delete", self.delete)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)

    def refresh(self):
        self.count_label.config(
            text=f"My contributions: {svc.my_backup_count(self.app.conn, self.app.user['id'])}")
        clear_tree(self.tree)
        for b in svc.list_smtp_backups(self.app.conn, self.app.user):
            self.tree.insert("", "end", values=(b["id"], b["label"], b["host"], b["username"],
                                                b["contributor_name"], b["status"]))

    def _selected(self):
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select a backup server first.")
            return None
        return next((x for x in svc.list_smtp_backups(self.app.conn, self.app.user)
                     if x["id"] == ids[0]), None)

    def submit(self):
        r = _smtp_fields(self, self.app)
        if r:
            ok, msg, _ = svc.submit_smtp_backup(self.app.conn, self.app.user, r)
            (info if ok else error)(self, msg)
            self.refresh()

    def reveal(self):
        b = self._selected()
        if not b:
            return
        ok, msg, pw = svc.reveal_backup_password(self.app.conn, self.app.user, b["id"])
        if ok:
            info(self, f"Password for '{b['label']}' (this reveal is audit-logged):\n{pw}")
        else:
            error(self, msg)

    def add_to_pool(self):
        b = self._selected()
        if not b:
            return
        ok, msg = svc.add_backup_to_pool(self.app.conn, self.app.user, b["id"])
        (info if ok else error)(self, msg)
        self.refresh()

    def bulk_add_to_pool(self):
        """Web: 'Add Selected to SMTP Pool (n)' bulk button."""
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select at least one backup server (Ctrl+click for several).")
            return
        added, skipped = svc.bulk_add_backups_to_pool(self.app.conn, self.app.user, ids)
        info(self, f"Added {added} server(s) to the pool; {skipped} skipped (already added or no permission).")
        self.refresh()

    def delete(self):
        b = self._selected()
        if not b:
            return
        if confirm(self, f"Delete backup '{b['label']}'?"):
            svc.delete_smtp_backup(self.app.conn, self.app.user, b["id"])
            self.refresh()

    def import_csv(self):
        path = filedialog.askopenfilename(filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        ok, msg, _ = svc.import_backup_csv(self.app.conn, self.app.user, path,
                                           as_contributor=True)
        (info if ok else error)(self, msg)
        self.refresh()


class UsersPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="Users (admin only)", font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Button(top, text="+ Create User", style="Accent.TButton", command=self.create_user).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=6)
        self.tree = make_tree(self, [("id", "ID"), ("name", "Name"), ("email", "Email"),
                                     ("role", "Role"), ("smtp", "Can manage SMTP"),
                                     ("status", "Status")], {"email": 260})
        btns = ttk.Frame(self)
        btns.pack(fill="x", pady=6)
        ttk.Button(btns, text="Toggle SMTP permission", command=self.toggle_smtp).pack(side="left", padx=2)
        ttk.Button(btns, text="Set status…", command=self.set_status).pack(side="left", padx=2)

    def refresh(self):
        clear_tree(self.tree)
        for u in auth.list_users(self.app.conn):
            self.tree.insert("", "end", values=(u["id"], u["name"], u["email"], u["role"],
                                                "yes" if u["can_manage_own_smtp"] else "no", u["status"]))

    def _selected(self):
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select a user first.")
            return None
        return next((x for x in auth.list_users(self.app.conn) if x["id"] == ids[0]), None)

    def create_user(self):
        dlg = FormDialog(self, "Create User", [
            ("name", "Name", "text", None), ("email", "Email", "text", None),
            ("password", "Password (min 8 characters)", "password", None),
            ("role", "Role", "combo", ["user", "admin"])], {"role": "user"}, self.app.pal)
        if not dlg.result:
            return
        ok, msg, _ = auth.create_user_by_admin(self.app.conn, dlg.result["name"],
                                               dlg.result["email"], dlg.result["password"],
                                               dlg.result["role"])
        (info if ok else error)(self, msg)
        self.refresh()

    def toggle_smtp(self):
        u = self._selected()
        if not u:
            return
        auth.set_smtp_permission(self.app.conn, self.app.user["id"], u["id"],
                                 not bool(u["can_manage_own_smtp"]))
        info(self, f"SMTP permission for {u['email']} is now "
                   f"{'granted' if not u['can_manage_own_smtp'] else 'revoked'}.")
        self.refresh()

    def set_status(self):
        u = self._selected()
        if not u:
            return
        dlg = FormDialog(self, "Set user status", [
            ("status", "Status", "combo", ["active", "inactive", "suspended"])],
            {"status": u["status"]}, self.app.pal)
        if dlg.result:
            auth.set_user_status(self.app.conn, self.app.user["id"], u["id"], dlg.result["status"])
            self.refresh()


class SettingsPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        ttk.Label(self, text="Settings", font=("Segoe UI", 16, "bold")).pack(anchor="w", pady=(4, 12))
        cfg = load_settings()
        self.vars = {}
        for key, label in [("app_name", "App name"),
                           ("queue_batch_size", "Queue batch size (web default 25)"),
                           ("queue_send_delay_ms", "Send delay between emails, ms (web default 250)"),
                           ("queue_max_attempts", "Max attempts per job (web default 5)"),
                           ("queue_lock_timeout_seconds", "Stale-job lock timeout, seconds (web default 300)"),
                           ("queue_max_backoff_minutes", "Max retry backoff, minutes (web default 30)"),
                           ("csv_max_rows", "CSV import max rows (web default 20000)")]:
            ttk.Label(self, text=label).pack(anchor="w", pady=(6, 2))
            var = tk.StringVar(value=str(cfg.get(key, "")))
            self.vars[key] = var
            ttk.Entry(self, textvariable=var, width=40).pack(anchor="w")
        self.reg_var = tk.BooleanVar(value=bool(cfg.get("allow_registration")))
        ttk.Checkbutton(self, text="Allow open self-registration (web default: closed after first admin)",
                        variable=self.reg_var).pack(anchor="w", pady=12)
        ttk.Button(self, text="Save Settings", style="Accent.TButton", command=self.save).pack(anchor="w", pady=6)
        ttk.Label(self, text="Note: Brevo is not part of the desktop app — sending uses your SMTP pool only (see README). "
                             "SMTP passwords are stored obfuscated in email_blaster.db; keep that file private.",
                  wraplength=700, justify="left").pack(anchor="w", pady=12)

    def refresh(self):
        pass

    def save(self):
        cfg = load_settings()
        for key, var in self.vars.items():
            val = var.get().strip()
            if key == "app_name":
                cfg[key] = val or "MailerPro"
            else:
                try:
                    cfg[key] = int(val)
                except ValueError:
                    error(self, f"{key} must be a number.")
                    return
        cfg["allow_registration"] = bool(self.reg_var.get())
        save_settings(cfg)
        info(self, "Settings saved. They apply to the next worker batch.")


class AnalyticsPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        ttk.Label(self, text="Analytics", font=("Segoe UI", 16, "bold")).pack(anchor="w", pady=(4, 6))
        ttk.Label(self, text="Counts come from local campaign_recipients / email_jobs data. "
                             "The web app's Phase 8 Brevo webhooks (opens/clicks) were never built, "
                             "so there are no open/click events to show — delivered counts reflect "
                             "messages accepted by the SMTP server.", wraplength=750, justify="left").pack(anchor="w", pady=(0, 12))
        self.summary = ttk.Label(self, text="", justify="left")
        self.summary.pack(anchor="w")
        self.tree = make_tree(self, [("id", "ID"), ("name", "Campaign"), ("status", "Status"),
                                     ("total", "Recipients"), ("sent", "Sent"),
                                     ("failed", "Failed"), ("bounced", "Bounced")],
                              {"name": 260})
        ttk.Button(self, text="Refresh", command=self.refresh).pack(anchor="e", pady=6)

    def refresh(self):
        s = svc.analytics_summary(self.app.conn, self.app.user["id"])
        total = max(s["total"], 1)
        self.summary.config(
            text=f"Total recipients tracked: {s['total']}    Sent/delivered: {s['sent']} ({100*s['sent']/total:.1f}%)    "
                 f"Failed: {s['failed']}    Bounced: {s['bounced']}    Pending: {s['pending']}")
        clear_tree(self.tree)
        for c in s["per_campaign"]:
            self.tree.insert("", "end", values=(c["id"], c["name"], c["status"], c["total_recipients"],
                                                c["sent_count"], c["failed_count"], c["bounced_count"]))
