"""Dashboard + Campaigns pages (sidebar order: Overview, Campaigns)."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .. import services as svc
from ..personalization import render
from .helpers import (FormDialog, clear_tree, confirm, error, info, make_tree,
                      selected_ids, warn)


class DashboardPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        ttk.Label(self, text="Dashboard", font=("Segoe UI", 16, "bold")).pack(anchor="w", pady=(4, 12))
        self.cards = ttk.Frame(self)
        self.cards.pack(fill="x")
        self.card_labels = {}
        for i, key in enumerate(["total", "running", "completed", "draft",
                                 "total_recipients", "submitted", "failed", "bounced"]):
            title = key.replace("_", " ").title()
            f = ttk.LabelFrame(self.cards, text=title, padding=10)
            f.grid(row=0, column=i, padx=4, sticky="ew")
            self.cards.columnconfigure(i, weight=1)
            lab = ttk.Label(f, text="0", font=("Segoe UI", 18, "bold"))
            lab.pack()
            self.card_labels[key] = lab
        ttk.Label(self, text="Recent Campaigns", font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(16, 6))
        self.tree = make_tree(self, [("id", "ID"), ("name", "Name"), ("status", "Status"),
                                     ("sent", "Sent"), ("failed", "Failed"),
                                     ("total", "Recipients"), ("updated", "Updated")],
                              {"id": 50, "name": 260, "status": 100})
        ttk.Button(self, text="New Campaign", style="Accent.TButton",
                   command=lambda: app.show_page("campaigns")).pack(anchor="e", pady=8)

    def refresh(self):
        s = svc.dashboard_summary(self.app.conn, self.app.user["id"])
        for k, lab in self.card_labels.items():
            lab.config(text=f"{s[k]:,}")
        clear_tree(self.tree)
        rows = svc.recent_campaigns(self.app.conn, self.app.user["id"])
        if not rows:
            self.tree.insert("", "end", values=("", "No campaigns yet — create your first campaign in the Campaign Workspace.", "", "", "", "", ""))
            return
        for c in rows:
            self.tree.insert("", "end", values=(c["id"], c["name"], c["status"],
                                                c["sent_count"], c["failed_count"],
                                                c["total_recipients"], c["updated_at"]))


class CampaignsPage(ttk.Frame):
    """Campaign Workspace + History in one page (web: campaigns.php)."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.selected_id = None
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="Campaigns", font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Button(top, text="+ New Campaign", style="Accent.TButton",
                   command=self.new_campaign).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=6)
        self.tree = make_tree(self, [("id", "ID"), ("name", "Name"), ("status", "Status"),
                                     ("subject", "Subject"), ("sent", "Sent"),
                                     ("failed", "Failed"), ("total", "Recipients")],
                              {"id": 50, "name": 220, "status": 100, "subject": 260})
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        # workspace / detail
        det = ttk.LabelFrame(self, text="Campaign workspace", padding=10)
        det.pack(fill="both", expand=True, pady=8)
        self.detail = ttk.Label(det, text="Select a campaign to see its workspace, recipients and lifecycle controls.",
                                wraplength=800, justify="left")
        self.detail.pack(anchor="w")
        btns = ttk.Frame(det)
        btns.pack(fill="x", pady=(10, 0))
        for label, fn in [("Edit", self.edit_campaign), ("Test Send", self.test_send),
                          ("Start", self.do_start), ("Pause", self.do_pause),
                          ("Resume", self.do_resume), ("Cancel", self.do_cancel),
                          ("Retry Failed", self.do_retry), ("Restart as Draft", self.do_restart),
                          ("Recipients", self.show_recipients), ("Attachments", self.manage_attachments),
                          ("Delete", self.delete_campaign)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)

    # -- helpers ------------------------------------------------------------
    def refresh(self):
        clear_tree(self.tree)
        for c in svc.list_campaigns(self.app.conn, self.app.user["id"]):
            self.tree.insert("", "end", values=(c["id"], c["name"], c["status"], c["subject"],
                                                c["sent_count"], c["failed_count"], c["total_recipients"]))
        if self.selected_id:
            self._show_detail()

    def _on_select(self, _event=None):
        ids = selected_ids(self.tree)
        self.selected_id = ids[0] if ids else None
        self._show_detail()

    def _campaign(self):
        if not self.selected_id:
            warn(self, "Select a campaign first.")
            return None
        return svc.get_campaign(self.app.conn, self.app.user["id"], self.selected_id)

    def _show_detail(self):
        c = self._campaign() if self.selected_id else None
        if not c:
            self.detail.config(text="Select a campaign to see its workspace, recipients and lifecycle controls.")
            return
        lists = {l["id"]: l["name"] for l in svc.list_contact_lists(self.app.conn, self.app.user["id"])}
        stats = svc.campaign_stats(self.app.conn, self.app.user["id"], c["id"])
        self.detail.config(
            text=f"#{c['id']}  {c['name']}  —  {c['status'].upper()}\n"
                 f"Subject: {c['subject']}\nFrom: {c['sender_name']} <{c['sender_email']}>\n"
                 f"List: {lists.get(c['contact_list_id'], '—')}   "
                 f"Interval: {c['send_interval_seconds']}s   Batch: {c['batch_size']}\n"
                 f"Recipients by status: {stats['recipients_by_status'] or 'none yet (created on Start)'}\n"
                 f"Sent {c['sent_count']}  Failed {c['failed_count']}  "
                 f"Delivered {c['delivered_count']}  Bounced {c['bounced_count']}  "
                 f"Total {c['total_recipients']}")

    def _campaign_fields(self, initial=None):
        lists = svc.list_contact_lists(self.app.conn, self.app.user["id"])
        list_names = ["(none)"] + [f"{l['id']}: {l['name']}" for l in lists]
        templates = svc.list_templates(self.app.conn, self.app.user["id"])
        tpl_names = ["(none)"] + [f"{t['id']}: {t['name']}" for t in templates]
        initial = dict(initial or {})
        if initial.get("contact_list_id"):
            initial["list"] = f"{initial['contact_list_id']}: " + next(
                (l["name"] for l in lists if l["id"] == initial["contact_list_id"]), "")
        else:
            initial["list"] = "(none)"
        initial["template"] = "(none)"
        dlg = FormDialog(self, "Campaign", [
            ("name", "Name", "text", None),
            ("subject", "Subject (supports {{first_name}} {{last_name}} {{email}})", "text", None),
            ("sender_name", "Sender name", "text", None),
            ("sender_email", "Sender email", "text", None),
            ("list", "Recipient list", "combo", list_names),
            ("template", "Load from template (optional)", "combo", tpl_names),
            ("send_interval_seconds", "Send interval (seconds, per-SMTP pacing)", "text", None),
            ("batch_size", "Batch size", "text", None),
            ("html_body", "HTML body", "multiline", None),
            ("plain_text_body", "Plain-text body", "multiline", None),
        ], initial, self.app.pal)
        if not dlg.result:
            return None
        r = dlg.result
        data = {"name": r["name"], "subject": r["subject"],
                "sender_name": r["sender_name"], "sender_email": r["sender_email"],
                "html_body": r["html_body"], "plain_text_body": r["plain_text_body"],
                "send_interval_seconds": r["send_interval_seconds"] or "30",
                "batch_size": r["batch_size"] or "25"}
        if r["list"] != "(none)":
            data["contact_list_id"] = int(r["list"].split(":", 1)[0])
        if r["template"] != "(none)":
            tid = int(r["template"].split(":", 1)[0])
            t = next((x for x in templates if x["id"] == tid), None)
            if t and not data["html_body"].strip():
                data["subject"] = data["subject"] or (t["subject"] or "")
                data["html_body"] = t["html_body"] or ""
                data["plain_text_body"] = t["plain_text_body"] or ""
        return data

    # -- actions ------------------------------------------------------------
    def new_campaign(self):
        data = self._campaign_fields()
        if not data:
            return
        ok, msg, _ = svc.create_campaign(self.app.conn, self.app.user["id"], data)
        (info if ok else error)(self, msg)
        self.refresh()

    def edit_campaign(self):
        c = self._campaign()
        if not c:
            return
        data = self._campaign_fields(c)
        if not data:
            return
        ok, msg = svc.update_campaign(self.app.conn, self.app.user["id"], c["id"], data)
        (info if ok else error)(self, msg)
        self.refresh()

    def delete_campaign(self):
        c = self._campaign()
        if not c:
            return
        if not confirm(self, f"Delete draft campaign '{c['name']}'?"):
            return
        ok, msg = svc.delete_campaign(self.app.conn, self.app.user["id"], c["id"])
        (info if ok else error)(self, msg)
        self.selected_id = None
        self.refresh()

    def _lifecycle(self, fn, label):
        c = self._campaign()
        if not c:
            return
        ok, msg = fn(self.app.conn, self.app.user["id"], c["id"])
        (info if ok else error)(self, msg)
        self.refresh()

    def do_start(self):
        self._lifecycle(svc.start_campaign, "start")

    def do_pause(self):
        self._lifecycle(svc.pause_campaign, "pause")

    def do_resume(self):
        self._lifecycle(svc.resume_campaign, "resume")

    def do_cancel(self):
        c = self._campaign()
        if not c:
            return
        if not confirm(self, f"Cancel campaign '{c['name']}'? Not-yet-sent messages will be skipped."):
            return
        self._lifecycle(svc.cancel_campaign, "cancel")

    def do_retry(self):
        self._lifecycle(svc.retry_failed, "retry")

    def do_restart(self):
        c = self._campaign()
        if not c:
            return
        if not confirm(self, f"Restart '{c['name']}' as a fresh draft? All recipients/jobs are cleared."):
            return
        self._lifecycle(svc.restart_campaign, "restart")

    def test_send(self):
        c = self._campaign()
        if not c:
            return
        dlg = FormDialog(self, "Send Test Email", [("email", "Send test to", "text", None)],
                         {"email": c["sender_email"]}, self.app.pal)
        if not dlg.result:
            return
        ok, msg = svc.test_send(self.app.conn, self.app.user["id"], c["id"], dlg.result["email"])
        (info if ok else error)(self, msg)

    def show_recipients(self):
        c = self._campaign()
        if not c:
            return
        rows = svc.campaign_recipients(self.app.conn, self.app.user["id"], c["id"])
        win = tk.Toplevel(self)
        win.title(f"Recipients — {c['name']}")
        tree = make_tree(win, [("id", "ID"), ("email", "Email"), ("name", "Name"),
                               ("status", "Status"), ("error", "Error")],
                         {"email": 260, "error": 300})
        if not rows:
            tree.insert("", "end", values=("", "No recipients yet — they are snapshotted when the campaign starts.", "", "", ""))
        for r in rows:
            tree.insert("", "end", values=(r["id"], r["email_snapshot"], r["name_snapshot"] or "",
                                           r["status"], (r["error_message"] or "")[:120]))

    def manage_attachments(self):
        c = self._campaign()
        if not c:
            return
        win = tk.Toplevel(self)
        win.title(f"Attachments — {c['name']}")
        tree = make_tree(win, [("id", "ID"), ("file", "File"), ("size", "Size (bytes)"), ("mime", "Type")],
                         {"file": 300})
        def reload():
            clear_tree(tree)
            for a in svc.list_attachments(self.app.conn, self.app.user["id"], c["id"]):
                tree.insert("", "end", values=(a["id"], a["original_filename"], a["size_bytes"], a["mime_type"]))
        reload()
        btns = ttk.Frame(win)
        btns.pack(fill="x", pady=6)
        def add():
            path = filedialog.askopenfilename(title="Choose attachment (max 4 MB: PDF, Word, Excel, CSV, TXT, images, ZIP)")
            if not path:
                return
            ok, msg, _ = svc.add_attachment(self.app.conn, self.app.user["id"], c["id"], path)
            (info if ok else error)(win, msg)
            reload()
        def delete():
            ids = selected_ids(tree)
            if not ids:
                warn(win, "Select an attachment first.")
                return
            svc.delete_attachment(self.app.conn, self.app.user["id"], c["id"], ids[0])
            reload()
        ttk.Button(btns, text="Add file", command=add).pack(side="left", padx=4)
        ttk.Button(btns, text="Delete selected", command=delete).pack(side="left", padx=4)
