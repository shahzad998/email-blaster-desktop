"""Shared tkinter helpers: styled widgets, dialogs, treeviews."""
from __future__ import annotations

import tempfile
import tkinter as tk
import uuid
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk


def open_rendered_html_preview(parent, title, html):
    """Web equivalent of the sandboxed iframe Live Preview (templates.js /
    campaigns.js set an iframe's srcdoc to the HTML body).

    Tkinter cannot render HTML, and the stdlib has no HTML renderer, so the
    personalised HTML is written to a temp .html file and opened in the
    user's default browser, which renders it exactly as an email client
    would. The file lives in the OS temp dir and is harmless to leave there.
    """
    if not (html or "").strip():
        warn(parent, "Nothing to preview — the HTML body is empty.")
        return False
    path = Path(tempfile.gettempdir()) / f"mailerpro-preview-{uuid.uuid4().hex[:12]}.html"
    try:
        path.write_text(html, encoding="utf-8")
        webbrowser.open_new_tab(path.as_uri())
    except Exception as exc:  # noqa: BLE001 - show the real reason to the user
        error(parent, f"Could not open the HTML preview in your browser: {exc}")
        return False
    return True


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
                 bordercolor=pal["border"], borderwidth=0, relief="flat",
                 font=("Segoe UI", 10), padding=(9, 5))
    st.map("TButton", background=[("active", pal["border"])])
    st.configure("Sidebar.TButton", background="#f8f8fb", foreground=pal["text2"],
                 borderwidth=0, anchor="w", font=("Segoe UI", 10), padding=(12, 9))
    st.map("Sidebar.TButton", background=[("active", "#efedfa")],
           foreground=[("active", pal["accent"])])
    st.configure("SidebarActive.TButton", background="#f8f8fb",
                 foreground=pal["accent"],
                 borderwidth=0, anchor="w", font=("Segoe UI", 10, "bold"), padding=(12, 9))
    st.map("SidebarActive.TButton", background=[("active", "#efedfa")])
    st.configure("Accent.TButton", background=pal["accent"],
                 foreground=pal["accent_fg"], borderwidth=0, relief="flat",
                 font=("Segoe UI", 10, "bold"), padding=(10, 5))
    st.configure("Auth.TEntry", fieldbackground="#f2f5f8", foreground=pal["text"],
                 bordercolor="#e4e9ef", borderwidth=0, relief="flat",
                 padding=(12, 9))
    st.configure("AuthSubmit.TButton", background="#191a20", foreground="#ffffff",
                 borderwidth=0, relief="flat", font=("Segoe UI", 10, "bold"),
                 padding=(12, 10))
    st.map("AuthSubmit.TButton", background=[("active", "#34363d")])
    for name, color, hover in [
            ("ActionPurple", "#6547d5", "#5035bd"),
            ("ActionBlue", "#3478c8", "#2864ad"),
            ("ActionTeal", "#13877d", "#0c7068"),
            ("ActionGreen", "#238451", "#176d40"),
            ("ActionOrange", "#c57a20", "#a96316"),
            ("ActionRed", "#ca4b4b", "#ad3939"),
            ("ActionGray", "#606b7a", "#4d5867")]:
        style = f"{name}.TButton"
        st.configure(style, background=color, foreground="#ffffff", borderwidth=0,
                     relief="flat", font=("Segoe UI", 9, "bold"), padding=(8, 4))
        st.map(style, background=[("active", hover)])
    st.configure("TEntry", fieldbackground=pal["input"], foreground=pal["text"],
                 bordercolor=pal["border"])
    st.configure("Settings.TEntry", fieldbackground=pal["input"],
                 foreground=pal["text"], bordercolor=pal["border"],
                 padding=(10, 7))
    st.configure("TCombobox", fieldbackground=pal["input"], foreground=pal["text"])
    st.configure("Treeview", background=pal["panel"], foreground=pal["text"],
                 fieldbackground=pal["input"], bordercolor=pal["border"],
                 rowheight=32, font=("Segoe UI", 10))
    st.configure("Treeview.Heading", background=pal["panel_alt"],
                 foreground=pal["text2"], font=("Segoe UI", 9, "bold"), padding=(8, 8))
    st.map("Treeview", background=[("selected", pal["accent"])],
           foreground=[("selected", pal["accent_fg"])])
    # Modern scrollbars, everywhere (every table via make_tree, every
    # long form via FormDialog): wide enough to grab, flat thumb with
    # no arrow buttons or grip lines, light track. The clam default is
    # a thin bar with arrows at both ends, which looks dated and is
    # hard to hit. Hover darkens the thumb; pressing it uses accent.
    # The arrows are removed from the layout itself; in clam the bar's
    # rendered width follows arrowsize, so width and arrowsize are
    # both 18 to get an 18 px bar.
    st.layout("Vertical.TScrollbar",
              [("Vertical.Scrollbar.trough", {"children":
                [("Vertical.Scrollbar.thumb", {"expand": "1",
                                               "sticky": "ns"})],
                "sticky": "ns"})])
    st.layout("Horizontal.TScrollbar",
              [("Horizontal.Scrollbar.trough", {"children":
                [("Horizontal.Scrollbar.thumb", {"expand": "1",
                                                 "sticky": "we"})],
                "sticky": "we"})])
    st.configure("TScrollbar", width=18, arrowsize=18, gripcount=0,
                 borderwidth=0, troughcolor=pal["bg"],
                 background="#c3c9d6", lightcolor=pal["bg"],
                 darkcolor=pal["bg"], bordercolor=pal["bg"])
    st.map("TScrollbar", background=[("pressed", pal["accent"]),
                                     ("active", "#9aa3b5")])
    st.configure("Modern.Horizontal.TProgressbar", background=pal["accent"],
                 troughcolor=pal["panel_alt"], bordercolor=pal["panel_alt"],
                 lightcolor=pal["accent"], darkcolor=pal["accent"], thickness=7)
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


