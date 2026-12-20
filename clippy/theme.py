"""Follow the desktop theme and generate matching GTK CSS.

Where the colors come from is the desktop's business (see
``clippy/desktops/``): COSMIC parses its RON theme files, Omarchy reads the
active theme's ``colors.toml``, and anything else falls back to the XDG portal
for dark/light only. This module just turns whatever semantic colors arrive
into Clippy's CSS, filling the gaps from a built-in palette.
"""
from __future__ import annotations

from pathlib import Path
from typing import List

from . import settings
from .desktops import get_desktop

_DARK = {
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

_LIGHT = {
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


def is_dark() -> bool:
    """The desktop's dark/light state."""
    return get_desktop().is_dark()


def resolve_dark() -> bool:
    """Effective dark/light, honoring the user's theme_mode preference."""
    mode = settings.get("theme_mode")
    if mode == "dark":
        return True
    if mode == "light":
        return False
    return is_dark()


def theme_paths() -> List[Path]:
    """Paths whose change means the desktop theme changed (for the daemon's
    watcher)."""
    return get_desktop().theme_paths()


def _rgb(c) -> str:
    return f"rgb({int(c[0] * 255)}, {int(c[1] * 255)}, {int(c[2] * 255)})"


def _rgba(c, a: float) -> str:
    return f"rgba({int(c[0] * 255)}, {int(c[1] * 255)}, {int(c[2] * 255)}, {a})"


def _palette(dark: bool) -> dict:
    c = dict(_DARK if dark else _LIGHT)
    try:
        theme = get_desktop().palette(dark)
    except Exception:
        theme = {}

    bg = theme.get("background")
    if bg:
        c["bg"] = _rgba(bg, 0.97)
        # Derive text/border/field shades from the real background luminance
        # so contrast matches the desktop in either mode.
        lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
        if lum < 0.5:
            c.update(text="#f3f4f6", dim="rgba(255,255,255,0.55)",
                     dim2="rgba(255,255,255,0.38)", border="rgba(255,255,255,0.12)",
                     field="rgba(255,255,255,0.08)", field_hover="rgba(255,255,255,0.12)",
                     backdrop="rgba(0,0,0,0.45)")
        else:
            c.update(text="#16181d", dim="rgba(0,0,0,0.55)",
                     dim2="rgba(0,0,0,0.40)", border="rgba(0,0,0,0.12)",
                     field="rgba(0,0,0,0.05)", field_hover="rgba(0,0,0,0.09)",
                     backdrop="rgba(0,0,0,0.25)")
    # A desktop that names its own body text (Omarchy does) beats the shade we
    # just derived; the dim variants stay derived, since they have no source.
    fg = theme.get("foreground")
    if fg:
        c["text"] = _rgb(fg)
    if theme.get("surface"):
        c["tile"] = _rgb(theme["surface"])
    accent = theme.get("accent")
    if accent:
        c["accent"] = _rgb(accent)
        c["accent_soft"] = _rgba(accent, 0.20)
        c["tile_hover"] = _rgba(accent, 0.10)
        c["badge_text_fg"] = _rgb(accent)
        c["badge_text_bg"] = _rgba(accent, 0.20)
    c["bg_solid"] = c["bg"].replace("0.97)", "1)").replace("0.96)", "1)")
    # Text on an accent-filled button: dark on a light accent, white otherwise.
    acc = accent or ((0.357, 0.549, 1.0))
    lum = 0.299 * acc[0] + 0.587 * acc[1] + 0.114 * acc[2]
    c["on_accent"] = "#16181d" if lum > 0.6 else "#ffffff"
    if theme.get("danger"):
        c["danger"] = _rgb(theme["danger"])
    warning = theme.get("warning")
    if warning:
        c["badge_img_fg"] = _rgb(warning)
        c["badge_img_bg"] = _rgba(warning, 0.20)
    return c


def build_css(dark: bool | None = None) -> str:
    if dark is None:
        dark = is_dark()
    c = _palette(dark)
    return f"""
.clippy-overlay {{ background-color: transparent; }}

.backdrop {{ background-color: {c['backdrop']}; }}

/* The full-screen click catcher behind the strip (see panel.py): it is
   there to be clicked, not to be seen, so the panel looks the same as the
   non-modal strip does. */
.click-catcher {{ background-color: transparent; }}

.panel-body {{
    background-color: {c['bg']};
    border-top: 1px solid {c['border']};
    border-top-left-radius: 18px;
    border-top-right-radius: 18px;
    /* No horizontal padding: the tile strip runs edge-to-edge (tiles flush to
       both screen edges). The header / action-bar / hint re-inset themselves
       with their own side margins below. */
    padding: 14px 0 20px 0;
}}

.header {{ margin: 0 22px 8px 22px; }}
.title {{ color: {c['text']}; font-size: 16px; font-weight: bold; }}

.iconbtn {{
    background: transparent; background-image: none; box-shadow: none; text-shadow: none;
    border: none; padding: 2px;
    min-width: 28px; min-height: 28px; border-radius: 8px;
    color: {c['dim']};
}}
.iconbtn:hover {{ background-color: {c['tile_hover']}; color: {c['text']}; }}
.iconbtn.active {{ background-color: {c['accent_soft']}; color: {c['text']}; }}

/* The panel's pop-ups (delete question, filters, tab picker) carry their
   own colours: left to the system GTK theme, a light theme put the panel's
   light text on a white box. */
popover.filter-popover {{
    background-color: {c['bg_solid']}; border: 1px solid {c['border']}; border-radius: 10px;
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.35); color: {c['text']};
}}
popover.filter-popover .hint-text {{ color: {c['dim']}; }}
popover.filter-popover .action-label {{ color: {c['text']}; font-size: 13px; }}

/* Type-filter popover rows: flat menu items with a hover highlight. */
.filter-row {{
    background: transparent; border: none; box-shadow: none;
    border-radius: 6px; padding: 4px 8px; min-height: 26px;
    color: {c['text']};
}}
.filter-row:hover {{ background-color: {c['tile_hover']}; }}

.search {{
    background-color: {c['field']};
    color: {c['text']};
    border: 1px solid {c['border']};
    border-radius: 10px;
    padding: 4px 8px;
    min-height: 28px;
}}
.search:focus {{ border-color: {c['accent']}; background-color: {c['field_hover']}; }}

.count {{ color: {c['dim']}; font-size: 12px; }}

.tab {{
    background: transparent; color: {c['dim']};
    border: 1px solid transparent; border-radius: 8px;
    padding: 3px 12px; min-height: 26px; font-size: 12.5px;
}}
.tab:hover {{ background-color: {c['tile_hover']}; color: {c['text']}; }}
.tab:checked {{
    background-color: {c['accent_soft']};
    border-color: {c['accent']};
    color: {c['text']};
}}

.action-bar {{
    background-color: {c['accent_soft']};
    border: 1px solid {c['border']};
    border-radius: 10px;
    padding: 5px 8px;
    margin: 0 22px 6px 22px;
}}
.action-label {{ color: {c['dim']}; font-size: 11px; font-weight: bold; margin-right: 4px; }}
.action-btn {{
    background-color: {c['field']}; background-image: none; box-shadow: none;
    text-shadow: none; color: {c['text']};
    border: 1px solid {c['border']}; border-radius: 7px; padding: 2px 10px;
    font-size: 12px;
}}
.action-btn:hover {{ background-color: {c['field_hover']}; }}
.action-btn.danger {{ color: {c['danger']}; }}

.strip {{ background-color: transparent; }}
/* The scrolled window itself is full screen width (no border inset that could
   mask a tile). The 12px lead-in/trailing gap lives on this inner box — the
   scroll *content* — so the first tile clears the edge at rest but tiles still
   slide all the way to the edge as you scroll (the gap scrolls with them). */
.strip-inner {{ padding: 4px 12px 10px 12px; }}

.tile {{
    background-color: {c['tile']};
    border: 1px solid {c['border']};
    border-radius: 14px;
    padding: 10px 11px;
}}
/* Pin / delete stay out of the way until the tile is pointed at or selected. */
.tile .tile-action {{ opacity: 0; }}
.tile:hover .tile-action, .tile.selected .tile-action {{ opacity: 1; }}

/* Tabs as one segmented control. */
.segmented {{
    background-color: {c['field']}; border: 1px solid {c['border']};
    border-radius: 10px; padding: 2px;
}}
.segmented .tab {{ border: none; border-radius: 8px; padding: 2px 12px; min-height: 24px; }}
.segmented .tab:checked {{ background-color: {c['accent_soft']}; border: none; }}
.segmented button {{
    background-color: transparent; background-image: none; box-shadow: none; text-shadow: none;
    border: none; border-radius: 8px; padding: 2px 12px; min-height: 24px; color: {c['dim']};
}}
.segmented button:checked {{ background-color: {c['accent_soft']}; color: {c['text']}; }}

/* Type filter chips. */
.chip {{
    background-color: transparent; background-image: none; box-shadow: none;
    color: {c['dim']}; border: 1px solid {c['border']}; border-radius: 13px;
    padding: 1px 11px; min-height: 24px; font-size: 12px;
}}
.chip:hover {{ background-color: {c['tile_hover']}; color: {c['text']}; }}
.chip:checked {{ background-color: {c['accent_soft']}; border-color: {c['accent']}; color: {c['text']}; }}
.tile:hover {{ background-color: {c['tile_hover']}; }}
.tile.selected {{ border-color: {c['accent']}; background-color: {c['accent_soft']}; }}

.tile-content, .tile-content viewport {{ background-color: transparent; border: none; }}
.preview-text {{ color: {c['text']}; font-size: 12.5px; }}
.preview-image {{ border-radius: 8px; }}

.badge {{ font-size: 9.5px; font-weight: bold; border-radius: 6px; padding: 1px 6px; }}
/* Per-type colors mirror the macOS palette; mid-tones stay legible on both
   the dark and light tile backgrounds. */
.badge-text {{ color: #3b6fe8; background-color: rgba(59, 111, 232, 0.18); }}
.badge-image {{ color: #16a0a0; background-color: rgba(22, 160, 160, 0.18); }}
.badge-video {{ color: #e84b7c; background-color: rgba(232, 75, 124, 0.18); }}
.badge-audio {{ color: #a065c0; background-color: rgba(155, 89, 182, 0.20); }}
.badge-pdf {{ color: #e0524b; background-color: rgba(224, 82, 75, 0.18); }}
.badge-sheet {{ color: #2bb673; background-color: rgba(43, 182, 115, 0.18); }}
.badge-archive {{ color: #b07b3b; background-color: rgba(176, 123, 59, 0.20); }}
.badge-file {{ color: #e8843b; background-color: rgba(232, 132, 59, 0.18); }}
.pin-marker {{ color: #ffd24a; font-size: 11px; margin-left: 2px; }}

.tile-action {{
    color: {c['dim']}; background: transparent; background-image: none; box-shadow: none;
    text-shadow: none; border: none;
    padding: 0 4px; min-height: 18px; min-width: 18px; font-size: 13px;
}}
.tile-action:hover {{ color: {c['text']}; background-color: {c['tile_hover']}; border-radius: 6px; }}

.meta {{ color: {c['dim2']}; font-size: 10.5px; margin-top: 4px; }}
.empty {{ color: {c['dim']}; font-size: 14px; }}
.hint {{ margin: 6px 22px 0 22px; }}
.hint-text {{ color: {c['dim2']}; font-size: 11px; }}
.kbd {{
    color: {c['dim']};
    background-color: {c['field']};
    border: 1px solid {c['border']};
    border-radius: 5px;
    padding: 0 5px;
    font-family: monospace;
    font-size: 10px;
    font-weight: 600;
    min-height: 0;
    min-width: 0;
}}

/* A slim, rounded, theme-adaptive scrollbar (no stepper
   arrows, transparent trough). The 3px transparent border + padding-box clip
   keeps the visible slider thin while leaving an easy grab target; colours come
   from the live palette so it follows light/dark. */
scrollbar {{ background-color: transparent; border: none; }}
scrollbar button {{ min-width: 0; min-height: 0; }}
scrollbar trough {{ background-color: transparent; border: none; border-radius: 10px; margin: 2px; }}
scrollbar slider {{
    background-color: {c['dim']};
    border: 2px solid transparent;
    background-clip: padding-box;
    border-radius: 10px;
    min-width: 10px;
    min-height: 10px;
}}
scrollbar.vertical slider {{ min-height: 32px; }}
scrollbar.horizontal slider {{ min-width: 32px; }}
scrollbar slider:hover {{ background-color: {c['text']}; }}
scrollbar slider:active {{ background-color: {c['accent']}; }}

/* The tile strip's own scrollbar: a slim accent pill on a soft track, in its
   own row under the tiles (not an overlay, which covered their bottom edge),
   inset to line up with the header. */
.strip scrollbar.horizontal {{ margin: 0 22px 6px 22px; padding: 0; }}
.strip scrollbar.horizontal trough {{
    background-color: {c['tile']};
    border-radius: 999px;
    min-height: 6px;
    margin: 0;
}}
.strip scrollbar.horizontal slider {{
    background-color: alpha({c['accent']}, 0.55);
    border: none;
    border-radius: 999px;
    min-height: 6px;
    min-width: 48px;
}}
.strip scrollbar.horizontal slider:hover {{ background-color: alpha({c['accent']}, 0.8); }}
.strip scrollbar.horizontal slider:active {{ background-color: {c['accent']}; }}

/* ---- settings window: sidebar + pages of grouped cards ---- */
.settings-body {{ background-color: {c['bg']}; }}
.sidebar-pane {{
    background-color: {c['field']}; border-right: 1px solid {c['border']};
    padding: 18px 12px;
}}
.sidebar-brand {{ color: {c['text']}; font-size: 15px; font-weight: bold; margin: 0 6px 12px 6px; }}
list.sidebar {{ background-color: transparent; border: none; }}
list.sidebar row {{
    background-color: transparent; background-image: none; color: {c['text']};
    border-radius: 9px; padding: 8px 12px; margin-bottom: 2px; outline: none;
}}
list.sidebar row:hover {{ background-color: {c['tile_hover']}; }}
list.sidebar row:selected {{ background-color: {c['accent_soft']}; color: {c['text']}; }}
list.sidebar row image {{ color: {c['dim']}; }}
list.sidebar row:selected image {{ color: {c['accent']}; }}

.settings-scroll, .settings-scroll viewport {{ background-color: {c['bg']}; border: none; }}
/* One spacing scale: 32 around a page, 24 between sections, 8 from a
   heading to its card, 16 inside a card. The same on every side. */
.settings-page {{ background-color: {c['bg']}; padding: 28px 32px 32px 32px; }}
.page-title {{ color: {c['text']}; font-size: 22px; font-weight: bold; }}
.page-desc {{ color: {c['dim']}; font-size: 12.5px; margin-bottom: 0; }}
.card-heading {{ color: {c['text']}; font-size: 13px; font-weight: bold; margin: 24px 4px 8px 4px; }}
.card {{ background-color: {c['tile']}; border: 1px solid {c['border']}; border-radius: 14px; }}
.card-row {{ padding: 12px 16px; }}
separator.card-sep {{ background-color: {c['border']}; min-height: 1px; margin: 0 16px; }}
.card-note {{ color: {c['dim2']}; font-size: 11.5px; margin: 8px 4px 0 4px; }}
.settings-label {{ color: {c['text']}; font-size: 13.5px; }}
.settings-desc {{ color: {c['dim']}; font-size: 11.5px; }}
.section-title {{ color: {c['dim']}; font-size: 11px; font-weight: bold; margin-top: 14px; margin-bottom: 4px; }}
.settings-title {{ color: {c['text']}; font-size: 18px; font-weight: bold; margin-bottom: 4px; }}

.shortcut-btn, .normal-btn {{
    background-color: {c['field']}; background-image: none; box-shadow: none; text-shadow: none;
    color: {c['text']}; border: 1px solid {c['border']}; border-radius: 9px; padding: 5px 14px;
}}
.shortcut-btn:hover, .normal-btn:hover {{ background-color: {c['field_hover']}; }}
.shortcut-btn.capturing {{ border-color: {c['accent']}; color: {c['accent']}; }}
.primary-btn {{
    background-color: {c['accent']}; background-image: none; box-shadow: none; text-shadow: none;
    color: {c['on_accent']}; border: 1px solid {c['accent']}; border-radius: 8px;
    padding: 4px 14px; font-weight: bold;
}}
.primary-btn:hover {{ opacity: 0.9; }}
.primary-btn label {{ color: {c['on_accent']}; }}

/* Drop-down lists (see settings_window.Dropdown) */
.dropdown {{
    background-color: {c['field']}; background-image: none; box-shadow: none; text-shadow: none;
    color: {c['text']}; border: 1px solid {c['border']}; border-radius: 8px;
    padding: 4px 10px 4px 12px; min-width: 150px;
}}
.dropdown:hover, .dropdown:checked {{ background-color: {c['field_hover']}; }}
.dropdown image {{ color: {c['dim']}; }}
popover.dropdown-popover {{
    background-color: {c['bg_solid']}; border: 1px solid {c['border']}; border-radius: 10px;
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.35); padding: 0;
}}
.dropdown-row {{
    background: transparent; background-image: none; box-shadow: none; text-shadow: none;
    border: none; border-radius: 6px; padding: 6px 10px; min-width: 160px; color: {c['text']};
}}
.dropdown-row:hover {{ background-color: {c['accent_soft']}; }}
.dropdown-row image {{ color: {c['accent']}; }}

/* "Add iPhone or iPad…": the last row of the device list */
.add-row {{
    background: transparent; background-image: none; box-shadow: none; text-shadow: none;
    border: none; border-radius: 0 0 12px 12px; padding: 12px 14px; color: {c['accent']};
    font-weight: bold;
}}
.add-row:hover {{ background-color: {c['accent_soft']}; }}
.add-row label, .add-row image {{ color: {c['accent']}; }}

/* Optional, secondary setup: no fill, dashed edge, an "Optional" pill */
.optional-heading {{ margin-top: 24px; }}
.optional-heading label {{ color: {c['dim']}; }}
.pill {{
    background-color: {c['field']}; border: 1px solid {c['border']}; border-radius: 9px;
    padding: 0 8px; font-size: 10.5px; font-weight: bold; color: {c['dim']};
}}
/* The pill says "Optional"; the card itself looks like the others. */
.card.card-optional {{ background-color: {c['tile']}; border: 1px solid {c['border']}; }}

.guide-shot {{ border-radius: 12px; }}

.qr-pick {{
    background: transparent; background-image: none; box-shadow: none; text-shadow: none;
    border: 1px solid transparent; border-radius: 10px; padding: 6px 12px; min-width: 190px;
    color: {c['text']};
}}
.qr-pick:hover {{ background-color: {c['field']}; }}
.qr-pick.selected {{ background-color: {c['accent_soft']}; border-color: {c['accent']}; }}
.qr-pick.selected label {{ font-weight: bold; }}

/* Link status pill: amber while waiting, green once linked, red on a problem */
.status-pill {{ border-radius: 16px; padding: 6px 16px; border: 1px solid transparent; }}
.status-pill label {{ font-weight: bold; }}
.status-pill.pending {{ background-color: rgba(245, 165, 36, 0.14); border-color: rgba(245, 165, 36, 0.6); }}
.status-pill.pending label {{ color: #f5a524; }}
.status-pill.linked {{ background-color: rgba(48, 209, 88, 0.14); border-color: rgba(48, 209, 88, 0.6); }}
.status-pill.linked label {{ color: #30d158; }}
.status-pill.problem {{ background-color: rgba(255, 69, 58, 0.14); border-color: rgba(255, 69, 58, 0.6); }}
.status-pill.problem label {{ color: #ff453a; }}
.status-pill.idle {{ border-color: {c['border']}; }}
.status-pill.idle label {{ color: {c['text']}; }}

.row-icon {{
    background-color: {c['accent_soft']}; border-radius: 9px;
    min-width: 34px; min-height: 34px;
}}
.row-icon image {{ color: {c['accent']}; }}

.sheet-scroll scrollbar {{ background: transparent; border: none; }}
.sheet-scroll scrollbar slider {{
    min-width: 6px; border-radius: 3px; background-color: {c['border']};
}}
.sheet-scroll scrollbar slider:hover {{ background-color: {c['dim']}; }}

/* Numbered steps (Back Tap) */
.step-num {{
    background-color: {c['accent']}; color: {c['on_accent']}; border-radius: 14px;
    min-width: 28px; min-height: 28px; font-weight: bold; font-size: 14px;
}}
.heading-num {{
    min-width: 20px; min-height: 20px; border-radius: 10px; font-size: 11.5px;
}}
.optional-heading .heading-num {{ color: {c['on_accent']}; }}
/* Something to read once and close: accent edge, soft accent fill. */
.notice-card {{
    background-color: {c['accent_soft']}; border: 1px solid {c['accent']};
    border-radius: 14px; padding: 14px 16px; margin-top: 16px;
}}
/* A sub-point of a numbered section: the same circle, outlined, not filled. */
.sub-num {{
    background-color: transparent; color: {c['accent']};
    border: 1.5px solid {c['accent']}; border-radius: 10px;
    min-width: 17px; min-height: 17px; font-weight: bold; font-size: 11.5px;
}}
.path-chip {{
    background-color: {c['field']}; border: 1px solid {c['border']}; border-radius: 7px;
    padding: 3px 9px; font-weight: bold; color: {c['text']};
}}

/* The pairing code, big and impossible to miss */
.code-box {{
    background-color: {c['accent_soft']}; border: 1px solid {c['accent']};
    border-radius: 12px; padding: 16px; margin-top: 10px;
}}
.code-digits {{ color: {c['text']}; font-size: 34px; font-weight: bold; letter-spacing: 6px; font-family: monospace; }}
.primary-btn:disabled {{ opacity: 0.45; }}
.link-btn {{
    background: transparent; background-image: none; box-shadow: none; border: none;
    color: {c['accent']}; padding: 0; min-height: 0; font-weight: bold;
}}
.link-btn:hover {{ text-decoration: underline; }}
.danger {{ color: {c['danger']}; }}
.ok-text {{ color: #3fb950; font-weight: bold; }}
.fw-card {{
    background-color: {c['field']}; border: 1px solid {c['danger']};
    border-radius: 12px; padding: 12px 14px; margin: 10px 0 0 0;
}}
.fw-title {{ color: {c['danger']}; font-size: 13px; font-weight: bold; }}

/* Add iPhone sheet */
.sheet {{ background-color: {c['bg']}; padding: 22px 26px 20px 26px; }}
.sheet-title {{ color: {c['text']}; font-size: 17px; font-weight: bold; }}
.sheet-dots {{ color: {c['dim']}; font-size: 11px; letter-spacing: 2px; }}
.mini-card {{
    background-color: {c['tile']}; border: 1px solid {c['border']};
    border-radius: 10px; padding: 12px 14px;
}}
.mini-title {{ color: {c['text']}; font-size: 13px; font-weight: bold; }}
.qr-name {{ color: {c['text']}; font-size: 11.5px; }}

/* About */
.about-name {{ color: {c['text']}; font-size: 22px; font-weight: bold; }}
.about-version {{ color: {c['dim']}; font-size: 12.5px; }}
.about-footer {{ color: {c['dim2']}; font-size: 11.5px; margin-top: 18px; }}
"""
