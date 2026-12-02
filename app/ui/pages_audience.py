"""Contacts, Contact Lists, Templates pages (sidebar: Audience, Content)."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk

from .. import services as svc
from ..csv_import import analyze_csv, commit_rows
from ..personalization import render
from .helpers import (FormDialog, clear_tree, confirm, error, info, make_tree,
                      selected_ids, warn)


class ContactsPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="Contacts", font=("Segoe UI", 16, "bold")).pack(side="left")
        self.search_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.search_var, width=28).pack(side="left", padx=8)
        ttk.Button(top, text="Search", command=self.refresh).pack(side="left")
        self.status_var = tk.StringVar(value="")
        ttk.Combobox(top, textvariable=self.status_var, state="readonly",
                     values=["", "subscribed", "unsubscribed", "bounced", "blocked"],
                     width=14).pack(side="left", padx=6)
        for label, fn in [("Import CSV", self.import_csv), ("Export CSV", self.export_csv),
                          ("Delete selected", self.delete_selected), ("+ Add", self.add_contact)]:
            ttk.Button(top, text=label, command=fn).pack(side="right", padx=2)
        self.tree = make_tree(self, [("id", "ID"), ("email", "Email"), ("first", "First name"),
                                     ("last", "Last name"), ("status", "Status")],
                              {"id": 50, "email": 280})
        self.tree.bind("<Double-1>", lambda _e: self.edit_contact())
        ttk.Button(self, text="Edit selected (double-click also works)", command=self.edit_contact).pack(anchor="e", pady=6)
        self._preview = None

    def refresh(self):
        clear_tree(self.tree)
        rows = svc.list_contacts(self.app.conn, self.app.user["id"],
                                 self.search_var.get().strip(),
                                 self.status_var.get())
        if not rows:
            self.tree.insert("", "end", values=("", "No contacts yet.", "", "", ""))
            return
        for c in rows:
            self.tree.insert("", "end", values=(c["id"], c["email"], c.get("first_name") or "",
                                                c.get("last_name") or "", c["status"]))

    def add_contact(self):
        dlg = FormDialog(self, "Add Contact", [
            ("email", "Email", "text", None), ("first_name", "First name", "text", None),
            ("last_name", "Last name", "text", None),
            ("status", "Status", "combo", ["subscribed", "unsubscribed", "bounced", "blocked"])],
            {"status": "subscribed"}, self.app.pal)
        if not dlg.result:
            return
        ok, msg, _ = svc.create_contact(self.app.conn, self.app.user["id"],
                                        dlg.result["email"], dlg.result["first_name"],
                                        dlg.result["last_name"], dlg.result["status"])
        (info if ok else error)(self, msg)
        self.refresh()

    def edit_contact(self):
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select a contact first.")
            return
        c = next((x for x in svc.list_contacts(self.app.conn, self.app.user["id"], limit=100000)
                  if x["id"] == ids[0]), None)
        if not c:
            return
        dlg = FormDialog(self, "Edit Contact", [
            ("email", "Email", "text", None), ("first_name", "First name", "text", None),
            ("last_name", "Last name", "text", None),
            ("status", "Status", "combo", ["subscribed", "unsubscribed", "bounced", "blocked"])],
            c, self.app.pal)
        if not dlg.result:
            return
        ok, msg = svc.update_contact(self.app.conn, self.app.user["id"], c["id"],
                                     email=dlg.result["email"],
                                     first_name=dlg.result["first_name"],
                                     last_name=dlg.result["last_name"],
                                     status=dlg.result["status"])
        (info if ok else error)(self, msg)
        self.refresh()

    def delete_selected(self):
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select at least one contact.")
            return
        if not confirm(self, f"Delete {len(ids)} contact(s)?"):
            return
        n = svc.delete_many_contacts(self.app.conn, self.app.user["id"], ids)
        info(self, f"{n} contact(s) deleted.")
        self.refresh()

    def export_csv(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv",
                                            filetypes=[("CSV", "*.csv")])
        if not path:
            return
        n = svc.export_contacts_csv(self.app.conn, self.app.user["id"], path)
        info(self, f"Exported {n} contact(s) to {path}.")

    def import_csv(self):
        path = filedialog.askopenfilename(filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        result = analyze_csv(path, self.app.user["id"], self.app.conn)
        if not result.get("ok"):
            error(self, result["error"])
            return
        lists = svc.list_contact_lists(self.app.conn, self.app.user["id"])
        win = tk.Toplevel(self)
        win.title("CSV Import — Preview")
        ttk.Label(win, text=(
            f"Total rows: {result['total_rows']}   Valid new: {result['valid_count']}   "
            f"Invalid: {result['invalid_count']}   Duplicate in file: {result['duplicate_in_file_count']}   "
            f"Already in contacts: {result['duplicate_in_db_count']}\n"
            "Only the valid new rows will be created. Suppressed emails are imported as unsubscribed."),
            wraplength=600, justify="left").pack(padx=12, pady=10)
        tree = make_tree(win, [("row", "Row"), ("email", "Email"), ("issue", "Issue")],
                         {"email": 280, "issue": 220})
        for r in result["invalid"]:
            tree.insert("", "end", values=(r["row"], r["email"], r["reason"]))
        for r in result["duplicate_in_file"]:
            tree.insert("", "end", values=(r["row"], r["email"], "Duplicate in file"))
        for r in result["duplicate_in_db"]:
            tree.insert("", "end", values=(r["row"], r["email"], "Already in contacts"))
        btns = ttk.Frame(win)
        btns.pack(fill="x", pady=10)
        list_var = tk.StringVar(value="(no list)")
        ttk.Label(btns, text="Add to list:").pack(side="left", padx=4)
        ttk.Combobox(btns, textvariable=list_var, state="readonly",
                     values=["(no list)"] + [f"{l['id']}: {l['name']}" for l in lists],
                     width=30).pack(side="left")
        def commit():
            list_id = None
            if list_var.get() != "(no list)":
                list_id = int(list_var.get().split(":", 1)[0])
            res = commit_rows(self.app.conn, self.app.user["id"],
                              result["valid_rows"], list_id)
            info(win, f"Imported {res['created']} contact(s).")
            win.destroy()
            self.refresh()
        ttk.Button(btns, text="Commit import", style="Accent.TButton", command=commit).pack(side="right", padx=6)
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")


class ContactListsPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="Contact Lists", font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Button(top, text="+ New List", style="Accent.TButton", command=self.new_list).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=6)
        self.tree = make_tree(self, [("id", "ID"), ("name", "Name"), ("members", "Members"),
                                     ("description", "Description")],
                              {"id": 50, "name": 240, "description": 300})
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._show_members())
        btns = ttk.Frame(self)
        btns.pack(fill="x", pady=6)
        for label, fn in [("Edit", self.edit_list), ("Delete", self.delete_list),
                          ("Add members", self.add_members), ("Remove selected member", self.remove_member)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)
        ttk.Label(self, text="Members of selected list", font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(8, 4))
        self.members_tree = make_tree(self, [("id", "ID"), ("email", "Email"), ("name", "Name"),
                                             ("status", "Status")], {"email": 280})

    def refresh(self):
        clear_tree(self.tree)
        for l in svc.list_contact_lists(self.app.conn, self.app.user["id"]):
            self.tree.insert("", "end", values=(l["id"], l["name"], l["member_count"], l.get("description") or ""))
        self._show_members()

    def _selected_list(self):
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select a list first.")
            return None
        return ids[0]

    def _show_members(self):
        clear_tree(self.members_tree)
        ids = selected_ids(self.tree)
        if not ids:
            return
        _, members = svc.list_members(self.app.conn, self.app.user["id"], ids[0])
        for m in members:
            self.members_tree.insert("", "end", values=(m["id"], m["email"],
                                                        f"{m.get('first_name') or ''} {m.get('last_name') or ''}".strip(), m["status"]))

    def new_list(self):
        dlg = FormDialog(self, "New Contact List", [("name", "Name", "text", None),
                                                    ("description", "Description", "text", None)],
                         {}, self.app.pal)
        if dlg.result:
            ok, msg, _ = svc.create_contact_list(self.app.conn, self.app.user["id"],
                                                 dlg.result["name"], dlg.result["description"])
            (info if ok else error)(self, msg)
            self.refresh()

    def edit_list(self):
        lid = self._selected_list()
        if not lid:
            return
        lst = next((x for x in svc.list_contact_lists(self.app.conn, self.app.user["id"]) if x["id"] == lid), None)
        dlg = FormDialog(self, "Edit List", [("name", "Name", "text", None),
                                             ("description", "Description", "text", None)],
                         lst or {}, self.app.pal)
        if dlg.result:
            ok, msg = svc.update_contact_list(self.app.conn, self.app.user["id"], lid,
                                              dlg.result["name"], dlg.result["description"])
            (info if ok else error)(self, msg)
            self.refresh()

    def delete_list(self):
        lid = self._selected_list()
        if not lid:
            return
        if confirm(self, "Delete this list? (Contacts themselves are kept.)"):
            svc.delete_contact_list(self.app.conn, self.app.user["id"], lid)
            self.refresh()

    def add_members(self):
        lid = self._selected_list()
        if not lid:
            return
        contacts = svc.list_contacts(self.app.conn, self.app.user["id"], limit=100000)
        win = tk.Toplevel(self)
        win.title("Add members — pick contacts (Ctrl+click for several)")
        tree = make_tree(win, [("id", "ID"), ("email", "Email"), ("status", "Status")], {"email": 300})
        for c in contacts:
            tree.insert("", "end", values=(c["id"], c["email"], c["status"]))
        def commit():
            ids = selected_ids(tree)
            ok, msg, _n = svc.add_members(self.app.conn, self.app.user["id"], lid, ids)
            (info if ok else error)(win, msg)
            win.destroy()
            self.refresh()
        ttk.Button(win, text="Add selected", style="Accent.TButton", command=commit).pack(pady=8)

    def remove_member(self):
        lid = self._selected_list()
        if not lid:
            return
        ids = selected_ids(self.members_tree)
        if not ids:
            warn(self, "Select a member in the members table.")
            return
        svc.remove_member(self.app.conn, self.app.user["id"], lid, ids[0])
        self.refresh()


class TemplatesPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="Email Templates", font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Button(top, text="+ New Template", style="Accent.TButton", command=self.new_template).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=6)
        self.tree = make_tree(self, [("id", "ID"), ("name", "Name"), ("subject", "Subject")],
                              {"id": 50, "name": 240, "subject": 320})
        btns = ttk.Frame(self)
        btns.pack(fill="x", pady=6)
        for label, fn in [("Edit", self.edit_template), ("Duplicate", self.duplicate),
                          ("Preview personalisation", self.preview), ("Delete", self.delete_template)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)

    def refresh(self):
        clear_tree(self.tree)
        for t in svc.list_templates(self.app.conn, self.app.user["id"]):
            self.tree.insert("", "end", values=(t["id"], t["name"], t.get("subject") or ""))

    def _selected(self):
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select a template first.")
            return None
        return next((x for x in svc.list_templates(self.app.conn, self.app.user["id"])
                     if x["id"] == ids[0]), None)

    def _fields(self, initial=None):
        dlg = FormDialog(self, "Template", [
            ("name", "Name", "text", None), ("subject", "Subject", "text", None),
            ("html_body", "HTML body ({{first_name}} {{last_name}} {{email}} {{var1}}…)", "multiline", None),
            ("plain_text_body", "Plain-text body", "multiline", None)],
            initial or {}, self.app.pal)
        return dlg.result

    def new_template(self):
        r = self._fields()
        if r:
            ok, msg, _ = svc.create_template(self.app.conn, self.app.user["id"],
                                             r["name"], r["subject"], r["html_body"], r["plain_text_body"])
            (info if ok else error)(self, msg)
            self.refresh()

    def edit_template(self):
        t = self._selected()
        if not t:
            return
        r = self._fields(t)
        if r:
            ok, msg = svc.update_template(self.app.conn, self.app.user["id"], t["id"],
                                          r["name"], r["subject"], r["html_body"], r["plain_text_body"])
            (info if ok else error)(self, msg)
            self.refresh()

    def duplicate(self):
        t = self._selected()
        if not t:
            return
        ok, msg, _ = svc.duplicate_template(self.app.conn, self.app.user["id"], t["id"])
        (info if ok else error)(self, msg)
        self.refresh()

    def delete_template(self):
        t = self._selected()
        if not t:
            return
        if confirm(self, f"Delete template '{t['name']}'?"):
            svc.delete_template(self.app.conn, self.app.user["id"], t["id"])
            self.refresh()

    def preview(self):
        t = self._selected()
        if not t:
            return
        sample = {"first_name": "Ali", "last_name": "Khan", "email": "ali@example.com",
                  "var1": "VIP", "name": "Ali Khan"}
        win = tk.Toplevel(self)
        win.title(f"Preview — {t['name']}")
        ttk.Label(win, text=f"Subject: {render(t.get('subject'), sample)}",
                  wraplength=600).pack(padx=12, pady=8, anchor="w")
        txt = tk.Text(win, width=80, height=20, wrap="word")
        txt.pack(padx=12, pady=8, fill="both", expand=True)
        txt.insert("1.0", render(t.get("html_body"), sample))
        txt.config(state="disabled")
