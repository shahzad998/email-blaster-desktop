"""Contacts, Contact Lists, Templates pages (sidebar: Audience, Content)."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk

from .. import services as svc
from ..csv_import import (analyze_file, commit_rows, custom_vars_text,
                          parse_custom_vars_text)
from ..personalization import render
from .helpers import (FormDialog, clear_tree, confirm, error, info, make_tree,
                      open_rendered_html_preview, selected_ids, warn)


class ContactsPage(ttk.Frame):
    """Web: contacts.php + contacts.js — search/status/list filters,
    25/page pagination, bulk Add-to-list / Delete, Add Contact modal
    (list picker + create-new-list + custom variables), CSV import wizard."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.page = 1
        self.per_page = 25
        self.list_filter_id = None
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="Contacts", font=("Segoe UI", 16, "bold")).pack(side="left")
        self.search_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.search_var, width=28).pack(side="left", padx=8)
        ttk.Button(top, text="Search", command=self._search).pack(side="left")
        self.status_var = tk.StringVar(value="")
        status_combo = ttk.Combobox(top, textvariable=self.status_var, state="readonly",
                     values=["", "subscribed", "unsubscribed", "bounced", "blocked"],
                     width=14)
        status_combo.pack(side="left", padx=6)
        status_combo.bind("<<ComboboxSelected>>", lambda _e: self._search())
        for label, fn in [("Import CSV / Excel", self.import_csv), ("Export CSV / Excel", self.export_csv),
                          ("Delete selected", self.delete_selected), ("+ Add", self.add_contact)]:
            ttk.Button(top, text=label, command=fn).pack(side="right", padx=2)
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="List:").pack(side="left")
        self.list_filter_var = tk.StringVar(value="All contacts")
        self.list_filter_combo = ttk.Combobox(bar, textvariable=self.list_filter_var,
                                              state="readonly", width=30)
        self.list_filter_combo.pack(side="left", padx=6)
        self.list_filter_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_list_filter())
        ttk.Button(bar, text="Add selected to list…", command=self.add_selected_to_list).pack(side="left", padx=4)
        self.page_label = ttk.Label(bar, text="")
        self.page_label.pack(side="right")
        ttk.Button(bar, text="Next ›", command=self._next_page).pack(side="right", padx=2)
        ttk.Button(bar, text="‹ Prev", command=self._prev_page).pack(side="right", padx=2)
        self.count_label = ttk.Label(self, text="")
        self.count_label.pack(anchor="w", pady=(0, 4))
        # Edit button BEFORE the tree (side bottom): a tree packed with
        # expand=True collapses anything packed after it to 1 px.
        ttk.Button(self, text="Edit selected (double-click also works)", command=self.edit_contact).pack(side="bottom", anchor="e", pady=6)
        self.tree = make_tree(self, [("id", "ID"), ("email", "Email"), ("first", "First name"),
                                     ("last", "Last name"), ("status", "Status")],
                              {"id": 50, "email": 280})
        self.tree.bind("<Double-1>", lambda _e: self.edit_contact())
        self._preview = None

    # == list filter / pagination (web: ?list_id / ?list_name, 25/page) ==
    def set_list_filter(self, list_id):
        self.list_filter_id = list_id
        self.page = 1
        self.refresh()

    def _list_options(self):
        return ["All contacts"] + [f"{l['id']}: {l['name']}"
                                   for l in svc.list_contact_lists(self.app.conn, self.app.user["id"])]

    def _on_list_filter(self):
        value = self.list_filter_var.get()
        self.list_filter_id = None
        if value != "All contacts":
            self.list_filter_id = int(value.split(":", 1)[0])
        self.page = 1
        self.refresh()

    def _search(self):
        self.page = 1
        self.refresh()

    def _prev_page(self):
        if self.page > 1:
            self.page -= 1
            self.refresh()

    def _next_page(self):
        self.page += 1
        self.refresh()

    def refresh(self):
        self.list_filter_combo["values"] = self._list_options()
        if self.list_filter_id:
            match = [o for o in self._list_options()
                     if o.startswith(f"{self.list_filter_id}:")]
            self.list_filter_var.set(match[0] if match else "All contacts")
            if not match:
                self.list_filter_id = None
        else:
            self.list_filter_var.set("All contacts")
        total = svc.count_contacts(self.app.conn, self.app.user["id"],
                                   self.search_var.get().strip(),
                                   self.status_var.get(), self.list_filter_id)
        pages = max(1, (total + self.per_page - 1) // self.per_page)
        if self.page > pages:
            self.page = pages
        clear_tree(self.tree)
        rows = svc.list_contacts(self.app.conn, self.app.user["id"],
                                 self.search_var.get().strip(),
                                 self.status_var.get(), limit=self.per_page,
                                 offset=(self.page - 1) * self.per_page,
                                 list_id=self.list_filter_id)
        self.count_label.config(text=f"{total} contact(s) in your account.")
        self.page_label.config(text=f"Page {self.page} of {pages}")
        if not rows:
            self.tree.insert("", "end", values=("", "No contacts yet.", "", "", ""))
            return
        for c in rows:
            self.tree.insert("", "end", values=(c["id"], c["email"], c.get("first_name") or "",
                                                c.get("last_name") or "", c["status"]))

    def _list_combo_options(self, current_id=None):
        """(no list) + existing lists + create-new entry, web Add-Contact
        modal order. Returns (options, initial_value)."""
        lists = svc.list_contact_lists(self.app.conn, self.app.user["id"])
        options = ["(no list)"] + [f"{l['id']}: {l['name']}" for l in lists] + ["+ Create new list…"]
        initial = "(no list)"
        if current_id:
            match = [o for o in options if o.startswith(f"{current_id}:")]
            if match:
                initial = match[0]
        return options, initial

    def _resolve_list_choice(self, choice, new_name):
        """Returns (list_id, new_list_name, error_message)."""
        if choice == "+ Create new list…":
            if not (new_name or "").strip():
                return None, None, "Enter a name for the new list."
            return None, new_name.strip(), None
        if choice and choice != "(no list)":
            return int(choice.split(":", 1)[0]), None, None
        return None, None, None

    def add_contact(self):
        lists, initial_list = self._list_combo_options(self.list_filter_id)
        fields = [("email", "Email", "text", None),
                  ("first_name", "First name", "text", None),
                  ("last_name", "Last name", "text", None),
                  ("list", "Add to list (optional)", "combo", lists),
                  ("new_list_name", "New list name (only if '+ Create new list…' chosen)", "text", None),
                  ("custom_vars", "Custom variables (one per line: name=value, e.g. email_body=Hi Sara, 50% off today — use as {{email_body}})", "multiline", None)]
        dlg = FormDialog(self, "Add Contact", fields,
                         {"list": initial_list}, self.app.pal)
        if not dlg.result:
            return
        list_id, new_list_name, err = self._resolve_list_choice(
            dlg.result["list"], dlg.result["new_list_name"])
        if err:
            error(self, err)
            return
        custom = parse_custom_vars_text(dlg.result["custom_vars"])
        ok, msg, _ = svc.create_contact(self.app.conn, self.app.user["id"],
                                        dlg.result["email"], dlg.result["first_name"],
                                        dlg.result["last_name"],
                                        custom_data=custom or None,
                                        list_id=list_id, new_list_name=new_list_name)
        (info if ok else error)(self, msg)
        self.refresh()

    def add_selected_to_list(self):
        """Web bulk bar: selected contacts -> Add to list… -> Add."""
        ids = selected_ids(self.tree)
        if not ids:
            warn(self, "Select at least one contact (Ctrl+click for several).")
            return
        lists = svc.list_contact_lists(self.app.conn, self.app.user["id"])
        if not lists:
            warn(self, "Create a contact list first.")
            return
        dlg = FormDialog(self, f"Add {len(ids)} contact(s) to list", [
            ("list", "List", "combo", [f"{l['id']}: {l['name']}" for l in lists])],
            {}, self.app.pal)
        if not dlg.result:
            return
        list_id = int(dlg.result["list"].split(":", 1)[0])
        ok, msg, _n = svc.add_members(self.app.conn, self.app.user["id"], list_id, ids)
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
            warn(self, "Contact not found. Refresh and try again.")
            return
        # Web: email is shown disabled in the edit form — it cannot change.
        dlg = FormDialog(self, f"Edit Contact — {c['email']}", [
            ("first_name", "First name", "text", None),
            ("last_name", "Last name", "text", None),
            ("status", "Status", "combo", ["subscribed", "unsubscribed", "bounced", "blocked"]),
            ("custom_vars", "Custom variables (one per line: name=value, e.g. email_body=Hi Sara, 50% off today — use as {{email_body}})", "multiline", None)],
            {**c, "custom_vars": custom_vars_text(c.get("custom_data"))}, self.app.pal)
        if not dlg.result:
            return
        ok, msg = svc.update_contact(self.app.conn, self.app.user["id"], c["id"],
                                     first_name=dlg.result["first_name"],
                                     last_name=dlg.result["last_name"],
                                     status=dlg.result["status"],
                                     custom_data=parse_custom_vars_text(dlg.result["custom_vars"]) or None)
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
                                            filetypes=[("CSV", "*.csv"),
                                                       ("Excel", "*.xlsx")])
        if not path:
            return
        n = svc.export_contacts(self.app.conn, self.app.user["id"], path)
        info(self, f"Exported {n} contact(s) to {path}.")

    def import_csv(self):
        path = filedialog.askopenfilename(
            filetypes=[("CSV and Excel files", "*.csv *.xlsx"),
                       ("CSV files", "*.csv"), ("Excel files", "*.xlsx")])
        if not path:
            return
        result = analyze_file(path, self.app.user["id"], self.app.conn)
        if not result.get("ok"):
            error(self, result["error"])
            return
        lists = svc.list_contact_lists(self.app.conn, self.app.user["id"])
        win = tk.Toplevel(self)
        win.title("Import — Preview")
        ttk.Label(win, text=(
            f"Total rows: {result['total_rows']}   Valid new: {result['valid_count']}   "
            f"Will import as unsubscribed: {result.get('suppressed_count', 0)}   "
            f"Invalid: {result['invalid_count']}   Duplicate in file: {result['duplicate_in_file_count']}   "
            f"Already in contacts: {result['duplicate_in_db_count']}\n"
            "Only the valid new rows will be created. Suppressed emails are imported as unsubscribed."),
            wraplength=600, justify="left").pack(padx=12, pady=10)
        keys = result.get("custom_keys") or []
        if keys:
            ttk.Label(win, text="Variables found in this file: " +
                      ", ".join("{{" + k + "}}" for k in keys) +
                      ". An email_body value becomes that contact's own mail body.",
                      wraplength=600, justify="left").pack(padx=12, pady=(0, 6))
        sample = result.get("sample_valid") or []
        if sample:
            ttk.Label(win, text="Sample of valid rows (first 10): " +
                      ", ".join(r["email"] for r in sample),
                      wraplength=600, justify="left").pack(padx=12, pady=(0, 6))
        # Button bar + ignore checkbox BEFORE the tree (side bottom):
        # a tree packed with expand=True collapses anything packed
        # after it to 1 px (see make_tree). Visual order stays the
        # same — tree on top, buttons, then the checkbox at the bottom.
        ignore_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(win, text="Ignore contacts that already exist instead of adding them to the selected list",
                        variable=ignore_var).pack(side="bottom", anchor="w", padx=12)
        btns = ttk.Frame(win)
        btns.pack(side="bottom", fill="x", pady=10)
        tree = make_tree(win, [("row", "Row"), ("email", "Email"), ("issue", "Issue")],
                         {"email": 280, "issue": 220})
        for r in result["invalid"]:
            tree.insert("", "end", values=(r["row"], r["email"], r["reason"]))
        for r in result["duplicate_in_file"]:
            tree.insert("", "end", values=(r["row"], r["email"], "Duplicate in file"))
        for r in result["duplicate_in_db"]:
            tree.insert("", "end", values=(r["row"], r["email"], "Already in contacts"))
        # The controls below the table are created here, inside btns,
        # in the same order as before (btns itself was packed above).
        list_var = tk.StringVar(value="(no list)")
        ttk.Label(btns, text="Add to list:").pack(side="left", padx=4)
        ttk.Combobox(btns, textvariable=list_var, state="readonly",
                     values=["(no list)"] + [f"{l['id']}: {l['name']}" for l in lists]
                            + ["+ Create new list…"],
                     width=30).pack(side="left")
        new_list_var = tk.StringVar()
        new_list_entry = ttk.Entry(btns, textvariable=new_list_var, width=20)
        new_list_entry.pack(side="left", padx=4)
        new_list_entry.insert(0, "New list name…")

        def commit():
            list_id, new_list_name, err = self._resolve_list_choice(
                list_var.get(), new_list_var.get().strip()
                if new_list_var.get() != "New list name…" else "")
            if err:
                error(win, err)
                return
            if new_list_name:
                ok, msg, list_id = svc.create_contact_list(
                    self.app.conn, self.app.user["id"], new_list_name)
                if not ok:
                    error(win, msg)
                    return
            existing_ids = [r["contact_id"] for r in result["duplicate_in_db"]
                            if r.get("contact_id")]
            res = commit_rows(self.app.conn, self.app.user["id"],
                              result["valid_rows"], list_id,
                              existing_ids=existing_ids,
                              ignore_existing=ignore_var.get(),
                              source="xlsx_import" if path.lower().endswith(".xlsx")
                              else "csv_import")
            msg = f"Imported {res['created']} contact(s)."
            if res.get("added_existing_to_list"):
                msg += f" {res['added_existing_to_list']} existing contact(s) added to the selected list."
            info(win, msg)
            win.destroy()
            self.refresh()
        ttk.Button(btns, text="Commit import", style="Accent.TButton", command=commit).pack(side="right", padx=6)
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")

        def download_errors():
            """Web contacts.js offers an import-errors.csv download of
            the preview's invalid/duplicate rows."""
            import csv
            path = filedialog.asksaveasfilename(defaultextension=".csv",
                                                initialfile="import-errors.csv",
                                                filetypes=[("CSV", "*.csv")])
            if not path:
                return
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["row", "email", "issue"])
                for r in result["invalid"]:
                    w.writerow([r["row"], r["email"], r["reason"]])
                for r in result["duplicate_in_file"]:
                    w.writerow([r["row"], r["email"], "Duplicate in file"])
                for r in result["duplicate_in_db"]:
                    w.writerow([r["row"], r["email"], "Already in contacts"])
            info(win, f"Error report saved to {path}.")
        ttk.Button(btns, text="Download error report (.csv)",
                   command=download_errors).pack(side="left", padx=4)


class ContactListsPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 8))
        ttk.Label(top, text="Contact Lists", font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Button(top, text="+ New List", style="Accent.TButton", command=self.new_list).pack(side="right")
        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right", padx=6)
        # Two expanding tables share the page: each lives in its own
        # frame so the first tree cannot collapse the buttons or the
        # members table to 1 px (see make_tree). Inside the upper frame
        # the buttons are packed (side bottom) BEFORE the tree.
        upper = ttk.Frame(self)
        upper.pack(fill="both", expand=True)
        btns = ttk.Frame(upper)
        btns.pack(side="bottom", fill="x", pady=6)
        for label, fn in [("Edit", self.edit_list), ("Delete", self.delete_list),
                          ("Add members", self.add_members), ("Remove selected member", self.remove_member),
                          ("View in Contacts", self.view_in_contacts)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)
        self.tree = make_tree(upper, [("id", "ID"), ("name", "Name"), ("members", "Members"),
                                     ("description", "Description")],
                              {"id": 50, "name": 240, "description": 300})
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._show_members())
        # Web: clicking a list name opens Contacts filtered to that list.
        self.tree.bind("<Double-1>", lambda _e: self.view_in_contacts())
        lower = ttk.Frame(self)
        lower.pack(fill="both", expand=True)
        ttk.Label(lower, text="Members of selected list", font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(8, 4))
        self.members_tree = make_tree(lower, [("id", "ID"), ("email", "Email"), ("name", "Name"),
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

    def view_in_contacts(self):
        lid = self._selected_list()
        if not lid:
            return
        self.app.show_page("contacts", contact_list_id=lid)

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
            if svc.delete_contact_list(self.app.conn, self.app.user["id"], lid):
                info(self, "List deleted.")
            else:
                error(self, "List not found.")
            self.refresh()

    def add_members(self):
        lid = self._selected_list()
        if not lid:
            return
        contacts = svc.list_contacts(self.app.conn, self.app.user["id"], limit=100000)
        win = tk.Toplevel(self)
        win.title("Add members — pick contacts (Ctrl+click for several)")
        # "Add selected" BEFORE the tree (side bottom) — see make_tree.
        def commit():
            ids = selected_ids(tree)
            ok, msg, _n = svc.add_members(self.app.conn, self.app.user["id"], lid, ids)
            (info if ok else error)(win, msg)
            win.destroy()
            self.refresh()
        ttk.Button(win, text="Add selected", style="Accent.TButton", command=commit).pack(side="bottom", pady=8)
        tree = make_tree(win, [("id", "ID"), ("email", "Email"), ("status", "Status")], {"email": 300})
        for c in contacts:
            tree.insert("", "end", values=(c["id"], c["email"], c["status"]))

    def remove_member(self):
        lid = self._selected_list()
        if not lid:
            return
        ids = selected_ids(self.members_tree)
        if not ids:
            warn(self, "Select a member in the members table.")
            return
        if svc.remove_member(self.app.conn, self.app.user["id"], lid, ids[0]):
            info(self, "Member removed from the list.")
        else:
            error(self, "Member not found in this list.")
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
        # Buttons BEFORE the tree (side bottom) — see ContactsPage.
        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", pady=6)
        for label, fn in [("Edit", self.edit_template), ("Duplicate", self.duplicate),
                          ("Preview personalisation", self.preview), ("Delete", self.delete_template)]:
            ttk.Button(btns, text=label, command=fn).pack(side="left", padx=2)
        self.tree = make_tree(self, [("id", "ID"), ("name", "Name"), ("subject", "Subject")],
                              {"id": 50, "name": 240, "subject": 320})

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
        known = svc.known_variables(self.app.conn, self.app.user["id"])
        shown = known[:8]
        tokens = " ".join("{{" + k + "}}" for k in
                          ["first_name", "last_name", "email"] + shown)
        if len(known) > 8:
            tokens += " …"
        dlg = FormDialog(self, "Template", [
            ("name", "Name", "text", None), ("subject", "Subject", "text", None),
            ("html_body", f"HTML body (variables: {tokens})", "multiline", None),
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
            if svc.delete_template(self.app.conn, self.app.user["id"], t["id"]):
                info(self, f"Template '{t['name']}' deleted.")
            else:
                error(self, "Template not found.")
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
        ttk.Label(win, text="Below is the personalised HTML source. For the rendered "
                            "view (web's iframe Live Preview), use the button below — "
                            "it opens the HTML in your browser.",
                  wraplength=600).pack(padx=12, anchor="w")
        ttk.Button(win, text="Open rendered HTML preview in browser",
                   style="Accent.TButton",
                   command=lambda: open_rendered_html_preview(
                       win, t["name"], render(t.get("html_body"), sample))).pack(
                           padx=12, pady=(8, 0), anchor="w")
        txt = tk.Text(win, width=80, height=20, wrap="word")
        txt.pack(padx=12, pady=8, fill="both", expand=True)
        txt.insert("1.0", render(t.get("html_body"), sample))
        txt.config(state="disabled")
