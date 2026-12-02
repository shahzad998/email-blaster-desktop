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
        # Buttons BEFORE the tree (side bottom): a tree packed with
        # expand=True collapses anything packed after it to 1 px.
        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", pady=6)
        for label, fn in [("Edit", self.edit_server), ("Test connection", self.test_server),
                          ("Reactivate", self.reactivate), ("Delete", self.delete_server)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)
        self.tree = make_tree(self, [("id", "ID"), ("label", "Label"), ("host", "Host"),
                                     ("port", "Port"), ("enc", "Encryption"),
                                     ("from", "From email"), ("status", "Status"),
                                     ("sent", "Sent"), ("fails", "Failures")],
                              {"label": 160, "host": 200, "from": 220})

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
            ok, msg = svc.delete_smtp_server(self.app.conn, self.app.user, s["id"])
            (info if ok else error)(self, msg)
            self.refresh()

    def test_server(self):
        s = self._selected()
        if not s:
            return
        full = svc.get_smtp_server(self.app.conn, self.app.user, s["id"])
        if not full:
            error(self, "Server not found.")
            return
        ok, msg = SmtpPool(self.app.conn).test_connection(full)
        (info if ok else error)(self, msg)
        self.refresh()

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
        if app.user["role"] == "admin":
            ttk.Button(top, text="Import CSV (as contributors)",
                       command=self.import_csv_as_contributors).pack(side="right", padx=2)
        ttk.Button(top, text="+ Submit Server", style="Accent.TButton", command=self.submit).pack(side="right", padx=2)
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=2)
        # Buttons BEFORE the tree (side bottom) — see SmtpServersPage.
        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", pady=6)
        for label, fn in [("Edit", self.edit_backup),
                          ("Reveal password (admin)", self.reveal),
                          ("Add to pool", self.add_to_pool),
                          ("Add selected to pool", self.bulk_add_to_pool),
                          ("Delete", self.delete)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)
        self.tree = make_tree(self, [("id", "ID"), ("label", "Label"), ("host", "Host"),
                                     ("user", "Username"), ("contributor", "Contributor"),
                                     ("status", "Status")],
                              {"label": 160, "host": 200, "contributor": 160})

    def refresh(self):
        self.count_label.config(
            text=f"My contributions: {svc.my_backup_count(self.app.conn, self.app.user['id'])}")
        clear_tree(self.tree)
        for b in svc.list_smtp_backups(self.app.conn, self.app.user):
            self.tree.insert("", "end", values=(b["id"], b["label"], b["host"], b["username"],
                                                b["contributor_name"], b["status"]))
        contributors = svc.backup_contributors(self.app.conn, self.app.user)
        if contributors:
            summary = "; ".join(
                f"{c['contributor_name']} ({c['server_count']})" for c in contributors[:6])
            self.count_label.config(
                text=f"My contributions: {svc.my_backup_count(self.app.conn, self.app.user['id'])}"
                     f"   ·   Contributors: {summary}")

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

    def edit_backup(self):
        """Desktop-only (the web app has no backup edit): admin edits
        any backup, a contributor edits only their own."""
        b = self._selected()
        if not b:
            return
        r = _smtp_fields(self, self.app, dict(b, password=""), require_password=False)
        if r:
            ok, msg = svc.update_smtp_backup(self.app.conn, self.app.user, b["id"], r)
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
        """Web: 'Add Selected to SMTP Pool (n)' bulk button — max 200,
        per-item failures reported."""
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select at least one backup server (Ctrl+click for several).")
            return
        added, skipped, failures = svc.bulk_add_backups_to_pool(self.app.conn, self.app.user, ids)
        msg = f"Added {added} server(s) to the pool; {skipped} skipped (already added or no permission)."
        if failures:
            msg += "\n" + "\n".join(f"#{f['id']}: {f['message']}" for f in failures[:5])
        info(self, msg)
        self.refresh()

    def delete(self):
        b = self._selected()
        if not b:
            return
        if confirm(self, f"Delete backup '{b['label']}'?"):
            if not svc.delete_smtp_backup(self.app.conn, self.app.user, b["id"]):
                error(self, "Only an admin can delete a backup.")
            else:
                info(self, f"Backup '{b['label']}' deleted.")
            self.refresh()

    def import_csv(self):
        """Web has two imports: import-mine (rows become MY
        contributions) for everyone, and the admin import (rows
        attributed to their giver_email) for admins."""
        path = filedialog.askopenfilename(filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        ok, msg, _ = svc.import_backup_csv(self.app.conn, self.app.user, path,
                                           as_contributor=True)
        (info if ok else error)(self, msg)
        self.refresh()

    def import_csv_as_contributors(self):
        path = filedialog.askopenfilename(filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        ok, msg, _ = svc.import_backup_csv(self.app.conn, self.app.user, path,
                                           as_contributor=False)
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
        # Buttons BEFORE the tree (side bottom) — see SmtpServersPage.
        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", pady=6)
        ttk.Button(btns, text="Edit", command=self.edit_user).pack(side="left", padx=2)
        ttk.Button(btns, text="Delete", command=self.delete_user).pack(side="left", padx=2)
        ttk.Button(btns, text="Toggle SMTP permission", command=self.toggle_smtp).pack(side="left", padx=2)
        ttk.Button(btns, text="Set status…", command=self.set_status).pack(side="left", padx=2)
        ttk.Button(btns, text="Approve", style="ActionGreen.TButton",
                   command=self.approve_user).pack(side="left", padx=2)
        self.tree = make_tree(self, [("id", "ID"), ("name", "Name"), ("email", "Email"),
                                     ("role", "Role"), ("smtp", "Can manage SMTP"),
                                     ("status", "Status"), ("joined", "Joined")], {"email": 260})

    def refresh(self):
        clear_tree(self.tree)
        for u in auth.list_users(self.app.conn):
            self.tree.insert("", "end", values=(u["id"], u["name"], u["email"], u["role"],
                                                "yes" if u["can_manage_own_smtp"] else "no",
                                                u["status"], (u.get("created_at") or "")[:10]))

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
        ok, msg, _ = auth.create_user_by_admin(self.app.conn, self.app.user["id"],
                                               dlg.result["name"],
                                               dlg.result["email"], dlg.result["password"],
                                               dlg.result["role"])
        (info if ok else error)(self, msg)
        self.refresh()

    def edit_user(self):
        """Desktop-only (the web app has no user edit): name, email, role.
        The password never changes here."""
        u = self._selected()
        if not u:
            return
        dlg = FormDialog(self, "Edit User", [
            ("name", "Name", "text", None), ("email", "Email", "text", None),
            ("role", "Role", "combo", ["user", "admin"])], u, self.app.pal)
        if not dlg.result:
            return
        ok, msg = auth.update_user_by_admin(self.app.conn, self.app.user["id"], u["id"],
                                            dlg.result["name"], dlg.result["email"],
                                            dlg.result["role"])
        (info if ok else error)(self, msg)
        self.refresh()

    def delete_user(self):
        """Desktop-only (the web app has no user delete): never yourself,
        never the last admin."""
        u = self._selected()
        if not u:
            return
        if confirm(self, f"Delete user '{u['name']}' ({u['email']})?\n"
                         "Their own SMTP servers are removed too and their login sessions revoked."):
            ok, msg = auth.delete_user_by_admin(self.app.conn, self.app.user["id"], u["id"])
            (info if ok else error)(self, msg)
            self.refresh()

    def toggle_smtp(self):
        u = self._selected()
        if not u:
            return
        ok, msg = auth.set_smtp_permission(self.app.conn, self.app.user["id"], u["id"],
                                            not bool(u["can_manage_own_smtp"]))
        (info if ok else error)(self, msg)
        self.refresh()

    def approve_user(self):
        """Admin approval for a self-registered account (pending ->
        active). The button is always clickable; the service refuses
        with the exact reason when the account is not pending."""
        u = self._selected()
        if not u:
            return
        ok, msg = auth.approve_user(self.app.conn, self.app.user["id"], u["id"])
        (info if ok else error)(self, msg)
        self.refresh()

    def set_status(self):
        u = self._selected()
        if not u:
            return
        dlg = FormDialog(self, "Set user status", [
            ("status", "Status", "combo", ["active", "inactive", "suspended"])],
            {"status": u["status"]}, self.app.pal)
        if dlg.result:
            if auth.set_user_status(self.app.conn, self.app.user["id"], u["id"], dlg.result["status"]):
                info(self, "User status updated.")
            else:
                error(self, "Could not update the user status.")
            self.refresh()


class SettingsPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        footer = ttk.Frame(self, padding=(24, 12))
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="Save Settings", style="Accent.TButton",
                   command=self.save).pack(side="right")
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=(24, 8), pady=(24, 0))
        canvas = tk.Canvas(body, bg=app.pal["panel"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        content = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda _event: canvas.configure(
            scrollregion=canvas.bbox("all")))
        ttk.Label(content, text="Settings", font=("Segoe UI", 20, "bold")).pack(
            anchor="w", pady=(0, 14))
        cfg = load_settings()
        self.vars = {}
        for key, label in [("app_name", "App name"),
                           ("queue_batch_size", "Queue batch size (web default 25)"),
                           ("queue_send_delay_ms", "Send delay between emails, ms (web default 250)"),
                           ("queue_max_attempts", "Max attempts per job (web default 5)"),
                           ("queue_lock_timeout_seconds", "Stale-job lock timeout, seconds (web default 300)"),
                           ("queue_max_backoff_minutes", "Max retry backoff, minutes (web default 30)"),
                           ("csv_max_size_bytes", "CSV import max size, bytes (web default 5242880)"),
                           ("csv_max_rows", "CSV import max rows (web default 20000)")]:
            ttk.Label(content, text=label, foreground=app.pal["text2"]).pack(
                anchor="w", pady=(8, 3))
            var = tk.StringVar(value=str(cfg.get(key, "")))
            self.vars[key] = var
            ttk.Entry(content, textvariable=var, width=48,
                      style="Settings.TEntry").pack(fill="x", pady=(0, 4))
        ttk.Label(content, text="Timezone (IANA name, e.g. Asia/Karachi — used for display only)",
                  foreground=app.pal["text2"]).pack(anchor="w", pady=(8, 3))
        self.tz_var = tk.StringVar(value=str(cfg.get("timezone", "UTC")))
        ttk.Entry(content, textvariable=self.tz_var, width=48,
                  style="Settings.TEntry").pack(fill="x", pady=(0, 4))
        self.reg_var = tk.BooleanVar(value=bool(cfg.get("allow_registration")))
        ttk.Checkbutton(content, text="Allow open self-registration (web default: closed after first admin)",
                        variable=self.reg_var).pack(anchor="w", pady=10)
        note = ttk.Label(content, text="Note: Brevo is not part of the desktop app — sending uses your SMTP pool only (see README). "
                                       "SMTP passwords are stored obfuscated in email_blaster.db; keep that file private.",
                         wraplength=700, justify="left")
        note.pack(anchor="w", pady=8)
        def resize(event):
            canvas.itemconfigure(window, width=event.width)
            note.configure(wraplength=max(240, event.width - 24))
        canvas.bind("<Configure>", resize)
        canvas.bind("<MouseWheel>", lambda event: self._scroll(canvas, event))
        self._bind_scroll(canvas, content)

    def _bind_scroll(self, canvas, widget):
        widget.bind("<MouseWheel>", lambda event: self._scroll(canvas, event))
        for child in widget.winfo_children():
            self._bind_scroll(canvas, child)

    def _scroll(self, canvas, event):
        canvas.yview_scroll(-int(event.delta / 120), "units")
        return "break"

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
        tz = self.tz_var.get().strip()
        if tz:
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(tz)
                cfg["timezone"] = tz
            except Exception:
                error(self, f"Unknown timezone: {tz}. Use an IANA name such as Asia/Karachi.")
                return
        save_settings(cfg)
        info(self, "Settings saved. They apply to the next worker batch.")


class StatusPage(ttk.Frame):
    """Web public/status.php — diagnostics: Python version, DB connectivity
    and table count, storage writability, settings/key files. Web shows it
    without login; here it lives in the sidebar for convenience."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        ttk.Label(self, text="Status", font=("Segoe UI", 16, "bold")).pack(anchor="w", pady=(4, 12))
        self.text = tk.Text(self, wrap="word", height=22, width=95)
        self.text.pack(fill="both", expand=True)
        ttk.Button(self, text="Refresh", command=self.refresh).pack(anchor="w", pady=6)

    def refresh(self):
        import os
        import platform
        import sqlite3
        import sys

        from ..config import ATTACHMENTS_DIR, BASE_DIR, DB_PATH, SETTINGS_PATH
        lines = []
        lines.append(f"Python {sys.version.split()[0]} (web status.php checks PHP version)")
        lines.append(f"Platform: {platform.system()} {platform.release()}")
        try:
            conn = sqlite3.connect(DB_PATH)
            count = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%'").fetchone()[0]
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            conn.close()
            lines.append(f"Database: OK — {DB_PATH} ({count} tables: {', '.join(tables)})")
        except Exception as exc:
            lines.append(f"Database: ERROR — {exc}")
        lines.append(f"Storage (attachments dir): "
                     f"{'writable' if os.access(ATTACHMENTS_DIR, os.W_OK) else 'NOT writable'} — {ATTACHMENTS_DIR}")
        lines.append(f"Settings file: {'present' if os.path.exists(SETTINGS_PATH) else 'missing (defaults in use)'} — {SETTINGS_PATH}")
        key_path = os.path.join(BASE_DIR, ".smtp_key")
        lines.append(f"SMTP key file: {'present' if os.path.exists(key_path) else 'not created yet (created when the first SMTP password is saved)'}")
        lines.append(f"Worker: {'running' if getattr(self.app, 'worker', None) and self.app.worker.is_alive() else 'stopped'}")
        lines.append(f"Signed in: {self.app.user['name']} ({self.app.user['email']}, {self.app.user['role']})")
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "\n".join(lines))
        self.text.config(state="disabled")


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
        # Refresh BEFORE the tree (side bottom) — see SmtpServersPage.
        ttk.Button(self, text="Refresh", command=self.refresh).pack(side="bottom", anchor="e", pady=6)
        self.tree = make_tree(self, [("id", "ID"), ("name", "Campaign"), ("status", "Status"),
                                     ("total", "Recipients"), ("sent", "Sent"),
                                     ("failed", "Failed"), ("bounced", "Bounced")],
                              {"name": 260})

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