def _auto_scrollbar(sbar, widget, pack_opts):
    """Scroll callback that also hides the scrollbar when the widget's
    content fits, and shows it again when it doesn't. Re-showing packs
    BEFORE the widget, so the bar can never collapse to 1 px (the
    packer gives an expand widget packed before it all the space)."""
    def _on_scroll(first, last):
        sbar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            sbar.pack_forget()
        elif not sbar.winfo_ismapped():
            sbar.pack(before=widget, **pack_opts)
    return _on_scroll


def make_tree(parent, columns, widths=None):
    """Treeview with vertical + horizontal scrollbars.

    Pack order matters: the scrollbars are packed BEFORE the tree, and
    any button bar the page wants below the table must be packed (with
    side="bottom") BEFORE make_tree is called — a tree packed with
    expand=True takes all remaining space and anything packed after it
    collapses to 1 px (this hid every Edit/Delete button row and the
    whole campaign workspace until 2026-12-02).

    Either scrollbar hides itself when its content fits (no scroll
    needed) and comes back the moment it overflows — a table that fits
    on screen shows no scrollbar at all."""
    tree = ttk.Treeview(parent, columns=[c[0] for c in columns],
                        show="headings", selectmode="extended")
    for key, label in columns:
        tree.heading(key, text=label)
        tree.column(key, width=(widths or {}).get(key, 140), anchor="w")
    hs = ttk.Scrollbar(parent, orient="horizontal", command=tree.xview)
    hs.pack(side="bottom", fill="x")
    tree.configure(xscrollcommand=_auto_scrollbar(
        hs, tree, {"side": "bottom", "fill": "x"}))
    vs = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
    vs.pack(side="right", fill="y")
    tree.configure(yscrollcommand=_auto_scrollbar(
        vs, tree, {"side": "right", "fill": "y"}))
    tree.pack(side="left", fill="both", expand=True)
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
        self.resizable(True, True)
        self.result = None
        self.vars = {}
        initial = initial or {}
        pal = pal or {}
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=16, pady=(16, 8))
        canvas = tk.Canvas(body, highlightthickness=0, bg=pal.get("panel", "#fff"))
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=_auto_scrollbar(
            scrollbar, canvas, {"side": "right", "fill": "y"}))
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        frame = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=frame, anchor="nw")
        labels = []
        frame.bind("<Configure>", lambda _e: canvas.configure(
            scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: self._resize_form(
            canvas, window, labels, e.width))
        for key, label, kind, options in fields:
            label_widget = ttk.Label(frame, text=label)
            label_widget.pack(anchor="w", pady=(8, 2))
            labels.append(label_widget)
            if kind == "multiline":
                var = tk.StringVar(value=str(initial.get(key) or ""))
                self.vars[key] = var
                w = tk.Text(frame, height=8, width=1, wrap="word",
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
                             state="readonly", width=1).pack(fill="x")
            elif kind == "check":
                var = tk.BooleanVar(value=bool(initial.get(key)))
                self.vars[key] = var
                ttk.Checkbutton(frame, text=label, variable=var).pack(anchor="w")
            else:
                var = tk.StringVar(value=str(initial.get(key) or ""))
                self.vars[key] = var
                show = "*" if kind == "password" else ""
                ttk.Entry(frame, textvariable=var, show=show, width=1).pack(fill="x")
        footer = ttk.Frame(self, padding=(16, 8, 16, 12))
        footer.pack(fill="x", side="bottom")
        ttk.Button(footer, text="Save", style="Accent.TButton",
                   command=self._save).pack(side="right", padx=(6, 0))
        ttk.Button(footer, text="Cancel", command=self.destroy).pack(side="right")
        canvas.bind("<MouseWheel>", lambda event: self._scroll(canvas, event))
        self._bind_scroll(canvas, frame)
        self.update_idletasks()
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        width = min(max(frame.winfo_reqwidth() + 52, 640), screen_width - 64)
        height = min(max(frame.winfo_reqheight() + footer.winfo_reqheight() + 40, 360),
                     screen_height - 100)
        x = max(24, min(parent.winfo_rootx() + (parent.winfo_width() - width) // 2,
                        screen_width - width - 24))
        y = max(24, min(parent.winfo_rooty() + (parent.winfo_height() - height) // 2,
                        screen_height - height - 24))
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.transient(parent)
        self.grab_set()
        self.wait_window(self)

    def _resize_form(self, canvas, window, labels, width):
        canvas.itemconfigure(window, width=width)
        wrap = max(width - 12, 180)
        for label in labels:
            label.configure(wraplength=wrap)

    def _bind_scroll(self, canvas, widget):
        widget.bind("<MouseWheel>", lambda event: self._scroll(canvas, event))
        for child in widget.winfo_children():
            self._bind_scroll(canvas, child)

    def _scroll(self, canvas, event):
        canvas.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def _save(self):
        out = {}
        for key, var in self.vars.items():
            if key.endswith("__widget"):
                # Text widget holds the real multiline value. "__widget" is
                # 8 chars — the old code sliced 9 and wrote the value to a
                # truncated key (e.g. "html_bod"), leaving "html_body" as
                # the empty StringVar placeholder, so every save failed
                # validation with "HTML body is required" even though the
                # user had typed it. Web just reads the textarea value.
                out[key[: -len("__widget")]] = var.get("1.0", "end-1c")
            elif f"{key}__widget" in self.vars:
                continue  # placeholder StringVar for a multiline field
            elif isinstance(var, tk.BooleanVar):
                out[key] = var.get()
            else:
                out[key] = var.get()
        self.result = out
        self.destroy()
