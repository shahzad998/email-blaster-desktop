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
    root.attributes("-fullscreen", True)
    root.bind("<Escape>", lambda _event: root.attributes("-fullscreen", False))
    root.configure(bg=pal["bg"])

    background = tk.Canvas(root, bg="#dff2fb", highlightthickness=0)
    background.pack(fill="both", expand=True)

    def paint_background(event):
        background.delete("all")
        w, h = event.width, event.height
        background.create_rectangle(0, 0, w, h, fill="#dff2fb", outline="")
        background.create_arc(-w * .25, h * .33, w * .67, h * 1.45,
                              start=0, extent=180, style="arc",
                              outline="#f8fdff", width=2)
        background.create_arc(w * .28, h * .35, w * 1.25, h * 1.48,
                              start=0, extent=180, style="arc",
                              outline="#f8fdff", width=2)
        for x, y, width, height in [
                (-.1, .77, .42, .34), (.18, .73, .45, .39),
                (.48, .79, .43, .32), (.75, .74, .45, .38)]:
            background.create_oval(w * x, h * y, w * (x + width),
                                   h * (y + height), fill="#f7fbfe", outline="")

    background.bind("<Configure>", paint_background)
    app_name = load_settings().get("app_name", "MailerPro")
    brand = tk.Frame(root, bg="#dff2fb")
    brand.place(x=36, y=28)
    tk.Label(brand, text="M", bg="#202127", fg="#ffffff", width=2,
             font=("Segoe UI", 11, "bold"), padx=3, pady=2).pack(side="left")
    tk.Label(brand, text=app_name, bg="#dff2fb", fg="#17171c",
             font=("Segoe UI", 13, "bold")).pack(side="left", padx=8)

    card = tk.Frame(root, bg="#ffffff", highlightbackground="#cfe4f0",
                    highlightthickness=1, padx=38, pady=30)
    card.place(relx=.5, rely=.51, anchor="center")
    tk.Label(card, text="✉", bg="#eef8fc", fg=pal["accent"],
             font=("Segoe UI Symbol", 18), width=3, height=1).pack(pady=(0, 14))
    heading = ttk.Label(card, text="Sign in with email",
                        font=("Segoe UI", 18, "bold"))
    heading.pack()
    subtitle = ttk.Label(card, text="Sign in to manage your email campaigns.",
                         foreground=pal["text2"], font=("Segoe UI", 10))
    subtitle.pack(pady=(6, 18))

    mode = tk.StringVar(value="login")
    name_row = ttk.Frame(card)
    ttk.Label(name_row, text="Name", foreground=pal["text2"]).pack(
        anchor="w", pady=(0, 4))
    name_var = tk.StringVar()
    ttk.Entry(name_row, textvariable=name_var, style="Auth.TEntry",
              width=36).pack(fill="x")
    email_label = ttk.Label(card, text="Email", foreground=pal["text2"])
    email_label.pack(anchor="w", pady=(0, 4))
    email_var = tk.StringVar()
    ttk.Entry(card, textvariable=email_var, style="Auth.TEntry",
              width=36).pack(fill="x")
    password_label = ttk.Label(card, text="Password", foreground=pal["text2"])
    password_label.pack(
        anchor="w", pady=(12, 4))
    pw_var = tk.StringVar()
    ttk.Entry(card, textvariable=pw_var, show="*", style="Auth.TEntry",
              width=36).pack(fill="x")
    status = ttk.Label(card, text="", foreground=pal["warning"],
                       wraplength=340, justify="center")
    status.pack(fill="x", pady=(10, 0))

    def submit():
        email, pw = email_var.get(), pw_var.get()
        if mode.get() == "register":
            if not auth.registration_open(conn):
                status.config(text="Registration is closed. Ask an admin to create your account.")
                return
            ok, msg, user = auth.register(conn, name_var.get(), email, pw)
            if ok and user and user.get("status") == "pending":
                # Account created, but it waits for admin approval —
                # do not sign them in.
                status.config(text=msg)
                return
        else:
            ok, msg, user = auth.authenticate(conn, email, pw)
        if not ok:
            status.config(text=msg)
            return
        auth.create_session(conn, user["id"])
        for w in root.winfo_children():
            w.destroy()
        App(root, conn, user)

    submit_btn = ttk.Button(card, text="Sign in", style="AuthSubmit.TButton",
                            command=submit)
    submit_btn.pack(fill="x", pady=(16, 10))
    footer = ttk.Frame(card)
    footer.pack(fill="x")
    footer_label = ttk.Label(footer, text="New to MailerPro?",
                             foreground=pal["text2"])
    footer_label.pack(side="left")
    switch_btn = ttk.Button(footer, text="Create account",
                            style="Accent.TButton")
    switch_btn.pack(side="right")

    def set_mode(value):
        mode.set(value)
        if value == "register":
            name_row.pack(fill="x", before=email_label, pady=(0, 12))
            heading.config(text="Create your account")
            subtitle.config(text="Create an account to start managing campaigns.")
            password_label.config(text="Password (min 8 characters)")
            submit_btn.config(text="Create account")
            footer_label.config(text="Already have an account?")
            switch_btn.config(text="Sign in")
        else:
            name_row.pack_forget()
            heading.config(text="Sign in with email")
            subtitle.config(text="Sign in to manage your email campaigns.")
            password_label.config(text="Password")
            submit_btn.config(text="Sign in")
            footer_label.config(text="New to MailerPro?")
            switch_btn.config(text="Create account")

    switch_btn.config(command=lambda: set_mode(
        "register" if mode.get() == "login" else "login"))

    card.update_idletasks()
    card.place_configure(width=card.winfo_reqwidth() + 5)
    root.mainloop()
