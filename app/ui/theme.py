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
    "bg": "#e5e8ee", "panel": "#ffffff", "panel_alt": "#f8f8fb",
    "input": "#ffffff", "border": "#ececf2", "border_strong": "#d8d8e2",
    "text": "#17171c", "text2": "#555560", "muted": "#858591",
    "accent": "#6547d5", "accent_strong": "#5035bd", "accent_fg": "#ffffff",
    "success": "#168457", "danger": "#cf4c43", "warning": "#c27b22",
}


def palette(theme: str = "dark") -> dict:
    return dict(DARK if theme == "dark" else LIGHT)
