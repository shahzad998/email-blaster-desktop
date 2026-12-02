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
    "bg": "#f5f6f8", "panel": "#ffffff", "panel_alt": "#f1f3f5",
    "input": "#ffffff", "border": "#e5e7eb", "border_strong": "#d1d5db",
    "text": "#292b2e", "text2": "#6b7280", "muted": "#9ca3af",
    "accent": "#49aa9a", "accent_strong": "#379886", "accent_fg": "#ffffff",
    "success": "#059669", "danger": "#dc2626", "warning": "#d97706",
}


def palette(theme: str = "dark") -> dict:
    return dict(DARK if theme == "dark" else LIGHT)
