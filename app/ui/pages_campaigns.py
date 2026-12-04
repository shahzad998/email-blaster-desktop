"""Dashboard + Campaigns pages (sidebar order: Overview, Campaigns)."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .. import services as svc
from ..personalization import render
from .helpers import (FormDialog, clear_tree, confirm, error, info, make_tree,
                      open_rendered_html_preview, selected_ids, warn)

CARD_COLORS = ("#e8fbf8", "#fff0f1", "#f2ebff", "#fff2ee")
ACTION_STYLES = {
    "Edit": "ActionPurple.TButton", "Preview HTML": "ActionBlue.TButton",
    "Test Send": "ActionTeal.TButton", "Pause": "ActionOrange.TButton",
    "Resume": "ActionGreen.TButton", "Cancel": "ActionRed.TButton",
    "Retry Failed": "ActionOrange.TButton", "Restart as Draft": "ActionGray.TButton",
    "Recipients": "ActionBlue.TButton", "Attachments": "ActionTeal.TButton",
    "Save as Template": "ActionPurple.TButton", "Delete": "ActionRed.TButton",
    "Rotate templates…": "ActionBlue.TButton",
    "Select All": "ActionGray.TButton", "Delete selected": "ActionRed.TButton",
}


class DashboardPage(ttk.Frame):
    def __init__(self, parent, app):
        # Compact by design: the whole page must fit one screen
        # (1240x800 window) with no scroll — header, two card rows,
        # chart + recent table and Quick Actions all visible at once.
        super().__init__(parent, padding=16)
        self.app = app
        pal = app.pal
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 12))
        # The button must be packed BEFORE the labels: labels packed
        # first take the full width, pushing a side=right button below
        # them (that bug made the header 43 px taller than needed).
        ttk.Button(top, text="+ New Campaign", style="Accent.TButton",
                   command=lambda: app.show_page("campaigns")).pack(side="right", pady=(5, 0))
        ttk.Label(top, text="Dashboard", font=("Segoe UI", 20, "bold")).pack(anchor="w")
        ttk.Label(top, text="Campaign performance at a glance",
                  foreground=pal["text2"]).pack(anchor="w", pady=(2, 0))

        self.cards = ttk.Frame(self)
        self.cards.pack(fill="x", pady=(0, 12))
        self.card_labels = {}
        for i, key in enumerate(["total", "running", "completed", "draft"]):
            title = key.replace("_", " ").title()
            card_bg = CARD_COLORS[i]
            f = tk.Frame(self.cards, bg=card_bg, padx=16, pady=10)
            f.grid(row=0, column=i, padx=(0 if i == 0 else 10, 0), sticky="nsew")
            self.cards.columnconfigure(i, weight=1)
            tk.Label(f, text=title, bg=card_bg, fg=pal["text2"],
                     font=("Segoe UI", 9)).pack(anchor="w")
            lab = tk.Label(f, text="0", bg=card_bg, fg=pal["text"],
                           font=("Segoe UI", 20, "bold"))
            lab.pack(anchor="w", pady=(4, 0))
            self.card_labels[key] = lab
        # Web dashboard.php has a SECOND row of 4 cards.
        self.cards2 = ttk.Frame(self)
        self.cards2.pack(fill="x", pady=(0, 12))
        for i, key in enumerate(["total_recipients", "submitted", "failed", "bounced"]):
            title = key.replace("_", " ").title()
            card_bg = CARD_COLORS[i]
            f = tk.Frame(self.cards2, bg=card_bg, padx=16, pady=10)
            f.grid(row=0, column=i, padx=(0 if i == 0 else 10, 0), sticky="nsew")
            self.cards2.columnconfigure(i, weight=1)
            tk.Label(f, text=title, bg=card_bg, fg=pal["text2"],
                     font=("Segoe UI", 9)).pack(anchor="w")
            lab = tk.Label(f, text="0", bg=card_bg, fg=pal["text"],
                           font=("Segoe UI", 20, "bold"))
            lab.pack(anchor="w", pady=(4, 0))
            self.card_labels[key] = lab
        # Quick Actions BEFORE the expanding lower frame (side
        # bottom) — anything packed after an expand widget collapses
        # to 1 px (see make_tree).
        actions = ttk.Frame(self)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        # Web dashboard.php Quick Actions: New Campaign / Import Contacts /
        # Create Template / Add SMTP Server (admin only).
        for label, key in [("New Campaign", "campaigns"),
                           ("Import Contacts", "contacts"),
                           ("Create Template", "templates")]:
            ttk.Button(actions, text=label,
                       command=lambda page=key: app.show_page(page)).pack(
                           side="left", fill="x", expand=True, padx=(0, 8))
        if app.user["role"] == "admin":
            ttk.Button(actions, text="Add SMTP Server",
                       command=lambda: app.show_page("smtp")).pack(
                           side="left", fill="x", expand=True, padx=(0, 8))

        lower = ttk.Frame(self)
        lower.pack(fill="both", expand=True)
        # The table gets more width than the chart, so its columns fit
        # without a horizontal scrollbar.
        lower.columnconfigure(0, weight=2)
        lower.columnconfigure(1, weight=3)
        lower.rowconfigure(0, weight=1)

        chart_panel = tk.Frame(lower, bg=pal["panel"], highlightbackground=pal["border"],
                               highlightthickness=1)
        chart_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        tk.Label(chart_panel, text="Delivery overview", bg=pal["panel"], fg=pal["text"],
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=18, pady=(16, 0))
        tk.Label(chart_panel, text="Recipient activity", bg=pal["panel"], fg=pal["muted"],
                 font=("Segoe UI", 9)).pack(anchor="w", padx=18, pady=(2, 0))
        self.chart = tk.Canvas(chart_panel, bg=pal["panel"], highlightthickness=0, height=150)
        self.chart.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        self.chart.bind("<Configure>", lambda _event: self._draw_chart())
        self.chart_values = {}

        table_panel = tk.Frame(lower, bg=pal["panel"], highlightbackground=pal["border"],
                               highlightthickness=1)
        table_panel.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        tk.Label(table_panel, text="Recent campaigns", bg=pal["panel"], fg=pal["text"],
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=18, pady=(16, 10))
        self.tree = make_tree(table_panel, [
            ("name", "Campaign"), ("status", "Status"),
            ("recipients", "Recipients"), ("sent", "Sent"),
            ("failed", "Failed"), ("created", "Created")],
            {"name": 130, "status": 82, "recipients": 82, "sent": 56,
             "failed": 56, "created": 100})
        # The recent list shows at most 5 campaigns: asking the tree
        # for its default 10 rows made the whole page 130 px taller
        # than the window, for empty space nobody sees.
        self.tree["height"] = 5
        # Web dashboard recent list links through to the campaign.
        self._recent_ids: list[int] = []
        self.tree.bind("<Double-Button-1>", self._open_campaign)


    def refresh(self):
        s = svc.dashboard_summary(self.app.conn, self.app.user["id"])
        for k, lab in self.card_labels.items():
            lab.config(text=f"{s[k]:,}")
        self.chart_values = {
            "Recipients": s["total_recipients"], "Submitted": s["submitted"],
            "Failed": s["failed"], "Bounced": s["bounced"]}
        self._draw_chart()
        clear_tree(self.tree)
        rows = svc.recent_campaigns(self.app.conn, self.app.user["id"])
        self._recent_ids = []
        if not rows:
            self.tree.insert("", "end", values=("No campaigns yet", "", "", "", "", ""))
            return
        for c in rows:
            self._recent_ids.append(c["id"])
            self.tree.insert("", "end", values=(c["name"], c["status"],
                                                c["total_recipients"], c["sent_count"],
                                                c["failed_count"],
                                                (c["created_at"] or "")[:10]))

    def _open_campaign(self, _event=None):
        """Double-click a recent campaign → open it in the workspace."""
        sel = self.tree.selection()
        if not sel:
            return
        index = self.tree.index(sel[0])
        if 0 <= index < len(self._recent_ids):
            self.app.show_page("campaigns")
            page = self.app.pages.get("campaigns")
            if page is not None:
                page.selected_id = self._recent_ids[index]
                page.refresh()

    def _draw_chart(self):
        if not hasattr(self, "chart_values"):
            return
        canvas = self.chart
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 50 or height < 80:
            return
        values = list(self.chart_values.items())
        maximum = max((value for _, value in values), default=0) or 1
        colors = [self.app.pal["accent"], "#f0784f", "#f3b551", "#5b40cc"]
        baseline = height - 34
        top = 24
        slot = width / len(values)
        for index, ((label, value), color) in enumerate(zip(values, colors)):
            x = slot * index + slot / 2
            bar_height = max(3, (baseline - top) * value / maximum)
            canvas.create_text(x, baseline - bar_height - 12, text=f"{value:,}",
                               fill=self.app.pal["text2"], font=("Segoe UI", 9))
            canvas.create_rectangle(x - 15, baseline - bar_height, x + 15, baseline,
                                   fill=color, outline="")
            canvas.create_text(x, baseline + 16, text=label, fill=self.app.pal["muted"],
                               font=("Segoe UI", 8))


class CampaignsPage(ttk.Frame):
    """Campaign Workspace + History in one page (web: campaigns.php)."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.selected_id = None
        self.page = 1
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="Campaigns", font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Button(top, text="+ New Campaign", style="Accent.TButton",
                   command=self.new_campaign).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=6)
        # Web campaigns.php History tab: 25/page with Prev/Next.
        self.page_label = ttk.Label(top, text="Page 1")
        self.page_label.pack(side="right", padx=6)
        ttk.Button(top, text="Next ▶", command=self._next_page).pack(side="right", padx=2)
        ttk.Button(top, text="◀ Prev", command=self._prev_page).pack(side="right", padx=2)
        # Live "Now Sending" strip: stats of the campaign that is
        # currently sending, shown above the list WITHOUT selecting it
        # — selected_id and the tree selection are never touched here,
        # so the user can look at any other campaign while one runs.
        # Packed before the tree (like every bar/workspace) so the
        # expanding table cannot collapse it.
        self._running_id = None
        self.running_strip = ttk.Frame(self)
        self.running_strip.pack(fill="x", pady=(0, 8))
        strip_top = ttk.Frame(self.running_strip)
        strip_top.pack(fill="x")
        self.running_name = ttk.Label(strip_top, text="",
                                      font=("Segoe UI", 11, "bold"))
        self.running_name.pack(side="left")
        self.running_status = ttk.Label(strip_top, text="",
                                        font=("Segoe UI", 10, "bold"))
        self.running_status.pack(side="left", padx=8)
        ttk.Button(strip_top, text="Open", command=self._open_running).pack(side="right")
        self.running_bar = ttk.Progressbar(self.running_strip, orient="horizontal",
                                           mode="determinate",
                                           style="Modern.Horizontal.TProgressbar")
        self.running_bar.pack(fill="x", pady=(4, 2))
        self.running_stats = ttk.Label(self.running_strip, text="",
                                       font=("Segoe UI", 9))
        self.running_stats.pack(anchor="w")
        self.running_strip.pack_forget()
        # workspace / detail — created and packed BEFORE the tree
        # (side bottom) so the expanding tree cannot collapse it to
        # 1 px (see make_tree); visually it still sits below the table.
        det = tk.Frame(self, bg=self.app.pal["panel"],
                       highlightbackground=self.app.pal["border"],
                       highlightthickness=1, padx=12, pady=10)
        det.pack(side="bottom", fill="x", padx=12, pady=(4, 8))
        tk.Label(det, text="Campaign workspace", bg=self.app.pal["panel"],
                 fg=self.app.pal["text2"], font=("Segoe UI", 9, "bold")).pack(
                     anchor="w", pady=(0, 6))
        # Sending progress — web progressPanelHtml: "Sending Progress"
        # + status badge, full-width bar, Total / Submitted / Failed /
        # Pending tiles, polled every 4 s. It sits at the TOP of the
        # workspace so it is the first thing seen when a campaign
        # starts; a draft shows "Not started yet" here instead.
        prog = ttk.Frame(det)
        prog.pack(fill="x", pady=(0, 6))
        title_row = ttk.Frame(prog)
        title_row.pack(fill="x")
        ttk.Label(title_row, text="Sending Progress",
                  font=("Segoe UI", 12, "bold")).pack(side="left")
        self.progress_status = ttk.Label(title_row, text="",
                                         font=("Segoe UI", 10, "bold"))
        self.progress_status.pack(side="right")
        self.progress_bar = ttk.Progressbar(prog, orient="horizontal",
                                            mode="determinate",
                                            style="Modern.Horizontal.TProgressbar")
        self.progress_bar.pack(fill="x", pady=(4, 6))
        tiles = ttk.Frame(prog)
        tiles.pack(fill="x")
        self.tile_values = {}
        for i, (key, label) in enumerate([("total", "Total"), ("submitted", "Submitted"),
                                          ("failed", "Failed"), ("pending", "Pending")]):
            cell = tk.Frame(tiles, bg=self.app.pal["panel_alt"], padx=10, pady=6)
            cell.grid(row=0, column=i, padx=(0 if i == 0 else 8, 0), sticky="nsew")
            tiles.columnconfigure(i, weight=1)
            tk.Label(cell, text=label, bg=self.app.pal["panel_alt"],
                     fg=self.app.pal["text2"], font=("Segoe UI", 9)).pack(anchor="w")
            val = tk.Label(cell, text="0", bg=self.app.pal["panel_alt"],
                           fg=self.app.pal["text"], font=("Segoe UI", 14, "bold"))
            val.pack(anchor="w")
            self.tile_values[key] = val
        self.progress_label = ttk.Label(prog, text="", wraplength=800, justify="left")
        self.progress_label.pack(anchor="w", pady=(6, 0))
        self.detail = ttk.Label(det, text="Select a campaign to see its workspace, recipients and lifecycle controls.",
                                wraplength=800, justify="left")
        self.detail.pack(anchor="w")
        # Prominent Start button (web: gradient green "Start Campaign",
        # the ONLY lifecycle button shown for a draft). It lives on its
        # own row so it can never be missed among the small buttons.
        self.start_btn = ttk.Button(det, text="▶  Start Campaign", style="Accent.TButton",
                                    command=self.do_start)
        self.start_btn.pack(anchor="w", pady=(8, 0))
        self.start_btn.pack_forget()
        btns = ttk.Frame(det)
        btns.pack(fill="x", pady=(8, 0))
        btns2 = ttk.Frame(det)
        btns2.pack(fill="x", pady=(3, 0))
        self._action_buttons = {}
        # Two rows: all 13 lifecycle buttons in one row overflow the
        # window and the last ones collapse to 1 px, so the row is
        # split (row 1: lifecycle, row 2: content / management).
        for row, labels in (
                (btns, [("Edit", self.edit_campaign), ("Preview HTML", self.preview_html),
                        ("Test Send", self.test_send),
                        ("Pause", self.do_pause),
                        ("Resume", self.do_resume), ("Cancel", self.do_cancel),
                        ("Retry Failed", self.do_retry), ("Restart as Draft", self.do_restart)]),
                (btns2, [("Recipients", self.show_recipients), ("Attachments", self.manage_attachments),
                         ("Save as Template", self.save_as_template),
                         ("Rotate templates…", self.manage_templates),
                         ("Delete", self.delete_campaign),
                         ("Select All", self.select_all_campaigns),
                         ("Delete selected", self.delete_selected)])):
            for label, fn in labels:
                btn = ttk.Button(row, text=label, style=ACTION_STYLES[label],
                                 command=fn)
                btn.pack(side="left", padx=1)
                self._action_buttons[label] = btn
        self._poll_after = None
        self.after(4000, self._poll_progress)

        self.tree = make_tree(self, [("id", "ID"), ("name", "Name"), ("status", "Status"),
                                     ("subject", "Subject"), ("sent", "Sent"),
                                     ("failed", "Failed"), ("total", "Recipients"),
                                     ("created", "Created")],
                              {"id": 50, "name": 220, "status": 100, "subject": 260,
                               "created": 110})
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

    def _poll_progress(self):
        """Web refreshProgress polls stats every 4 s while a started
        campaign is open — the desktop does the same for the workspace."""
        try:
            if getattr(self.app, "current", None) == "campaigns" and self.selected_id:
                camp = svc.get_campaign(self.app.conn, self.app.user["id"], self.selected_id)
                # Web refreshProgress polls while queued/running/paused.
                if camp and camp["status"] in ("queued", "running", "paused"):
                    self.refresh()
        except Exception:
            pass
        try:
            self.after(4000, self._poll_progress)
        except Exception:
            pass

    # == helpers ============================================================
    def _prev_page(self):
        self.page = max(1, self.page - 1)
        self.refresh()

    def _next_page(self):
        total = svc.list_campaigns_count(self.app.conn, self.app.user["id"])
        if self.page * 25 < total:
            self.page += 1
            self.refresh()

    def refresh(self):
        clear_tree(self.tree)
        total = svc.list_campaigns_count(self.app.conn, self.app.user["id"])
        total_pages = max(1, -(-total // 25))
        self.page = min(max(1, self.page), total_pages)
        self.page_label.config(text=f"Page {self.page} of {total_pages}  ({total} total)")
        rows = svc.list_campaigns(self.app.conn, self.app.user["id"],
                                  page=self.page, per_page=25)
        if not rows:
            self.tree.insert("", "end", values=("", "No campaigns yet — create one with + New Campaign",
                                                "", "", "", "", "", ""))
        for c in rows:
            self.tree.insert("", "end", values=(c["id"], c["name"], c["status"], c["subject"],
                                                c["sent_count"], c["failed_count"], c["total_recipients"],
                                                (c["created_at"] or "")[:10]))
        self._update_running_strip()
        if self.selected_id:
            self._show_detail()

    def _update_running_strip(self):
        """Live stats of the campaign that is currently sending — shown
        in the strip above the list WITHOUT selecting it: selected_id
        and the tree selection are never touched here."""
        camp = svc.running_campaign(self.app.conn, self.app.user["id"])
        if not camp:
            self._running_id = None
            self.running_strip.pack_forget()
            return
        self._running_id = camp["id"]
        total = int(camp.get("total_recipients") or 0)
        submitted = int(camp.get("submitted_count") or 0)
        failed = int(camp.get("failed_count") or 0)
        pending = max(0, total - submitted - failed)
        pct = round((submitted + failed) / total * 100) if total else 0
        self.running_name.config(text=f"▶  Now Sending — {camp['name']}")
        self.running_status.config(text=camp["status"].upper())
        self.running_bar.config(value=pct)
        self.running_stats.config(
            text=f"{submitted:,} sent · {failed:,} failed · {pending:,} pending · {pct}%")
        # Re-pack before the tree so the strip always sits above the
        # list, even after being hidden and shown again.
        self.running_strip.pack(fill="x", pady=(0, 8), before=self.tree)

    def _open_running(self, _event=None):
        """Open the currently sending campaign in the workspace — only
        ever on the user's own click, never automatically."""
        if self._running_id:
            self.selected_id = self._running_id
            self.refresh()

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
            self.progress_status.config(text="")
            self.progress_label.config(text="")
            self.progress_bar.config(value=0)
            for val in self.tile_values.values():
                val.config(text="0")
            self.start_btn.pack_forget()
            self._update_buttons(None)
            return
        lists = {l["id"]: l["name"] for l in svc.list_contact_lists(self.app.conn, self.app.user["id"])}
        stats = svc.campaign_stats(self.app.conn, self.app.user["id"], c["id"])
        preview = svc.start_preview(self.app.conn, self.app.user["id"], c["id"])
        smtp_text = (f"Preferred SMTP: {preview['smtp_label']}"
                     if preview and preview.get("smtp_label")
                     else f"Automatic (active SMTP pool — {preview['smtp_server_count'] if preview else 0} server(s))")
        pool = svc.list_campaign_templates(self.app.conn, self.app.user["id"], c["id"])
        tpl_text = (f"Templates rotating randomly: {', '.join(t['name'] for t in pool)}"
                    if pool else "Templates: campaign body only (no rotation)")
        # The mail goes out from the SMTP server's own identity — the
        # campaign no longer asks for a sender email at all.
        if c.get("sender_email"):
            from_text = f"{c['sender_name']} <{c['sender_email']}>"
        elif c.get("smtp_server_id"):
            srv = next((s for s in svc.list_smtp_servers(self.app.conn, self.app.user)
                        if s["id"] == c["smtp_server_id"]), None)
            from_text = (f"{c['sender_name'] or srv['label']} <{srv['from_email']}>"
                         if srv else (c["sender_name"] or "SMTP server identity"))
        else:
            from_text = (f"{c['sender_name']} via the sending SMTP server"
                         if c.get("sender_name") else "Sending SMTP server's identity")
        self.detail.config(
            text=f"#{c['id']}  {c['name']}  —  {c['status'].upper()}\n"
                 f"Subject: {c['subject']}\nFrom: {from_text}\n"
                 f"SMTP: {smtp_text}\n"
                 f"List: {lists.get(c['contact_list_id'], '—')}   "
                 f"Interval: {c['send_interval_seconds']}s   Batch: {c['batch_size']}\n"
                 f"{tpl_text}\n"
                 f"Recipients by status: {stats['recipients_by_status'] or 'none yet (created on Start)'}\n"
                 f"Sent {c['sent_count']}  Failed {c['failed_count']}  "
                 f"Delivered {c['delivered_count']}  Bounced {c['bounced_count']}  "
                 f"Total {c['total_recipients']}")
        # Web progress panel: pct = (submitted + failed) / total.
        total = c["total_recipients"] or 0
        done = (c["submitted_count"] or 0) + (c["failed_count"] or 0)
        pct = round(100.0 * done / total) if total else 0
        jobs = self.app.conn.execute(
            "SELECT COUNT(*) FROM email_jobs WHERE campaign_id=?"
            " AND status IN ('pending','processing')", (c["id"],)).fetchone()[0]
        self.progress_status.config(text=c["status"].upper())
        self.progress_bar.config(value=pct)
        self.tile_values["total"].config(text=str(total))
        self.tile_values["submitted"].config(text=str(c["submitted_count"] or 0))
        self.tile_values["failed"].config(text=str(c["failed_count"] or 0))
        self.tile_values["pending"].config(text=str(jobs))
        if c["status"] in ("queued", "running", "paused"):
            self.progress_label.config(
                text=f"{pct}% complete — {done} of {total} processed")
        elif c["status"] in ("completed", "cancelled", "failed"):
            self.progress_label.config(
                text=f"Finished — {pct}% processed ({done} of {total})")
        else:  # draft
            self.progress_label.config(
                text="Not started yet — select Start Campaign below to queue it.")
        if c["status"] == "draft":
            self.start_btn.pack(anchor="w", pady=(10, 0))
        else:
            self.start_btn.pack_forget()
        self._update_buttons(c["status"])

    def _update_buttons(self, status):
        """Lifecycle buttons are ALWAYS clickable. A disabled ttk button
        swallows the click with zero feedback — Shahzad reported tapping
        Pause did nothing at all. The handlers themselves validate the
        status and show the exact reason (e.g. a draft must be started
        first), so no click is ever silent."""
        for btn in self._action_buttons.values():
            btn.config(state="normal")

    def _campaign_fields(self, initial=None):
        lists = svc.list_contact_lists(self.app.conn, self.app.user["id"])
        # Web list select shows "Name (member_count)".
        list_names = ["(none)"] + [
            f"{l['id']}: {l['name']} ({l.get('member_count') or 0} contacts)"
            for l in lists]
        templates = svc.list_templates(self.app.conn, self.app.user["id"])
        tpl_names = ["(none)"] + [f"{t['id']}: {t['name']}" for t in templates]
        # Web: Preferred SMTP Server dropdown (active servers only).
        # The first option is Automatic — the whole active pool is used
        # (round-robin, web pacing); picking a server only tries it
        # first, the pool is still the fallback. Nothing here is required.
        auto_label = "Automatic — use all active servers (pool)"
        servers = [s for s in svc.list_smtp_servers(self.app.conn, self.app.user)
                   if s["status"] == "active"]
        server_names = [auto_label] + [
            f"{s['id']}: {s['label']} — {s['from_email']}" for s in servers]
        initial = dict(initial or {})
        is_new = not initial.get("id")
        if is_new:
            # Web blankTab() defaults.
            initial.setdefault("name", "Untitled Campaign")
            initial.setdefault("html_body",
                               "<h1>Hello!</h1><p>Write your email content here.</p>")
        if initial.get("contact_list_id"):
            initial["list"] = f"{initial['contact_list_id']}: " + next(
                (f"{l['name']} ({l.get('member_count') or 0} contacts)"
                 for l in lists if l["id"] == initial["contact_list_id"]), "")
        else:
            initial["list"] = "(none)"
        initial["template"] = "(none)"
        if initial.get("smtp_server_id"):
            match = next((s for s in servers
                          if s["id"] == initial["smtp_server_id"]), None)
            # A stored preference for a server that is no longer active
            # falls back to Automatic instead of a dangling label.
            initial["smtp_server"] = (
                f"{match['id']}: {match['label']} — {match['from_email']}"
                if match else auto_label)
        else:
            initial["smtp_server"] = auto_label
        known = svc.known_variables(self.app.conn, self.app.user["id"])
        shown = known[:8]
        tokens = " ".join("{{" + k + "}}" for k in
                          ["first_name", "last_name", "email"] + shown)
        if len(known) > 8:
            tokens += " …"
        dlg = FormDialog(self, "Campaign", [
            ("name", "Name", "text", None),
            ("subject", f"Subject (variables: {tokens})", "text", None),
            ("sender_name", "Sender name (display name — the email address always comes from the SMTP server)", "text", None),
            ("list", "Recipient list", "combo", list_names),
            ("smtp_server", "SMTP server (optional — Automatic: all active servers)", "combo", server_names),
            ("template", "Load from template (optional)", "combo", tpl_names),
            ("send_interval_seconds", "Send interval (seconds, min 30 — web default 30)", "text", None),
            ("batch_size", "Batch size (per SMTP, 1–200 — web default 1)", "text", None),
            ("html_body", f"HTML body (variables: {tokens})", "multiline", None),
            ("plain_text_body", "Plain-text body", "multiline", None),
        ], initial, self.app.pal)
        if not dlg.result:
            return None
        r = dlg.result
        data = {"name": r["name"], "subject": r["subject"],
                "sender_name": r["sender_name"],
                # No sender-email field: the mail always goes out from
                # the SMTP server's own identity (see SmtpPool). Any
                # old stored sender email is cleared on edit.
                "sender_email": "",
                "html_body": r["html_body"], "plain_text_body": r["plain_text_body"],
                "send_interval_seconds": r["send_interval_seconds"] or "30",
                "batch_size": r["batch_size"] or "1"}
        if r["list"] != "(none)":
            data["contact_list_id"] = int(r["list"].split(":", 1)[0])
        # Automatic = store NO preferred server (NULL); Start/Resume/
        # Retry/test-send then auto-use every active server in the pool.
        if r.get("smtp_server") and r["smtp_server"] != auto_label:
            data["smtp_server_id"] = int(r["smtp_server"].split(":", 1)[0])
        else:
            data["smtp_server_id"] = None
        if r["template"] != "(none)":
            tid = int(r["template"].split(":", 1)[0])
            t = next((x for x in templates if x["id"] == tid), None)
            if t:
                # Web: loading a template replaces the tab's subject and
                # body — with a confirm first if the tab already has content.
                has_content = bool(data["subject"].strip() or data["html_body"].strip()
                                   or data["plain_text_body"].strip())
                if not has_content or confirm(
                        self, "Replace this campaign's subject and body with"
                              f" the template '{t['name']}'?"):
                    data["subject"] = t["subject"] or ""
                    data["html_body"] = t["html_body"] or ""
                    data["plain_text_body"] = t["plain_text_body"] or ""
        return data

    # == actions ============================================================
    def new_campaign(self):
        data = self._campaign_fields()
        if not data:
            return
        ok, msg, new_id = svc.create_campaign(self.app.conn, self.app.user["id"], data)
        if not ok:
            error(self, msg)
            return
        self.selected_id = new_id
        self.refresh()
        # Draft-only: a new campaign NEVER starts on its own. It sits in
        # draft until the user presses "Start Campaign" in the workspace.
        # (Previously a "Start it now?" popup appeared right after
        # creating, which pushed the user to start immediately.)
        info(self, f"Campaign '{data['name']}' created as a draft.\n\n"
                   "When you're ready to send it, press ▶ Start Campaign in the workspace.")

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
        if not confirm(self, f"Delete campaign '{c['name']}'? (Draft, paused or ended campaigns only.)"):
            return
        ok, msg = svc.delete_campaign(self.app.conn, self.app.user["id"], c["id"])
        (info if ok else error)(self, msg)
        self.selected_id = None
        self.refresh()

    def select_all_campaigns(self):
        """Select every campaign on this page, so 'Delete selected'
        can remove them all at once. (Ctrl+click / Shift+click still
        select individual rows.)"""
        self.tree.selection_set(self.tree.get_children())
        # selection_set fires <<TreeviewSelect>> → _on_select, which
        # shows the first selected campaign in the workspace.

    def delete_selected(self):
        """Web: POST /api/campaigns/delete.php with ids[] — deletes what
        it can, skips active/in-flight campaigns."""
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select at least one campaign.")
            return
        if not confirm(self, f"Delete {len(ids)} campaign(s)? Active campaigns will be skipped."):
            return
        deleted, skipped = svc.delete_many_campaigns(self.app.conn, self.app.user["id"], ids)
        info(self, f"Deleted {deleted} campaign(s); {skipped} active, in-flight, or unavailable campaign(s) were skipped.")
        self.selected_id = None
        self.refresh()

    def save_as_template(self):
        """Web: Save as Template button in the workspace — prompts for a
        template name, then saves the campaign's subject + bodies."""
        from tkinter import simpledialog
        c = self._campaign()
        if not c:
            return
        name = simpledialog.askstring("Save as Template", "Template name:",
                                      initialvalue=c["name"], parent=self)
        if not name:
            return
        ok, msg, _ = svc.create_template(self.app.conn, self.app.user["id"],
                                         name.strip(), c["subject"], c["html_body"],
                                         c.get("plain_text_body"))
        (info if ok else error)(self, msg)

    def manage_templates(self):
        """Attach templates to a campaign for random rotation at send
        time. Draft/paused only; an empty selection means the campaign
        uses its own body."""
        c = self._campaign()
        if not c:
            return
        if c["status"] not in ("draft", "paused"):
            error(self, "Templates can only be changed while the campaign is a draft or paused.")
            return
        templates = svc.list_templates(self.app.conn, self.app.user["id"])
        if not templates:
            info(self, "No templates yet — create one from the Templates page first.")
            return
        current = {t["id"] for t in svc.list_campaign_templates(
            self.app.conn, self.app.user["id"], c["id"])}
        win = tk.Toplevel(self)
        win.title(f"Rotate templates — {c['name']}")
        ttk.Label(win, text="Tick the templates to rotate randomly at send time.\nEmpty selection = the campaign uses its own body.",
                  justify="left").pack(anchor="w", padx=12, pady=(12, 6))
        lb = tk.Listbox(win, selectmode="extended", width=60,
                        height=min(12, max(4, len(templates))))
        lb.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        for i, t in enumerate(templates):
            lb.insert("end", f"{t['name']}  —  {t.get('subject') or ''}")
            if t["id"] in current:
                lb.selection_set(i)
        btns = ttk.Frame(win)
        btns.pack(fill="x", padx=12, pady=(0, 12))

        def save():
            chosen = [templates[i]["id"] for i in lb.curselection()]
            ok, msg = svc.set_campaign_templates(
                self.app.conn, self.app.user["id"], c["id"], chosen)
            (info if ok else error)(self, msg)
            if ok:
                win.destroy()
                self.refresh()

        ttk.Button(btns, text="Save", style="Accent.TButton",
                   command=save).pack(side="right", padx=2)
        ttk.Button(btns, text="Cancel",
                   command=win.destroy).pack(side="right", padx=2)

    def _lifecycle(self, fn, label):
        c = self._campaign()
        if not c:
            return
        ok, msg = fn(self.app.conn, self.app.user["id"], c["id"])
        (info if ok else error)(self, msg)
        self.refresh()

    def do_start(self):
        """Web bindLifecycleButtons — confirm first, using the list name
        and member count, then queue. If anything blocks the start
        (no list, no SMTP, no eligible recipients) the exact reason is
        shown instead of failing silently."""
        c = self._campaign()
        if not c:
            return
        if c["status"] != "draft":
            warn(self, "This campaign has already been started.")
            return
        preview = svc.start_preview(self.app.conn, self.app.user["id"], c["id"])
        if preview is None:
            error(self, "Campaign not found.")
            return
        if not preview["list_name"]:
            error(self, "Select a recipient list before starting.")
            return
        smtp_text = (f"Preferred SMTP: {preview['smtp_label']}"
                     if preview["smtp_label"]
                     else f"Automatic (active SMTP pool — {preview['smtp_server_count']} server(s))")
        if preview["smtp_server_count"] == 0:
            error(self, "No active SMTP server is configured yet. Ask an administrator to add one in Settings → SMTP Servers.")
            return
        if not confirm(
                self,
                f"Start \"{c['name']}\" and send only to \"{preview['list_name']}\" "
                f"({preview['member_count']} contact{'s' if preview['member_count'] != 1 else ''})?\n\n"
                f"Eligible recipients (subscribed, not suppressed): {preview['eligible_count']}\n"
                f"{smtp_text}\n"
                f"Pace: {preview['batch_size']} per SMTP every {preview['send_interval_seconds']}s"):
            return
        ok, msg = svc.start_campaign(self.app.conn, self.app.user["id"], c["id"])
        (info if ok else error)(self, msg)
        self.refresh()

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
        if not confirm(self, f"Create a fresh draft from \"{c['name']}\"? The previous run will remain in campaign history."):
            return
        # Web restartAsDraft returns the NEW campaign id — select it so the
        # user lands on the fresh draft, with the old run still in history.
        ok, msg, new_id = svc.restart_campaign(self.app.conn, self.app.user["id"], c["id"])
        if not ok:
            error(self, msg)
            return
        info(self, msg)
        self.selected_id = new_id
        self.refresh()

    def preview_html(self):
        """Web: campaigns.js Preview button — sandboxed iframe with the
        campaign's HTML body as srcdoc. Desktop opens the personalised
        HTML rendered in the default browser (see helpers)."""
        c = self._campaign()
        if not c:
            return
        sample = {"first_name": "Ali", "last_name": "Khan",
                  "email": "ali@example.com", "var1": "VIP",
                  "name": "Ali Khan"}
        recipients = svc.campaign_recipients(self.app.conn, self.app.user["id"], c["id"])
        if recipients:
            first = recipients[0]
            sample = {"first_name": (first.get("name_snapshot") or "Ali").split(" ")[0],
                      "last_name": " ".join((first.get("name_snapshot") or "Ali Khan").split(" ")[1:]),
                      "email": first.get("email_snapshot") or "ali@example.com",
                      "var1": "VIP", "name": first.get("name_snapshot") or "Ali Khan"}
        open_rendered_html_preview(self, c["name"], render(c.get("html_body"), sample))

    def test_send(self):
        c = self._campaign()
        if not c:
            return
        dlg = FormDialog(self, "Send Test Email", [("email", "Send test to", "text", None)],
                         {"email": self.app.user["email"]}, self.app.pal)
        if not dlg.result:
            return
        ok, msg = svc.test_send(self.app.conn, self.app.user["id"], c["id"], dlg.result["email"])
        (info if ok else error)(self, msg)

    def show_recipients(self):
        """Web Recipient Queue panel — only pending/processing jobs,
        25/page, first pending row marked 'Next up', edit only while paused."""
        c = self._campaign()
        if not c:
            return
        win = tk.Toplevel(self)
        win.title(f"Recipient Queue — {c['name']}")
        search_var = tk.StringVar()
        page = {"n": 1}
        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=8, pady=6)
        ttk.Label(bar, text="Search:").pack(side="left")
        ttk.Entry(bar, textvariable=search_var, width=30).pack(side="left", padx=6)
        ttk.Button(bar, text="Search", command=lambda: reload(1)).pack(side="left")
        ttk.Button(bar, text="Clear", command=lambda: (search_var.set(""), reload(1))).pack(side="left", padx=4)
        # Pagination + action buttons BEFORE the tree (side
        # bottom) — a tree packed with expand=True collapses
        # anything packed after it to 1 px (see make_tree).
        shown = {"items": []}
        nav = ttk.Frame(win)
        nav.pack(side="bottom", fill="x", padx=8, pady=6)
        nav_label = ttk.Label(nav, text="")
        nav_label.pack(side="left")
        ttk.Button(nav, text="Previous",
                   command=lambda: reload(max(1, page["n"] - 1))).pack(side="right", padx=2)
        ttk.Button(nav, text="Next", command=lambda: reload(page["n"] + 1)).pack(side="right", padx=2)

        def reload(p):
            page["n"] = max(1, p)
            clear_tree(tree)
            queue = svc.pending_queue(self.app.conn, self.app.user["id"], c["id"],
                                      page["n"], search_var.get().strip())
            total_pages = max(1, -(-queue["total"] // queue["per_page"]))
            page["n"] = min(page["n"], total_pages)
            if page["n"] != p:
                queue = svc.pending_queue(self.app.conn, self.app.user["id"], c["id"],
                                          page["n"], search_var.get().strip())
            first_pending = next(
                (i for i, r in enumerate(queue["items"]) if r["job_status"] == "pending"), -1)
            shown["items"] = list(queue["items"])
            for i, r in enumerate(queue["items"]):
                num = (page["n"] - 1) * queue["per_page"] + i + 1
                label = f"{num} ★ Next up" if (page["n"] == 1 and not search_var.get().strip()
                                               and i == first_pending) else str(num)
                tree.insert("", "end", values=(
                    label, r["email_snapshot"],
                    "In progress" if r["job_status"] == "processing" else "Pending",
                    "Custom content" if (r.get("has_subject_override") or r.get("has_html_body_override")
                                         or r.get("has_plain_text_body_override")) else "Campaign content",
                    (r["error_message"] or "")[:120]))
            nav_label.config(
                text=f"{queue['total']} pending  ·  Page {page['n']} of {total_pages}  ·  "
                     "Pause the campaign to edit one email.")

        def edit_recipient():
            """Web: per-recipient override editor — only on a PAUSED
            campaign, only for a still-pending recipient."""
            selection = tree.selection()
            if not selection:
                warn(win, "Select a recipient first.")
                return
            index = tree.index(selection[0])
            recip = shown["items"][index] if 0 <= index < len(shown["items"]) else None
            if not recip:
                warn(win, "Select a recipient first.")
                return
            camp = svc.get_campaign(self.app.conn, self.app.user["id"], c["id"])
            if camp["status"] != "paused":
                error(win, "Pause the campaign before editing an individual email.")
                return
            if recip["job_status"] != "pending":
                error(win, "This email is no longer pending. Refresh the queue and try again.")
                return
            # Web recipientForEdit: the editor is prefilled with the
            # override if one exists, else the campaign's own content.
            editable, err = svc.recipient_for_edit(
                self.app.conn, self.app.user["id"], c["id"], recip["id"])
            if editable is None:
                error(win, err or "This email can no longer be edited.")
                return
            dlg = FormDialog(win, f"Custom email — {recip['email_snapshot']}", [
                ("subject_override", "Custom subject (leave blank to use the campaign subject)", "text", None),
                ("html_body_override", "Custom HTML body (leave blank to use the campaign body)", "multiline", None),
                ("plain_text_body_override", "Custom plain-text body (leave blank to use the campaign body)", "multiline", None)],
                {"subject_override": editable["subject"] or "",
                 "html_body_override": editable["html_body"] or "",
                 "plain_text_body_override": editable["plain_text_body"] or ""},
                self.app.pal)
            if not dlg.result:
                return
            ok, msg = svc.update_recipient_override(
                self.app.conn, self.app.user["id"], c["id"], recip["id"],
                subject_override=dlg.result["subject_override"].strip() or None,
                html_body_override=dlg.result["html_body_override"].strip() or None,
                plain_text_body_override=dlg.result["plain_text_body_override"].strip() or None)
            (info if ok else error)(win, msg)
            reload(page["n"])
            self.refresh()

        def clear_override():
            """Delete the override (service: all-None falls back to the
            campaign content). Same guards as the editor: paused
            campaign, still-pending recipient."""
            selection = tree.selection()
            if not selection:
                warn(win, "Select a recipient first.")
                return
            index = tree.index(selection[0])
            recip = shown["items"][index] if 0 <= index < len(shown["items"]) else None
            if not recip:
                warn(win, "Select a recipient first.")
                return
            camp = svc.get_campaign(self.app.conn, self.app.user["id"], c["id"])
            if camp["status"] != "paused":
                error(win, "Pause the campaign before clearing an override.")
                return
            if recip["job_status"] != "pending":
                error(win, "This email is no longer pending. Refresh the queue and try again.")
                return
            if not (recip.get("has_subject_override") or recip.get("has_html_body_override")
                    or recip.get("has_plain_text_body_override")):
                info(win, "This email has no custom content — it already uses the campaign content.")
                return
            if not confirm(win, f"Clear the custom content for {recip['email_snapshot']}?\n"
                                "It will use the campaign subject and body again."):
                return
            ok, msg = svc.update_recipient_override(
                self.app.conn, self.app.user["id"], c["id"], recip["id"],
                subject_override=None, html_body_override=None,
                plain_text_body_override=None)
            if ok:
                info(win, "Custom content cleared — this email now uses the campaign content.")
            else:
                error(win, msg)
            reload(page["n"])
            self.refresh()

        btns = ttk.Frame(win)
        btns.pack(side="bottom", fill="x", pady=6)
        ttk.Button(btns, text="Edit recipient email (paused campaigns only)",
                   command=edit_recipient).pack(side="left", padx=4)
        ttk.Button(btns, text="Clear override", command=clear_override).pack(side="left", padx=4)
        ttk.Button(btns, text="Refresh", command=lambda: reload(page["n"])).pack(side="left", padx=4)

        tree = make_tree(win, [("queue", "Queue #"), ("email", "Email"), ("status", "Status"),
                               ("content", "Content"), ("error", "Error")],
                         {"email": 240, "error": 260})
        # Double-click a row opens the same override editor as the button.
        tree.bind("<Double-Button-1>", lambda _e: edit_recipient())
        reload(1)

    def manage_attachments(self):
        c = self._campaign()
        if not c:
            return
        win = tk.Toplevel(self)
        win.title(f"Attachments — {c['name']}")
        # Total + buttons BEFORE the tree (side bottom) — see
        # make_tree.
        # Web: 4 MB per file, 7 MB total; sizes shown in KB.
        total_label = ttk.Label(win, text="")
        total_label.pack(side="bottom", fill="x", padx=8, pady=(4, 0))
        def reload():
            clear_tree(tree)
            items = svc.list_attachments(self.app.conn, self.app.user["id"], c["id"])
            total = sum(a["size_bytes"] or 0 for a in items)
            for a in items:
                kb = (a["size_bytes"] or 0) / 1024
                tree.insert("", "end", values=(a["id"], a["original_filename"],
                                               f"{kb:.1f} KB", a["mime_type"]))
            if not items:
                tree.insert("", "end", values=("", "No attachments yet — add a file (max 4 MB each).", "", ""))
            total_label.config(
                text=f"Total: {total / 1024:.1f} KB of 7 MB  ·  {len(items)} file(s)  ·  "
                     "Max 4 MB per file (PDF, Word, Excel, CSV, TXT, images, ZIP)")
        btns = ttk.Frame(win)
        btns.pack(side="bottom", fill="x", pady=6)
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
            if svc.delete_attachment(self.app.conn, self.app.user["id"], c["id"], ids[0]):
                info(win, "Attachment deleted.")
            else:
                error(win, "Attachment not found.")
            reload()
        ttk.Button(btns, text="Add file", command=add).pack(side="left", padx=4)
        ttk.Button(btns, text="Delete selected", command=delete).pack(side="left", padx=4)

        tree = make_tree(win, [("id", "ID"), ("file", "File"), ("size", "Size"), ("mime", "Type")],
                         {"file": 300})
        reload()
