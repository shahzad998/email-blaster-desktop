"""Theme — web colours from public/assets/css/style.css (:root dark theme).

Dark: bg #0b0f16, panel #121826, panel-alt #161e2e, input #0f1520,
border #232d40, text #e8edf5 / secondary #93a1b8 / muted #5c6a84,
accent cyan #22d3ee, success #34d399, danger #f87171, warning #fbbf24.
Light theme mirrors :root[data-theme="light"].
"""
from __future__ import annotations

DARK = {
    "bg": "#0b0f16", "panel": "#121826", "panel_alt": "#161e2e",
    "input": "#0f1520", "border": "#232d40", "border_strong": "#2f3b52",
    "text": "#e8edf5", "text2": "#93a1b8", "muted": "#5c6a84",
    "accent": "#22d3ee", "accent_strong": "#06b6d4", "accent_fg": "#04222b",
    "success": "#34d399", "danger": "#f87171", "warning": "#fbbf24",
}
LIGHT = {
    "bg": "#f4f6f9", "panel": "#ffffff", "panel_alt": "#f1f4f9",
    "input": "#ffffff", "border": "#e2e8f0", "border_strong": "#cbd5e1",
    "text": "#0f172a", "text2": "#475569", "muted": "#8493a8",
    "accent": "#0891b2", "accent_strong": "#0e7490", "accent_fg": "#ffffff",
    "success": "#059669", "danger": "#dc2626", "warning": "#d97706",
}


def palette(theme: str = "dark") -> dict:
    return dict(DARK if theme == "dark" else LIGHT)
