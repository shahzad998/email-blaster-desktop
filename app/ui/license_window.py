"""License activation window, shown on launch when the license gate
says the app needs a key. Modal: the user either activates a key or
closes the window, which quits the app."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .. import licensing as lic_mod


def show_license_window(root, server_url: str, message: str, conn) -> bool:
    """Open the activation window and wait. Returns True when a key
    was activated, False when the user closed the window."""
    win = tk.Toplevel(root)
    win.title("License required")
    win.geometry("480x300")
    win.resizable(False, False)
    win.transient(root)
    win.grab_set()

    result = {"ok": False}

    def close():
        win.destroy()

    def activate():
        key = key_var.get().strip()
        ok, msg = lic_mod.activate_key(server_url, key, conn)
        status_var.set(msg)
        if ok:
            result["ok"] = True
            win.after(600, close)

    ttk.Label(win, text="License required",
              font=("Segoe UI", 16, "bold")).pack(anchor="w", padx=24, pady=(20, 6))
    ttk.Label(win, text=message, wraplength=420,
              justify="left").pack(anchor="w", padx=24, pady=(0, 10))
    ttk.Label(win, text="License key").pack(anchor="w", padx=24)
    key_var = tk.StringVar()
    entry = ttk.Entry(win, textvariable=key_var, width=40)
    entry.pack(anchor="w", padx=24, pady=(4, 10))
    entry.focus_set()
    entry.bind("<Return>", lambda _event: activate())
    status_var = tk.StringVar()
    ttk.Label(win, textvariable=status_var, wraplength=420,
              justify="left").pack(anchor="w", padx=24, pady=(0, 8))
    buttons = ttk.Frame(win)
    buttons.pack(fill="x", padx=24, pady=8)
    ttk.Button(buttons, text="Activate", command=activate).pack(side="left")
    ttk.Button(buttons, text="Close", command=close).pack(side="right")

    root.wait_window(win)
    return result["ok"]
