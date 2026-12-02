"""Shared tkinter helpers: styled widgets, dialogs, treeviews."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk


def style_for(root, pal: dict):
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except tk.TclError:
        pass
    st.configure("TFrame", background=pal["panel"])
    st.configure("TLabel", background=pal["panel"], foreground=pal["text"],
                 font=("Segoe UI", 10))
    st.configure("TLabelFrame", background=pal["panel"], foreground=pal["text2"])
    st.configure("TButton", background=pal["panel_alt"], foreground=pal["text"],
                 bordercolor=pal["border"], font=("Segoe UI", 10), padding=6)
    st.map("TButton", background=[("active", pal["border"])])
    st.configure("Accent.TButton", background=pal["accent"],
                 foreground=pal["accent_fg"], font=("Segoe UI", 10, "bold"))
    st.configure("TEntry", fieldbackground=pal["input"], foreground=pal["text"],
                 bordercolor=pal["border"])
    st.configure("TCombobox", fieldbackground=pal["input"], foreground=pal["text"])
    st.configure("Treeview", background=pal["input"], foreground=pal["text"],
                 fieldbackground=pal["input"], bordercolor=pal["border"],
                 rowheight=26, font=("Segoe UI", 10))
    st.configure("Treeview.Heading", background=pal["panel_alt"],
                 foreground=pal["text"], font=("Segoe UI", 10, "bold"))
    st.map("Treeview", background=[("selected", pal["accent"])],
           foreground=[("selected", pal["accent_fg"])])
    st.configure("TNotebook", background=pal["bg"], borderwidth=0)
    st.configure("TNotebook.Tab", background=pal["panel_alt"],
                 foreground=pal["text2"], padding=(12, 6))
    st.map("TNotebook.Tab", background=[("selected", pal["panel"])],
           foreground=[("selected", pal["accent"])])
    return st


def info(parent, msg, title="MailerPro"):
    messagebox.showinfo(title, msg, parent=parent)


def warn(parent, msg, title="MailerPro"):
    messagebox.showwarning(title, msg, parent=parent)


def error(parent, msg, title="MailerPro"):
    messagebox.showerror(title, msg, parent=parent)


def confirm(parent, msg, title="Confirm") -> bool:
    return messagebox.askyesno(title, msg, parent=parent)


def make_tree(parent, columns, widths=None):
    tree = ttk.Treeview(parent, columns=[c[0] for c in columns],
                        show="headings", selectmode="extended")
    for key, label in columns:
        tree.heading(key, text=label)
        tree.column(key, width=(widths or {}).get(key, 140), anchor="w")
    vs = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vs.set)
    tree.pack(side="left", fill="both", expand=True)
    vs.pack(side="right", fill="y")
    return tree


def selected_ids(tree) -> list[int]:
    ids = []
    for item in tree.selection():
        vals = tree.item(item, "values")
        try:
            ids.append(int(vals[0]))
        except (ValueError, IndexError):
            pass
    return ids


def clear_tree(tree):
    for item in tree.get_children():
        tree.delete(item)


class FormDialog(tk.Toplevel):
    """Simple modal form: fields = [(key, label, kind, options)].
    kinds: text, password, multiline, combo, int, check."""

    def __init__(self, parent, title, fields, initial=None, pal=None):
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.result = None
        self.vars = {}
        initial = initial or {}
        pal = pal or {}
        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)
        for key, label, kind, options in fields:
            ttk.Label(frame, text=label).pack(anchor="w", pady=(8, 2))
            if kind == "multiline":
                var = tk.StringVar(value=str(initial.get(key) or ""))
                self.vars[key] = var
                w = tk.Text(frame, height=8, width=60, wrap="word",
                            bg=pal.get("input", "#fff"),
                            fg=pal.get("text", "#000"),
                            insertbackground=pal.get("text", "#000"))
                w.insert("1.0", str(initial.get(key) or ""))
                w.pack(fill="x")
                self.vars[key + "__widget"] = w
            elif kind == "combo":
                var = tk.StringVar(value=str(initial.get(key) or (options[0] if options else "")))
                self.vars[key] = var
                ttk.Combobox(frame, textvariable=var, values=list(options or []),
                             state="readonly", width=57).pack(fill="x")
            elif kind == "check":
                var = tk.BooleanVar(value=bool(initial.get(key)))
                self.vars[key] = var
                ttk.Checkbutton(frame, text=label, variable=var).pack(anchor="w")
            else:
                var = tk.StringVar(value=str(initial.get(key) or ""))
                self.vars[key] = var
                show = "*" if kind == "password" else ""
                ttk.Entry(frame, textvariable=var, show=show, width=60).pack(fill="x")
        btns = ttk.Frame(frame)
        btns.pack(fill="x", pady=(16, 0))
        ttk.Button(btns, text="Save", style="Accent.TButton",
                   command=self._save).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        self.transient(parent)
        self.grab_set()
        self.wait_window(self)

    def _save(self):
        out = {}
        for key, var in self.vars.items():
            if key.endswith("__widget"):
                out[key[:-9]] = var.get("1.0", "end-1c")
            elif isinstance(var, tk.BooleanVar):
                out[key] = var.get()
            else:
                out[key] = var.get()
        self.result = out
        self.destroy()
