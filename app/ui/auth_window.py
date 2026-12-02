"""Login / register window (web: login.php / register.php)."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .. import auth
from ..config import load_settings
from .app import App
from .helpers import error, info, style_for
from .theme import palette


def run_login(root, conn):
    pal = palette("light")
    style_for(root, pal)
    root.title(f"{load_settings().get('app_name', 'MailerPro')} — Sign in")
    root.geometry("460x500")
    root.configure(bg=pal["bg"])
    frame = ttk.Frame(root, padding=32)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=load_settings().get("app_name", "MailerPro"),
              font=("Segoe UI", 22, "bold")).pack(pady=(12, 4))
    ttk.Label(frame, text="Desktop email broadcasting — sign in to continue.",
              foreground=pal["text2"]).pack(pady=(0, 16))
    mode = tk.StringVar(value="login")
    ttk.Radiobutton(frame, text="Log in", variable=mode, value="login").pack(anchor="w")
    ttk.Radiobutton(frame, text="Register", variable=mode, value="register").pack(anchor="w")
    ttk.Label(frame, text="Name (register only)").pack(anchor="w", pady=(12, 2))
    name_var = tk.StringVar()
    ttk.Entry(frame, textvariable=name_var, width=40).pack(fill="x")
    ttk.Label(frame, text="Email").pack(anchor="w", pady=(8, 2))
    email_var = tk.StringVar()
    ttk.Entry(frame, textvariable=email_var, width=40).pack(fill="x")
    ttk.Label(frame, text="Password (min 8 characters)").pack(anchor="w", pady=(8, 2))
    pw_var = tk.StringVar()
    ttk.Entry(frame, textvariable=pw_var, show="*", width=40).pack(fill="x")
    status = ttk.Label(frame, text="", foreground=pal["warning"], wraplength=360)
    status.pack(pady=10)

    def submit():
        email, pw = email_var.get(), pw_var.get()
        if mode.get() == "register":
            if not auth.registration_open(conn):
                status.config(text="Registration is closed. Ask an admin to create your account.")
                return
            ok, msg, user = auth.register(conn, name_var.get(), email, pw)
        else:
            ok, msg, user = auth.authenticate(conn, email, pw)
        if not ok:
            status.config(text=msg)
            return
        auth.create_session(conn, user["id"])
        for w in root.winfo_children():
            w.destroy()
        App(root, conn, user)

    ttk.Button(frame, text="Continue", style="Accent.TButton", command=submit).pack(fill="x", pady=8)
    if not auth.registration_open(conn):
        status.config(text="Registration is closed — the first account already exists. "
                           "Log in, or ask an admin to create an account.")
    root.mainloop()
