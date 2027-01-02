"""Clippy's own colors, shared by the Linux (GTK) and Mac (AppKit) apps.

Plain data: no toolkit import, so both sides can load it. Linux replaces part
of a palette with the desktop's theme colors (see ``theme.py``); the Mac app
uses the palettes as they are, with the system accent color.
"""
from __future__ import annotations

DARK = {
    "bg": "rgba(28, 29, 34, 0.96)",
    "tile": "rgba(255, 255, 255, 0.05)",
    "tile_hover": "rgba(255, 255, 255, 0.09)",
    "border": "rgba(255, 255, 255, 0.10)",
    "text": "#f2f2f5",
    "dim": "rgba(255, 255, 255, 0.45)",
    "dim2": "rgba(255, 255, 255, 0.33)",
    "accent": "#5b8cff",
    "accent_soft": "rgba(91, 140, 255, 0.16)",
    "field": "rgba(255, 255, 255, 0.07)",
    "field_hover": "rgba(255, 255, 255, 0.10)",
    "backdrop": "rgba(0, 0, 0, 0.35)",
    "badge_text_fg": "#9ec5ff",
    "badge_text_bg": "rgba(91, 140, 255, 0.20)",
    "badge_img_fg": "#ffcf8f",
    "badge_img_bg": "rgba(255, 170, 80, 0.20)",
    "danger": "#ff6b6b",
}

LIGHT = {
    "bg": "rgba(250, 250, 252, 0.97)",
    "tile": "rgba(0, 0, 0, 0.035)",
    "tile_hover": "rgba(0, 0, 0, 0.07)",
    "border": "rgba(0, 0, 0, 0.12)",
    "text": "#1c1d22",
    "dim": "rgba(0, 0, 0, 0.5)",
    "dim2": "rgba(0, 0, 0, 0.4)",
    "accent": "#3a6ff0",
    "accent_soft": "rgba(58, 111, 240, 0.13)",
    "field": "rgba(0, 0, 0, 0.05)",
    "field_hover": "rgba(0, 0, 0, 0.08)",
    "backdrop": "rgba(0, 0, 0, 0.18)",
    "badge_text_fg": "#1e4fcf",
    "badge_text_bg": "rgba(58, 111, 240, 0.14)",
    "badge_img_fg": "#9a5b00",
    "badge_img_bg": "rgba(255, 170, 80, 0.22)",
    "danger": "#d23b3b",
}

# A soft plum-to-sand tint behind the Mac app's windows (left, right). Linux gets
# its color from the desktop's theme instead.
WASH_DARK = ("#2a2438", "#4c3d33")
WASH_LIGHT = ("#ccd9ed", "#ede0d1")

# Clip type -> (text and icon color, tint behind it as r, g, b, alpha).
BADGES = {
    "text": ("#3b6fe8", (59, 111, 232, 0.18)),
    "image": ("#16a0a0", (22, 160, 160, 0.18)),
    "video": ("#e84b7c", (232, 75, 124, 0.18)),
    "audio": ("#a065c0", (155, 89, 182, 0.2)),
    "pdf": ("#e0524b", (224, 82, 75, 0.18)),
    "sheet": ("#2bb673", (43, 182, 115, 0.18)),
    "archive": ("#b07b3b", (176, 123, 59, 0.2)),
    "file": ("#e8843b", (232, 132, 59, 0.18)),
}

# The yellow of a pinned clip's star.
PIN = "#ffd24a"
