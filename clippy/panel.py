"""Clippy's panel: a clipboard-tile strip anchored to the bottom of the screen
via wlr-layer-shell. Only this module (and tray/settings_window) imports GTK.

Clicking away dismisses it, by one of two mechanisms the compositor decides
between (see Desktop.focus_out_means_click_away): watching for the keyboard
focus to leave, or a transparent full-screen surface behind the strip that
catches the click itself.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import List, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")  # else an unversioned Gdk import can grab GTK4
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell, Pango  # noqa: E402

from . import clip_types, clipboard, config, settings, storage, tabs
from .desktops import get_desktop
from .storage import Entry

# Opening cost scales with the number of tiles built (each image tile decodes a
# thumbnail). Only ~8 tiles fit on screen, so we build the first screenful
# before mapping the window and stream the rest in idle chunks afterwards.
_FIRST_BATCH = 12   # tiles built synchronously, before the window appears
_STREAM_CHUNK = 12  # tiles appended per idle tick after the window is up

_THUMB_PX = 256     # target size for rendered file thumbnails (PDF/docs/…)
_thumbnailers_cache = None   # parsed freedesktop .thumbnailer entries (lazy)


def _thumbnailers():
    """Parsed freedesktop thumbnailers: list of (mime_set, exec_template).

    Reads ``*.thumbnailer`` files from the standard dirs once. These map a MIME
    type to a command (``Exec=… %s %u %o``) that renders a thumbnail PNG — the
    same registry the file manager uses (evince for PDF/PS/DjVu, etc.)."""
    global _thumbnailers_cache
    if _thumbnailers_cache is not None:
        return _thumbnailers_cache
    import configparser
    import glob
    import os
    dirs = [os.path.join(d, "thumbnailers")
            for d in (os.environ.get("XDG_DATA_HOME",
                                     os.path.expanduser("~/.local/share")),
                      "/usr/share", "/usr/local/share")]
    entries = []
    for d in dirs:
        for path in glob.glob(os.path.join(d, "*.thumbnailer")):
            try:
                cp = configparser.ConfigParser(interpolation=None)
                cp.read(path)
                sec = cp["Thumbnailer Entry"]
                mimes = {m.strip().lower()
                         for m in sec.get("MimeType", "").split(";") if m.strip()}
                exec_tmpl = sec.get("Exec", "")
                if mimes and exec_tmpl:
                    entries.append((mimes, exec_tmpl))
            except (OSError, KeyError, configparser.Error):
                continue
    _thumbnailers_cache = entries
    return entries


def _thumbnailer_for(mime: str):
    mime = (mime or "").split(";")[0].strip().lower()
    if not mime:
        return None
    for mimes, exec_tmpl in _thumbnailers():
        if mime in mimes:
            return exec_tmpl
    return None


def _generate_file_thumb(path: str, out: str, mime: str, ext: str) -> bool:
    """Render a thumbnail PNG for a non-image/video file to ``out``. PDFs go
    through poppler (always present-ish, reliable); everything else through a
    registered freedesktop thumbnailer. Best-effort: returns whether ``out``
    was produced. Runs off the UI thread."""
    import os
    import shlex
    import shutil
    import subprocess
    try:
        config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
        if mime == "application/pdf" or ext == "pdf":
            if not shutil.which("pdftoppm"):
                return False
            prefix = out[:-4] if out.endswith(".png") else out  # pdftoppm adds .png
            subprocess.run(
                ["pdftoppm", "-png", "-singlefile", "-f", "1",
                 "-scale-to", str(_THUMB_PX), path, prefix],
                capture_output=True, timeout=12,
            )
            return os.path.exists(out)
        tmpl = _thumbnailer_for(mime)
        if not tmpl:
            return False
        uri = Path(os.path.abspath(path)).as_uri()
        cmd = [tok.replace("%s", str(_THUMB_PX)).replace("%o", out)
                  .replace("%i", path).replace("%u", uri)
               for tok in shlex.split(tmpl)]
        subprocess.run(cmd, capture_output=True, timeout=12)
        return os.path.exists(out)
    except (subprocess.SubprocessError, OSError):
        return False


def _relative_time(ts: float) -> str:
    delta = max(0, int(time.time() - ts))
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{delta // 60} min ago"
    if delta < 86400:
        return f"{delta // 3600} h ago"
    return f"{delta // 86400} d ago"


def upright_pixbuf(path: str, width: int, height: int) -> GdkPixbuf.Pixbuf:
    """The image at ``path``, scaled into ``width`` x ``height``, the way up
    its EXIF tag says. Phone photos are often stored sideways with an
    "orientation" tag (6 = turn 90°); GdkPixbuf doesn't apply it by itself,
    so an iPhone portrait showed lying down. Orientations 5–8 swap width and
    height, so the box is swapped before scaling."""
    pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, width, height, True)
    if (pixbuf.get_option("orientation") or "1") in ("5", "6", "7", "8"):
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, height, width, True)
    return pixbuf.apply_embedded_orientation() or pixbuf


def _icon_pixbuf(size: int) -> Optional[GdkPixbuf.Pixbuf]:
    for path in (config.ICON_PATH, config.BUNDLED_ICON):
        if path.exists():
            try:
                return GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(path), size, size, True
                )
            except Exception:
                continue
    return None


def _source_icon(icon: str, size: int = 16) -> Optional[Gtk.Image]:
    """An app's icon (a theme name or a file path from its desktop file)."""
    if not icon:
        return None
    if icon.startswith("/"):
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(icon, size, size, True)
            return Gtk.Image.new_from_pixbuf(pb)
        except GLib.Error:
            return None
    img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU)
    img.set_pixel_size(size)
    return img


class Tile(Gtk.EventBox):
    """One clipboard entry rendered as a card."""

    def __init__(self, entry: Entry, panel: "Panel"):
        super().__init__()
        self.entry = entry
        self._panel = panel

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.get_style_context().add_class("tile")
        self.card = card
        self.add(card)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        label, key, icon_name = clip_types.category(entry)
        badge_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        badge_box.get_style_context().add_class("badge")
        badge_box.get_style_context().add_class(f"badge-{key}")
        icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
        badge_box.pack_start(icon, False, False, 0)
        badge_box.pack_start(Gtk.Label(label=label), False, False, 0)
        header.pack_start(badge_box, False, False, 0)

        if entry.has_formatting:
            rich = Gtk.Label(label="rich")
            rich.get_style_context().add_class("badge")
            rich.get_style_context().add_class("badge-text")
            rich.set_tooltip_text("Has formatting")
            header.pack_start(rich, False, False, 0)

        if entry.source_app:
            from . import sources
            app = sources.display(entry.source_app)
            src_icon = _source_icon(app["icon"])
            if src_icon is not None:
                src_icon.set_tooltip_text(f"Copied from {app['name']}")
                header.pack_start(src_icon, False, False, 2)

        if entry.local_only:
            here = Gtk.Label(label="not synced")
            here.get_style_context().add_class("badge")
            here.get_style_context().add_class("badge-text")
            here.set_tooltip_text("Saved on this computer only. Not sent to your "
                                  "other computers or your iPhone.")
            header.pack_start(here, False, False, 0)

        if entry.pinned:
            pin_marker = Gtk.Label(label="★")
            pin_marker.get_style_context().add_class("pin-marker")
            header.pack_start(pin_marker, False, False, 0)

        del_btn = Gtk.Button(label="×")
        del_btn.get_style_context().add_class("tile-action")
        del_btn.set_tooltip_text("Delete")
        del_btn.connect("clicked", lambda _b: self._panel.confirm_delete(self.entry))
        self.del_btn = del_btn
        header.pack_end(del_btn, False, False, 0)

        pin_btn = Gtk.Button(label="★" if entry.pinned else "☆")
        pin_btn.get_style_context().add_class("tile-action")
        pin_btn.set_tooltip_text("Pin / add to tab")
        pin_btn.connect(
            "clicked", lambda b: self._panel.pin_entry(self.entry.id, b))
        header.pack_end(pin_btn, False, False, 0)

        card.pack_start(header, False, False, 0)
        card.pack_start(self._build_content(entry), True, True, 0)

        footer = Gtk.Label()
        footer.set_xalign(0.0)
        footer.get_style_context().add_class("meta")
        footer.set_text(self._meta_text(entry))
        # File footers lead with the filename — truncate in the middle so the
        # extension stays visible (matches macOS); other footers ellipsize END.
        footer.set_ellipsize(Pango.EllipsizeMode.MIDDLE if entry.is_file
                             else Pango.EllipsizeMode.END)
        card.pack_start(footer, False, False, 0)

        self.set_size_request(config.TILE_WIDTH, config.TILE_HEIGHT)
        self.connect("button-press-event", self._on_click)
        # GTK3 never puts an event box in the :hover state, so ".tile:hover"
        # (which reveals the pin and delete buttons) only ever matched the
        # selected tile: every other tile's buttons stayed invisible. Track
        # the pointer ourselves; leaving into a child (a button) still counts
        # as inside.
        self.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK
                        | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.connect("enter-notify-event", self._on_enter)
        self.connect("leave-notify-event", self._on_leave)

    # The hover state goes on the card itself: GTK3 does not pass PRELIGHT
    # down from a parent, and the CSS (.tile:hover) matches the card.
    def _on_enter(self, _widget, _event) -> bool:
        self.card.set_state_flags(Gtk.StateFlags.PRELIGHT, False)
        return False

    def _on_leave(self, _widget, event) -> bool:
        if event.detail != Gdk.NotifyType.INFERIOR:
            self.card.unset_state_flags(Gtk.StateFlags.PRELIGHT)
        return False

    _IMAGE_EXTS = clip_types.IMAGE_EXTS
    _VIDEO_EXTS = clip_types.VIDEO_EXTS

    def _build_content(self, entry: Entry) -> Gtk.Widget:
        inner = self._render_preview(entry)
        if inner is None and entry.is_image:
            inner = Gtk.Label(label="[image unavailable]")
            inner.get_style_context().add_class("preview-text")
        if inner is None:
            inner = Gtk.Label()
            inner.set_xalign(0.0)
            inner.set_yalign(0.0)
            inner.set_line_wrap(True)
            inner.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            inner.set_max_width_chars(30)
            inner.set_lines(10)  # cap to 10 lines, then ellipsize
            inner.set_ellipsize(Pango.EllipsizeMode.END)
            inner.set_text((entry.text or "").strip()[:800])
            inner.get_style_context().add_class("preview-text")

        # EXTERNAL (not NEVER) clips overflow without a scrollbar and does NOT
        # grow to fit the child; with a capped content height every tile stays
        # exactly the same size no matter how long the content is.
        clip = Gtk.ScrolledWindow()
        clip.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)
        clip.set_propagate_natural_height(False)
        clip.set_propagate_natural_width(False)
        clip.set_min_content_height(config.TILE_CONTENT_HEIGHT)
        clip.set_max_content_height(config.TILE_CONTENT_HEIGHT)
        clip.set_size_request(-1, config.TILE_CONTENT_HEIGHT)
        clip.get_style_context().add_class("tile-content")
        clip.add(inner)
        return clip

    @staticmethod
    def _load_image(path: str) -> Optional[Gtk.Image]:
        try:
            pixbuf = upright_pixbuf(path, config.TILE_WIDTH - 24,
                                    config.TILE_CONTENT_HEIGHT)
        except (GLib.Error, OSError):
            return None
        image = Gtk.Image.new_from_pixbuf(pixbuf)
        image.set_halign(Gtk.Align.CENTER)
        image.set_valign(Gtk.Align.CENTER)
        image.get_style_context().add_class("preview-image")
        return image

    _ext = staticmethod(clip_types.ext)

    def _render_preview(self, entry: Entry) -> Optional[Gtk.Widget]:
        """A thumbnail for image/video entries, or a file card for other files."""
        import os
        path = entry.image_path
        if not path:
            return None
        mime = (entry.mime or "").lower()
        name = entry.filename or entry.text or ""
        ext = self._ext(name)
        # Images (incl. image files synced from a peer) — GdkPixbuf sniffs by
        # content, so the digest-named blob renders fine.
        if entry.is_image or mime.startswith("image/") or ext in self._IMAGE_EXTS:
            img = self._load_image(path)
            if img is not None:
                return img
        # Videos — grab a frame with ffmpeg (cached).
        if mime.startswith("video/") or ext in self._VIDEO_EXTS:
            thumb = self._video_thumb(path, entry.hash or os.path.basename(path))
            if thumb:
                img = self._load_image(thumb)
                if img is not None:
                    return img
            return self._file_card("VIDEO")
        if entry.is_file:
            # Text-like files (csv/txt/…): show a snippet of the content — no
            # system thumbnailer renders these, but the bytes are right here.
            if mime.startswith("text/"):
                snip = self._text_snippet(path)
                if snip is not None:
                    return snip
            # Other files (PDF, office docs, …): a rendered thumbnail, cached on
            # disk and warmed in the background. Show a type card until it lands.
            key = entry.hash or os.path.basename(path)
            cached = self._file_thumb_cached(key)
            if cached:
                img = self._load_image(cached)
                if img is not None:
                    return img
            self._panel._warm_file_thumb(path, key, mime, ext)
            return self._file_card(ext.upper() or "FILE")
        return None

    @staticmethod
    def _file_thumb_cached(key: str) -> Optional[str]:
        import os
        out = config.THUMB_DIR / f"{os.path.basename(key)}.png"
        return str(out) if out.exists() else None

    def _text_snippet(self, path: str) -> Optional[Gtk.Widget]:
        try:
            with open(path, "rb") as f:
                text = f.read(2048).decode("utf-8", "replace")
        except OSError:
            return None
        if not text.strip():
            return None
        lbl = Gtk.Label(label=text)
        lbl.set_xalign(0.0)
        lbl.set_yalign(0.0)
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_max_width_chars(30)
        lbl.set_lines(10)
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        lbl.get_style_context().add_class("preview-text")
        return lbl

    @staticmethod
    def _video_thumb(path: str, key: str) -> Optional[str]:
        """Extract+cache a single video frame as a thumbnail. ffmpeg, best-effort."""
        import os
        import shutil
        import subprocess
        if not shutil.which("ffmpeg"):
            return None
        out = config.THUMB_DIR / f"{os.path.basename(key)}.jpg"
        if out.exists():
            return str(out)
        try:
            config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["ffmpeg", "-y", "-ss", "1", "-i", path, "-frames:v", "1",
                 "-vf", "scale='min(206,iw)':-2", "-q:v", "5", str(out)],
                capture_output=True, timeout=8,
            )
        except (subprocess.SubprocessError, OSError):
            return None
        return str(out) if out.exists() else None

    def _file_card(self, label: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        kind = Gtk.Label(label=(label or "FILE")[:6])
        kind.get_style_context().add_class("badge")
        kind.get_style_context().add_class("badge-text")
        box.pack_start(kind, False, False, 0)
        # The filename now lives in the tile footer (_meta_text), so the card is
        # just a type placeholder — no redundant name label here.
        return box

    def _meta_text(self, entry: Entry) -> str:
        when = _relative_time(entry.created_at)
        if entry.is_image or entry.is_file:
            sz = entry.size or 0
            human = (f"{sz / 1024 / 1024:.1f} MB" if sz >= 1024 * 1024
                     else f"{max(1, sz // 1024)} KB")
            # Files render a thumbnail/snippet instead of a name card, so the
            # footer carries the filename (matches macOS: name only, middle-
            # truncated by the caller so the extension stays visible).
            if entry.is_file and entry.filename:
                return entry.file_label
            return f"{when}  ·  {human}"
        text = entry.text or ""
        lines = text.count("\n") + 1
        if lines > 1:
            return f"{when}  ·  {len(text)} chars · {lines} lines"
        return f"{when}  ·  {len(text)} chars"

    def set_selected(self, selected: bool) -> None:
        ctx = self.card.get_style_context()
        (ctx.add_class if selected else ctx.remove_class)("selected")

    def _on_click(self, _widget, event) -> bool:
        self._panel.select_tile(self)
        if event.button == Gdk.BUTTON_PRIMARY:
            self._panel.paste_entry(self.entry)
        elif event.button == Gdk.BUTTON_SECONDARY:
            self._panel.show_context_menu(self.entry, event)
        elif event.button == Gdk.BUTTON_MIDDLE:
            self._panel.confirm_delete(self.entry)
        return True


class Panel:
    def __init__(self, controller):
        self._controller = controller
        # How this panel learns you clicked away — the layer-shell anchoring,
        # the keyboard grab and the dismissal path all follow from it.
        try:
            self._focus_dismiss = bool(get_desktop().focus_out_means_click_away())
        except Exception:
            self._focus_dismiss = False

        self.window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.window.set_app_paintable(True)
        self.window.get_style_context().add_class("clippy-overlay")

        screen = self.window.get_screen()
        visual = screen.get_rgba_visual() if screen is not None else None
        if visual is not None:
            self.window.set_visual(visual)

        self._init_layer_shell()

        self._tiles: List[Tile] = []
        self._selected = -1
        self._visible = False
        self._shown_at = 0.0
        # How many of our own popovers are open (see _track_popup).
        self._popup_depth = 0
        self._tab = "recent"  # "recent" (unpinned) | "pinned" | <custom tab name>
        self._switching_tab = False
        self._type_filter = None  # None = all types; else a clip_types bucket key
        # Per-tab render cache: switching tabs reuses already-built tiles
        # instead of reconstructing widgets (and re-decoding images) every
        # time. Invalidated whenever the underlying data changes.
        self._tile_cache: dict = {}
        # Bumped on every reload so an in-flight streamed build can detect it
        # has been superseded and stop.
        self._build_seq = 0
        # Live-refresh: while the panel is open, a GLib timer polls a cheap
        # history signature so clips arriving from a peer (or a local copy)
        # show up without a close/reopen. _refresh_source is the timer id.
        self._refresh_source = None
        self._last_sig = None
        # Background file-thumbnail warming: keys currently rendering, plus a
        # one-shot debounced reload so a burst of finished thumbs rebuilds once.
        self._thumb_pending: set = set()
        self._thumb_reload_scheduled = False

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        body.get_style_context().add_class("panel-body")
        if self._focus_dismiss:
            # Non-modal bottom strip: the window *is* the panel, so the COSMIC
            # panel and other apps stay clickable, and clicking one of them
            # dismisses us by taking the keyboard focus (see _on_focus_out).
            self.window.add(body)
        else:
            # Where focus is no guide, the panel catches the click itself: the
            # surface covers the screen and everything above the strip is a
            # transparent click target that hides us (see _on_backdrop_click).
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            catcher = Gtk.EventBox()
            catcher.get_style_context().add_class("click-catcher")
            catcher.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
            catcher.connect("button-press-event", self._on_backdrop_click)
            outer.pack_start(catcher, True, True, 0)
            outer.pack_end(body, False, False, 0)
            self.window.add(outer)

        body.pack_start(self._build_header(), False, False, 0)

        # Inline action bar (our "context menu"): rendered inside the surface
        # rather than as a popup, which compositors can dismiss on layer-shell
        # surfaces. Hidden until a tile is right-clicked.
        self.action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.action_bar.get_style_context().add_class("action-bar")
        body.pack_start(self.action_bar, False, False, 0)

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        # Not an overlay scrollbar: GTK draws those on top of the content, so
        # it covered the bottom of the tiles. This one has its own slim row
        # below them, styled in theme.py (.strip scrollbar).
        self.scroller.set_overlay_scrolling(False)
        self.scroller.get_style_context().add_class("strip")
        self.scroller.set_min_content_height(config.TILE_HEIGHT + 12)
        self.strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.strip.get_style_context().add_class("strip-inner")
        self.scroller.add(self.strip)
        body.pack_start(self.scroller, True, True, 0)
        hadj = self.scroller.get_hadjustment()
        hadj.connect("value-changed", lambda *_: self._update_count())
        hadj.connect("changed", lambda *_: self._update_count())

        self.empty_label = Gtk.Label(
            label="Clipboard history is empty.\nCopy something and it will appear here."
        )
        self.empty_label.get_style_context().add_class("empty")
        self.empty_label.set_justify(Gtk.Justification.CENTER)

        body.pack_start(self._build_hint_bar(), False, False, 0)

        self.window.connect("key-press-event", self._on_key)
        self.window.connect("focus-out-event", self._on_focus_out)
        self.window.connect("delete-event", lambda *_: (self.hide(), True)[1])

    def _build_hint_bar(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        bar.get_style_context().add_class("hint")
        bar.set_halign(Gtk.Align.CENTER)

        # keycap=False for mouse gestures: a bordered chip reads as "a key you
        # press", which a right-click is not.
        def group(keys: tuple, text: str, keycap: bool = True) -> None:
            g = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            for key in keys:
                kbd = Gtk.Label(label=key)
                kbd.get_style_context().add_class("kbd" if keycap else "hint-text")
                g.pack_start(kbd, False, False, 0)
            label = Gtk.Label(label=text)
            label.get_style_context().add_class("hint-text")
            g.pack_start(label, False, False, 0)
            bar.pack_start(g, False, False, 0)

        group(("←", "→"), "move")
        group(("↵",), "paste")
        group(("Ctrl", "1…9"), "paste item 1 to 9")
        group(("Ctrl", "P"), "pin")
        group(("Del",), "delete")
        group(("right-click",), "for more", keycap=False)
        group(("Esc",), "close")
        return bar

    def _build_header(self) -> Gtk.Widget:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        header.get_style_context().add_class("header")

        pix = _icon_pixbuf(22)
        if pix is not None:
            header.pack_start(Gtk.Image.new_from_pixbuf(pix), False, False, 0)

        title = Gtk.Label(label="Clippy")
        title.get_style_context().add_class("title")
        header.pack_start(title, False, False, 0)

        self.tabbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.tabbar.get_style_context().add_class("segmented")
        self.tabbar.set_valign(Gtk.Align.CENTER)
        header.pack_start(self.tabbar, False, False, 0)
        self._build_tabbar()

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search clipboard history…")
        self.search.get_style_context().add_class("search")
        self.search.connect("search-changed", self._on_search)
        header.pack_start(self.search, True, True, 0)

        header.pack_start(self._build_filter_chips(), False, False, 0)

        self.count_label = Gtk.Label(label="")
        self.count_label.get_style_context().add_class("count")
        header.pack_end(self.count_label, False, False, 0)

        gear = Gtk.Button()
        gear.set_image(Gtk.Image.new_from_icon_name(
            "emblem-system-symbolic", Gtk.IconSize.BUTTON))
        gear.get_style_context().add_class("iconbtn")
        gear.set_tooltip_text("Settings")
        gear.connect("clicked", self._on_settings)
        header.pack_end(gear, False, False, 0)
        return header

    # Filter chips: the common buckets, one click each. "Files" covers every
    # bucket without a chip of its own (audio, sheets, archives, other).
    _CHIPS = ((None, "All"), ("text", "Text"), ("image", "Images"),
              ("video", "Videos"), ("pdf", "PDFs"), ("files", "Files"))
    _OWN_CHIP = ("text", "image", "video", "pdf")

    def _build_filter_chips(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        box.set_valign(Gtk.Align.CENTER)
        self._chips: dict = {}
        for key, label in self._CHIPS:
            chip = Gtk.ToggleButton(label=label)
            chip.get_style_context().add_class("chip")
            chip.set_active(key == self._type_filter)
            chip.connect("clicked", lambda _b, k=key: self._on_type_filter(k))
            self._chips[key] = chip
            box.pack_start(chip, False, False, 0)
        return box

    def _on_type_filter(self, key) -> None:
        if getattr(self, "_chip_sync", False):
            return
        self._type_filter = key
        # Re-assert every chip (clicking the active one would toggle it off).
        self._chip_sync = True
        try:
            for k, chip in self._chips.items():
                chip.set_active(k == key)
        finally:
            self._chip_sync = False
        self.reload()

    # -- tab bar ----------------------------------------------------------
    def _build_tabbar(self) -> None:
        """(Re)build the tab row: Recent, Pinned, each custom tab, then +."""
        for child in self.tabbar.get_children():
            self.tabbar.remove(child)
        rows = [("recent", "Recent", None), ("pinned", "★ Pinned", None)]
        for t in tabs.tabs():
            rows.append((t["name"], t["name"], t.get("color")))
        for tab_id, label, color in rows:
            btn = Gtk.ToggleButton()
            btn.get_style_context().add_class("tab")
            btn.set_active(self._tab == tab_id)
            lbl = Gtk.Label()
            if color:
                lbl.set_markup(
                    f'<span foreground="{GLib.markup_escape_text(color)}">●</span> '
                    f'{GLib.markup_escape_text(label)}')
            else:
                lbl.set_text(label)
            btn.add(lbl)
            btn.connect("clicked", self._on_tab_clicked, tab_id)
            if tab_id not in ("recent", "pinned"):
                btn.set_tooltip_text("Right-click to rename, recolor or delete")
                btn.connect("button-press-event", self._on_tab_press, tab_id)
            self.tabbar.pack_start(btn, False, False, 0)
        plus = Gtk.Button(label="+")
        plus.get_style_context().add_class("tab")
        plus.set_tooltip_text("New tab")
        plus.connect("clicked", self._on_create_tab)
        self.tabbar.pack_start(plus, False, False, 0)
        self.tabbar.show_all()

    def _on_tab_clicked(self, _btn, tab_id: str) -> None:
        if self._switching_tab:
            return
        if tab_id == self._tab:
            # Clicking the active tab toggled it off visually; re-assert state.
            self._build_tabbar()
            return
        self._select_tab(tab_id)

    def _on_tab_press(self, btn, event, tab_id: str) -> bool:
        if event.button == 3:  # right-click → management popover
            self._show_tab_mgmt(btn, tab_id)
            return True
        return False

    def _show_tab_mgmt(self, anchor, name: str) -> None:
        pop = Gtk.Popover()
        pop.set_relative_to(anchor)
        pop.get_style_context().add_class("filter-popover")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for setter in (box.set_margin_top, box.set_margin_bottom,
                       box.set_margin_start, box.set_margin_end):
            setter(8)

        rename_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        entry = Gtk.Entry()
        entry.set_text(name)
        entry.connect("activate", lambda _e: self._do_rename(pop, name, entry.get_text()))
        rename_row.pack_start(entry, True, True, 0)
        rn = Gtk.Button(label="Rename")
        rn.connect("clicked", lambda _b: self._do_rename(pop, name, entry.get_text()))
        rename_row.pack_start(rn, False, False, 0)
        box.pack_start(rename_row, False, False, 0)

        swatches = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        for hexc in tabs.PALETTE:
            swatches.pack_start(
                self._swatch(hexc, lambda c=hexc: self._do_recolor(pop, name, c)),
                False, False, 0)
        box.pack_start(swatches, False, False, 0)

        armed = {"v": False}
        delete = Gtk.Button(label=f"Delete “{name}”")
        delete.get_style_context().add_class("danger")

        def on_delete(_b):
            if not armed["v"]:
                armed["v"] = True
                delete.set_label("Click again to confirm")
                return
            self._do_delete(pop, name)
        delete.connect("clicked", on_delete)
        box.pack_start(delete, False, False, 0)

        self._track_popup(pop)
        pop.add(box)
        box.show_all()
        pop.popup()

    def _swatch(self, hexc: str, on_click) -> Gtk.Widget:
        btn = Gtk.Button()
        btn.set_tooltip_text(hexc)
        dot = Gtk.Label()
        dot.set_markup(
            f'<span foreground="{GLib.markup_escape_text(hexc)}" size="x-large">●</span>')
        btn.add(dot)
        btn.get_style_context().add_class("filter-row")
        btn.connect("clicked", lambda _b: on_click())
        return btn

    def _do_rename(self, pop, old: str, new: str) -> None:
        new = (new or "").strip()
        if new and tabs.rename_tab(old, new):
            if self._tab == old:
                self._tab = new
            pop.popdown()
            self._invalidate_cache()
            self._build_tabbar()
            self.reload()

    def _do_recolor(self, pop, name: str, color: str) -> None:
        tabs.set_color(name, color)
        pop.popdown()
        self._build_tabbar()

    def _do_delete(self, pop, name: str) -> None:
        tabs.remove_tab(name)
        if self._tab == name:
            self._tab = "recent"
        pop.popdown()
        self._invalidate_cache()
        self._build_tabbar()
        self.reload()

    def _on_create_tab(self, anchor) -> None:
        pop = Gtk.Popover()
        pop.set_relative_to(anchor)
        pop.get_style_context().add_class("filter-popover")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for setter in (box.set_margin_top, box.set_margin_bottom,
                       box.set_margin_start, box.set_margin_end):
            setter(8)
        title = Gtk.Label(label="New tab")
        title.get_style_context().add_class("title")
        title.set_xalign(0.0)
        box.pack_start(title, False, False, 0)

        entry = Gtk.Entry()
        entry.set_placeholder_text("Tab name")
        box.pack_start(entry, False, False, 0)

        chosen = {"color": tabs.PALETTE[0]}
        swatches = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        marks = {}

        def pick(c):
            chosen["color"] = c
            for hexc, lbl in marks.items():
                lbl.set_visible(hexc == c)
        for hexc in tabs.PALETTE:
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            cell.pack_start(self._swatch(hexc, lambda c=hexc: pick(c)), False, False, 0)
            mark = Gtk.Label(label="✓")
            mark.set_no_show_all(True)
            marks[hexc] = mark
            cell.pack_start(mark, False, False, 0)
            swatches.pack_start(cell, False, False, 0)
        box.pack_start(swatches, False, False, 0)
        pick(tabs.PALETTE[0])

        def create():
            name = entry.get_text().strip()
            if name and tabs.add_tab(name, chosen["color"]):
                self._tab = name
                pop.popdown()
                self._invalidate_cache()
                self._build_tabbar()
                self.reload()
        entry.connect("activate", lambda _e: create())
        btn = Gtk.Button(label="Create")
        btn.connect("clicked", lambda _b: create())
        box.pack_start(btn, False, False, 0)

        self._track_popup(pop)
        pop.add(box)
        box.show_all()
        pick(tabs.PALETTE[0])
        pop.popup()
        entry.grab_focus()

    def _init_layer_shell(self) -> None:
        win = self.window
        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_namespace(win, "clippy")
        # OVERLAY, anchored to the bottom edge + sides: a bottom strip sized to
        # its content that draws *over* the dock. It only covers the bottom
        # region, so the COSMIC top panel and other apps stay fully clickable.
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
        for edge in (
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(win, edge, True)
        # The TOP edge only when the panel catches click-away itself: then the
        # surface spans the screen, transparent except for the strip.
        GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.TOP, not self._focus_dismiss)
        # ON_DEMAND, not EXCLUSIVE: we don't hold a session-wide keyboard grab,
        # so e.g. the COSMIC panel's own right-click menu can still take focus.
        # On most compositors this is the last word on the subject — they focus
        # the surface on map, and re-setting the mode later would only throw
        # that focus away. COSMIC needs more; see _grab_keyboard.
        GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.ON_DEMAND)
        # -1: ignore the dock's exclusive zone and anchor to the true screen
        # edge, so the strip overlaps (covers) the dock rather than sitting above it.
        GtkLayerShell.set_exclusive_zone(win, -1)

    def _set_active_monitor(self) -> None:
        """Place the strip on the monitor the user is actually working on.

        On Wayland a client can't read the global pointer position — GDK reports
        (0, 0) for the core pointer — so get_monitor_at_point() always resolves
        to whichever monitor contains the origin, and pinning the layer surface
        there landed the panel on that one monitor every single time regardless
        of where the cursor was (issue #49). The fix is to *not* pin an output
        on Wayland: with the output left unset the compositor maps the layer
        surface onto the active output (the one with focus / the pointer), which
        is exactly what we want. We only pin explicitly when the pointer
        position is trustworthy (X11), where get_monitor_at_point works.
        """
        try:
            display = Gdk.Display.get_default()
            if display is None:
                return
            # Wayland: leave the output unset so the compositor picks the active
            # one. Querying the pointer here would always yield the origin
            # monitor and defeat the purpose.
            if "wayland" in type(display).__name__.lower():
                return
            monitor = None
            seat = display.get_default_seat()
            pointer = seat.get_pointer() if seat else None
            if pointer is not None:
                _screen, x, y = pointer.get_position()
                monitor = display.get_monitor_at_point(x, y)
            if monitor is None:
                monitor = display.get_primary_monitor() or (
                    display.get_monitor(0) if display.get_n_monitors() else None
                )
            if monitor is not None:
                GtkLayerShell.set_monitor(self.window, monitor)
        except Exception:
            pass

    # -- model / rendering ------------------------------------------------
    def _entries_for_tab(self, query: str):
        """(entries_capped, total) for the active tab + query + type filter.

        Mirrors the macOS _entries_for_tab: Recent = unpinned; Pinned = pinned
        clips NOT in any custom tab; a custom tab = its member ids (re-sorted
        newest-first). The SQL has no type column, so the type filter is applied
        in memory over an over-fetched pool.
        """
        tf = self._type_filter
        if self._tab == "recent" and not tf:
            ents = storage.list_entries(
                query=query, limit=config.DISPLAY_LIMIT, pinned=False)
            return ents, storage.count(pinned=False)

        if self._tab == "recent":
            ents = storage.list_entries(
                query=query, limit=config.MAX_HISTORY, pinned=False)
        elif self._tab == "pinned":
            members = tabs.all_member_ids()
            ents = [e for e in storage.list_entries(
                        query=query, limit=config.MAX_HISTORY, pinned=True)
                    if e.id not in members]
        else:  # custom tab
            ents = [e for e in (storage.get(i)
                                for i in tabs.member_ids(self._tab))
                    if e is not None]
            if query:
                ql = query.lower()
                ents = [e for e in ents
                        if ql in (e.text or "").lower()
                        or ql in (e.filename or "").lower()]
            ents.sort(key=lambda e: e.created_at, reverse=True)
        if tf == "files":
            ents = [e for e in ents
                    if clip_types.type_key(e) not in self._OWN_CHIP]
        elif tf:
            ents = [e for e in ents if clip_types.type_key(e) == tf]
        return ents[:config.DISPLAY_LIMIT], len(ents)

    def _history_sig(self):
        """A cheap fingerprint of what the current view should show — total
        count + newest created_at + the view params. Using latest_created_at()
        (not the newest id) means a re-copied or recovered entry, which is bumped
        to the front via storage.touch / add_file_from_path without changing the
        count or max id, still flips the signature so the panel rebuilds at the
        front instead of keeping the stale order. Mirrors mac_panel._history_sig."""
        try:
            return (self._tab, self.search.get_text().strip(),
                    self._type_filter, storage.count(),
                    storage.latest_created_at())
        except OSError:
            return None

    def reload(self) -> None:
        self._hide_actions()
        query = self.search.get_text().strip()
        pinned = self._tab == "pinned"
        self._build_seq += 1  # supersede any in-flight streamed build
        # Snapshot the state we're about to render so the live-refresh timer
        # only reloads when something actually changed.
        self._last_sig = self._history_sig()

        # Fast path: a fully-built tab is cached — re-pack its tiles instantly
        # (no widget construction, no image decoding). Switching tabs is a
        # frequent action, so this keeps it snappy. Bypassed during search; the
        # cache is dropped whenever the data changes (pin/delete/new copy/open).
        cached = (self._tile_cache.get(self._tab)
                  if not query and not self._type_filter else None)
        if cached is not None:
            self._mount(cached["tiles"], cached["total"],
                        cached["pinned_total"], pinned, query)
            return

        entries, total = self._entries_for_tab(query)
        pinned_total = 0  # tab buttons no longer carry a count (matches macOS)

        self._reset_strip()
        self._update_header(len(entries), total, pinned_total, query)
        if not entries:
            self._mount_empty(pinned)
            return

        if self.empty_label.get_parent() is not None:
            self.strip.remove(self.empty_label)

        # Build only the first screenful now; stream the rest in idle chunks so
        # the window maps immediately instead of after decoding every tile.
        first, rest = entries[:_FIRST_BATCH], entries[_FIRST_BATCH:]
        self._tiles = [self._make_tile(e) for e in first]
        self.strip.show_all()
        self._selected = 0
        self._refresh_selection()

        if rest:
            GLib.idle_add(self._stream_tiles, rest, self._build_seq,
                          total, pinned_total, query)
        else:
            self._cache_current(query, total, pinned_total)

    def _stream_tiles(self, entries, seq, total, pinned_total, query) -> bool:
        if seq != self._build_seq:
            return False  # a newer reload superseded this build
        for entry in entries[:_STREAM_CHUNK]:
            self._tiles.append(self._make_tile(entry))
        self.strip.show_all()
        rest = entries[_STREAM_CHUNK:]
        if rest:
            GLib.idle_add(self._stream_tiles, rest, seq,
                          total, pinned_total, query)
        else:
            self._cache_current(query, total, pinned_total)
        return False

    def _mount(self, tiles, total, pinned_total, pinned, query) -> None:
        """Re-pack an already-built (cached) tile list, instantly."""
        self._reset_strip()
        self._update_header(len(tiles), total, pinned_total, query)
        if not tiles:
            self._mount_empty(pinned)
            return
        if self.empty_label.get_parent() is not None:
            self.strip.remove(self.empty_label)
        self._tiles = tiles
        for tile in tiles:
            self.strip.pack_start(tile, False, False, 0)
        self.strip.show_all()
        self._selected = 0
        self._refresh_selection()

    def _mount_empty(self, pinned: bool) -> None:
        if self._type_filter:
            label = next((l for k, l in self._CHIPS
                          if k == self._type_filter), "matching")
            msg = (f"No {label.lower()} here.\n"
                   "Try another type or clear the filter.")
        elif pinned:
            msg = ("No pinned items yet.\n"
                   "Pin a clip (☆) to keep it here, safe from history cleanup.")
        elif self._tab not in ("recent", "pinned"):
            msg = (f"Nothing in “{self._tab}” yet.\n"
                   "Pin a clip (☆) and choose this tab to add it.")
        else:
            msg = ("Clipboard history is empty.\n"
                   "Copy something and it will appear here.")
        self.empty_label.set_text(msg)
        if self.empty_label.get_parent() is None:
            self.strip.pack_start(self.empty_label, True, True, 0)
        self.strip.show_all()
        self._selected = -1
        self._refresh_selection()

    def _make_tile(self, entry: Entry) -> "Tile":
        tile = Tile(entry, self)
        self.strip.pack_start(tile, False, False, 0)
        return tile

    def _reset_strip(self) -> None:
        # Detach whatever is shown. Cached tiles keep their Python references
        # (in _tile_cache), so removing them here does not destroy them — they
        # can be re-packed instantly on the next switch.
        for child in self.strip.get_children():
            self.strip.remove(child)
        self._tiles = []

    def _update_header(self, shown: int, total: int, pinned_total: int,
                       query: str) -> None:
        """Remember what this view holds; _update_count writes the label."""
        self._count_shown = shown
        self._count_total = total
        self._count_query = query
        if shown < total:
            what = "matches" if query else "clips"
            self.count_label.set_tooltip_text(
                f"The {shown} most recent of {total} {what}. "
                "Search to find older ones.")
        else:
            self.count_label.set_tooltip_text(None)
        self._update_count()

    def _visible_range(self):
        """(first, last), 1-based, of the tiles at least half on screen."""
        n = len(self._tiles)
        if not n:
            return 0, 0
        adj = self.scroller.get_hadjustment()
        left, right = adj.get_value(), adj.get_value() + adj.get_page_size()
        if adj.get_page_size() <= 1:          # not laid out yet
            return 1, n
        seen = []
        for i, tile in enumerate(self._tiles):
            a = tile.get_allocation()
            if a.width <= 1:                  # streamed in, not allocated yet
                continue
            mid = a.x + a.width / 2
            if left <= mid <= right:
                seen.append(i)
        if not seen:
            return 1, n
        return seen[0] + 1, seen[-1] + 1

    def _update_count(self) -> None:
        """'1–8 of 60': tiles on screen, out of the tiles this panel can reach
        (the history total can be far larger; the tooltip says so)."""
        shown = getattr(self, "_count_shown", 0)
        if not shown:
            self.count_label.set_text("")
            return
        noun = "match" if getattr(self, "_count_query", "") else "item"
        plural = "es" if noun == "match" else "s"
        first, last = self._visible_range()
        if first <= 1 and last >= shown:
            self.count_label.set_text(
                f"{shown} {noun}{plural if shown != 1 else ''}")
        else:
            self.count_label.set_text(f"{first}–{last} of {shown}")

    def _cache_current(self, query: str, total: int, pinned_total: int) -> None:
        if not query and not self._type_filter:
            self._tile_cache[self._tab] = {
                "tiles": list(self._tiles),
                "total": total,
                "pinned_total": pinned_total,
            }

    def _invalidate_cache(self) -> None:
        """Drop the per-tab render cache so the next reload rebuilds tiles."""
        self._tile_cache.clear()

    def _refresh_selection(self) -> None:
        for i, tile in enumerate(self._tiles):
            tile.set_selected(i == self._selected)
        self._scroll_to_selected()

    def _scroll_to_selected(self) -> None:
        if not (0 <= self._selected < len(self._tiles)):
            return
        tile = self._tiles[self._selected]

        def do_scroll():
            alloc = tile.get_allocation()
            adj = self.scroller.get_hadjustment()
            page = adj.get_page_size()
            target = alloc.x - (page - alloc.width) / 2
            adj.set_value(max(adj.get_lower(), min(target, adj.get_upper() - page)))
            return False

        GLib.idle_add(do_scroll)

    # -- selection / actions ---------------------------------------------
    def select_tile(self, tile: Tile) -> None:
        if tile in self._tiles:
            self._selected = self._tiles.index(tile)
            self._refresh_selection()

    def _move(self, delta: int) -> None:
        if not self._tiles:
            return
        self._selected = max(0, min(self._selected + delta, len(self._tiles) - 1))
        self._refresh_selection()

    def activate_selected(self) -> None:
        if 0 <= self._selected < len(self._tiles):
            self.paste_entry(self._tiles[self._selected].entry)

    def paste_entry(self, entry: Entry, mode: str = "auto") -> None:
        """Load an entry back onto the clipboard, then close.

        mode: 'auto' (respect the always-plain-text setting), 'plain', 'rich'.
        """
        if not self._restore_to_clipboard(entry, mode):
            # A recover that fails has to say so. Swallowing it meant the panel
            # closed, the tile jumped to the front as if it had worked, and the
            # next paste quietly produced whatever was on the clipboard before —
            # indistinguishable from Clippy having done nothing at all.
            from . import notify
            notify.send("Couldn't put that back on the clipboard.", "Clippy")
            return
        from . import telemetry
        telemetry.count("pastes")
        # Recover-to-front: a recovered clip jumps back to position 1 so it's
        # where you'd expect it next time the panel opens.
        try:
            storage.touch(entry.id)
        except OSError:
            pass
        self.hide()

    def _restore_to_clipboard(self, entry: Entry, mode: str) -> bool:
        """Put ``entry`` back on the clipboard. False if it couldn't be done."""
        from . import keeper
        return keeper.put_back(entry, mode)

    def show_context_menu(self, entry: Entry, _event=None) -> None:
        """Populate and reveal the inline action bar for an entry."""
        for child in self.action_bar.get_children():
            self.action_bar.remove(child)

        title = Gtk.Label(label="Image" if entry.is_image else "Text")
        title.get_style_context().add_class("action-label")
        self.action_bar.pack_start(title, False, False, 0)

        def add(label, cb, danger=False):
            b = Gtk.Button(label=label)
            ctx = b.get_style_context()
            ctx.add_class("action-btn")
            if danger:
                ctx.add_class("danger")
            b.connect("clicked", lambda _b: cb())
            self.action_bar.pack_start(b, False, False, 0)

        if entry.is_image:
            add("Paste", lambda: self.paste_entry(entry))
        else:
            add("Paste", lambda: self.paste_entry(entry, "auto"))
            add("Copy as plain text", lambda: self.paste_entry(entry, "plain"))
            if entry.has_formatting:
                add("Copy with formatting", lambda: self.paste_entry(entry, "rich"))
        add("Unpin" if entry.pinned else "Pin", lambda: self.pin_entry(entry.id))
        from . import exclusions, sources
        if entry.source_app and not sources.is_self(entry.source_app):
            app = sources.display(entry.source_app)
            if exclusions.rule_for(entry.source_app):
                add(f"Stop excluding {app['name']}",
                    lambda: self._set_exclusion(app, None))
            else:
                add(f"Exclude {app['name']}…", lambda: self.confirm_exclude(entry, app))
        add("Delete", lambda: self.confirm_delete(entry), danger=True)

        cancel = Gtk.Button(label="✕")
        cancel.get_style_context().add_class("action-btn")
        cancel.set_tooltip_text("Close menu")
        cancel.connect("clicked", lambda _b: self._hide_actions())
        self.action_bar.pack_end(cancel, False, False, 0)

        self.action_bar.show_all()

    def confirm_delete(self, entry: Entry) -> None:
        """Ask before deleting, in a pop-up next to the tile (a popover: it
        opens above this layer-shell panel, which a dialog window cannot).
        Same words and default as macOS: Return deletes, Esc cancels."""
        self._hide_actions()
        tile = self.select_tile_for(entry.id)
        anchor = getattr(tile, "del_btn", None) or tile
        if anchor is None:
            return
        pop = Gtk.Popover()
        pop.set_relative_to(anchor)
        pop.set_position(Gtk.PositionType.TOP)
        pop.get_style_context().add_class("filter-popover")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for setter in (box.set_margin_top, box.set_margin_bottom,
                       box.set_margin_start, box.set_margin_end):
            setter(12)
        q = Gtk.Label(label="Delete this clip?", xalign=0.0)
        q.get_style_context().add_class("action-label")
        box.pack_start(q, False, False, 0)
        why = Gtk.Label(label="It will be removed from your history.", xalign=0.0)
        why.get_style_context().add_class("hint-text")
        box.pack_start(why, False, False, 0)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(6)
        cancel = Gtk.Button(label="Cancel")
        cancel.get_style_context().add_class("action-btn")
        cancel.connect("clicked", lambda _b: pop.popdown())
        delete = Gtk.Button(label="Delete")
        delete.get_style_context().add_class("action-btn")
        delete.get_style_context().add_class("danger")

        def do_delete(_b):
            pop.popdown()
            self.delete_entry(entry.id)

        delete.connect("clicked", do_delete)
        buttons.pack_start(cancel, False, False, 0)
        buttons.pack_start(delete, False, False, 0)
        box.pack_start(buttons, False, False, 0)
        self._track_popup(pop)
        pop.add(box)
        box.show_all()
        pop.popup()
        delete.grab_focus()          # Return deletes, like the Mac's OK

    def confirm_exclude(self, entry: Entry, app: dict) -> None:
        """Ask how to treat copies from this clip's app (exclusions.py), in a
        pop-up next to the tile, like Delete."""
        from . import exclusions
        self._hide_actions()
        tile = self.select_tile_for(entry.id)
        if tile is None:
            return
        pop = Gtk.Popover()
        pop.set_relative_to(tile)
        pop.set_position(Gtk.PositionType.TOP)
        pop.get_style_context().add_class("filter-popover")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for setter in (box.set_margin_top, box.set_margin_bottom,
                       box.set_margin_start, box.set_margin_end):
            setter(12)
        q = Gtk.Label(label=f"Exclude copies from {app['name']}?", xalign=0.0)
        q.get_style_context().add_class("action-label")
        box.pack_start(q, False, False, 0)
        for mode, label in exclusions.MODES:
            why = Gtk.Label(xalign=0.0)
            why.set_markup(f"<b>{GLib.markup_escape_text(label)}</b>: "
                           f"{GLib.markup_escape_text(exclusions.MODE_HELP[mode])}")
            why.set_line_wrap(True)
            why.set_max_width_chars(48)
            why.get_style_context().add_class("hint-text")
            box.pack_start(why, False, False, 0)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(6)
        cancel = Gtk.Button(label="Cancel")
        cancel.get_style_context().add_class("action-btn")
        cancel.connect("clicked", lambda _b: pop.popdown())
        buttons.pack_start(cancel, False, False, 0)
        for mode, label in exclusions.MODES:
            b = Gtk.Button(label=label)
            b.get_style_context().add_class("action-btn")
            b.connect("clicked", lambda _b, m=mode: (pop.popdown(),
                                                    self._set_exclusion(app, m)))
            buttons.pack_start(b, False, False, 0)
        box.pack_start(buttons, False, False, 0)
        self._track_popup(pop)
        pop.add(box)
        box.show_all()
        pop.popup()

    def _set_exclusion(self, app: dict, mode) -> None:
        from . import exclusions
        exclusions.set_rule(app["id"], app["name"], mode)
        self._hide_actions()

    def select_tile_for(self, entry_id: int):
        for i, tile in enumerate(self._tiles):
            if tile.entry.id == entry_id:
                self._selected = i
                self._refresh_selection()
                return tile
        return None

    def _hide_actions(self) -> None:
        self.action_bar.hide()

    def _on_backdrop_click(self, _widget, _event) -> bool:
        # A click anywhere but the strip itself: that is the click-away, and it
        # stops here rather than reaching whatever is underneath — the price of
        # reading the click ourselves instead of asking the compositor.
        self.hide()
        return True

    def _on_focus_out(self, _widget, _event) -> bool:
        # Click-away dismissal: when the strip loses keyboard focus (you clicked
        # the desktop panel, another window, or the desktop), retract. Ignore the
        # brief focus settle right after showing, and any focus we lost to one of
        # our own popovers.
        #
        # Only where losing focus actually means the user clicked away. On
        # wlroots it does not: focus-follows-mouse and window activation take it
        # for reasons the user never asked for (the panel vanished as the mouse
        # crossed a window), while clicking the window that already had it moves
        # no focus at all (the panel stayed put). _on_backdrop_click reads those
        # clicks directly instead.
        if not self._focus_dismiss or self._popup_depth:
            return False
        if self._visible and (time.monotonic() - self._shown_at) > 0.25:
            self.hide()
        return False

    # -- popovers ---------------------------------------------------------
    def _track_popup(self, pop) -> None:
        """Keep the panel up while one of its own popovers is.

        A modal Gtk.Popover takes the keyboard grab, and wlroots compositors
        hand that over by sending our layer surface a focus-out -- which
        _on_focus_out reads as a click-away and retracts the panel out from
        under the menu the user just opened. On Hyprland that made the tab
        picker unusable: click the star, the picker appears, the panel closes
        under it before you can choose a list. cosmic-comp does not move the
        grab that way, which is why this never showed up there.

        So suppress dismissal while a popover is up, and on the desktops that
        need an explicit grab, take the keyboard back when it closes -- else the
        panel goes on running without the focus it needs and can never be
        dismissed by clicking away again (see _grab_keyboard).
        """
        pop.connect("show", self._on_popup_shown)
        pop.connect("closed", self._on_popup_closed)

    def _on_popup_shown(self, _pop) -> None:
        self._popup_depth += 1

    def _on_popup_closed(self, _pop) -> None:
        self._popup_depth = max(0, self._popup_depth - 1)
        if self._popup_depth or not self._visible:
            return
        # Re-arm the settle window so the focus blip as the popover gives its
        # grab back is not read as a click-away, and reclaim the keyboard the
        # same way show() does — on the desktops that need it asked for.
        self._shown_at = time.monotonic()
        self._grab_keyboard()

    def delete_entry(self, entry_id: int) -> None:
        storage.delete(entry_id)
        self._invalidate_cache()
        prev = self._selected
        self.reload()
        if self._tiles:
            self._selected = min(prev, len(self._tiles) - 1)
            self._refresh_selection()

    def pin_entry(self, entry_id: int, anchor=None) -> None:
        """Toggle an entry's tab membership (mirrors macOS _toggle_membership).

        - On the Pinned tab: unpin it.
        - On a custom tab it belongs to: remove it from that tab (stays pinned).
        - Otherwise: pin it. If custom tabs exist and we have a widget to anchor
          a menu to, offer a destination picker (Pinned + each custom tab);
          else just pin.
        """
        if self._tab == "pinned":
            self._set_pinned(entry_id, False)
        elif (self._tab not in ("recent", "pinned")
                and self._tab in tabs.tabs_for(entry_id)):
            tabs.unassign(entry_id, self._tab)
        elif tabs.tab_names() and anchor is not None:
            self._show_tab_picker(anchor, entry_id)
            return  # the picker performs the change + reload
        else:
            self._add_to(entry_id, "pinned")
        self._invalidate_cache()
        self.reload()

    @staticmethod
    def _set_pinned(entry_id: int, flag: bool) -> None:
        entry = storage.get(entry_id)
        if entry is not None and bool(entry.pinned) != bool(flag):
            storage.toggle_pin(entry_id)

    def _add_to(self, entry_id: int, dest: str) -> None:
        # Tab members are also pinned so retention protects them.
        self._set_pinned(entry_id, True)
        if dest != "pinned":
            tabs.assign(entry_id, dest)

    def _show_tab_picker(self, anchor, entry_id: int) -> None:
        pop = Gtk.Popover()
        pop.set_relative_to(anchor)
        pop.get_style_context().add_class("filter-popover")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for setter in (box.set_margin_top, box.set_margin_bottom,
                       box.set_margin_start, box.set_margin_end):
            setter(6)
        dests = [("pinned", "★ Pinned", None)]
        dests += [(t["name"], t["name"], t.get("color")) for t in tabs.tabs()]
        for dest, label, color in dests:
            row = Gtk.Button()
            row.get_style_context().add_class("filter-row")
            lbl = Gtk.Label()
            if color:
                lbl.set_markup(
                    f'<span foreground="{GLib.markup_escape_text(color)}">●</span> '
                    f'{GLib.markup_escape_text(label)}')
            else:
                lbl.set_text(label)
            lbl.set_xalign(0.0)
            row.add(lbl)
            row.connect("clicked", self._on_picker_pick, pop, entry_id, dest)
            box.pack_start(row, False, False, 0)
        self._track_popup(pop)
        pop.add(box)
        box.show_all()
        pop.popup()

    def _on_picker_pick(self, _btn, pop, entry_id: int, dest: str) -> None:
        pop.popdown()
        self._add_to(entry_id, dest)
        self._invalidate_cache()
        self.reload()

    def pin_selected(self) -> None:
        if 0 <= self._selected < len(self._tiles):
            self.pin_entry(self._tiles[self._selected].entry.id)

    def delete_selected(self) -> None:
        if 0 <= self._selected < len(self._tiles):
            self.confirm_delete(self._tiles[self._selected].entry)

    # -- key handling -----------------------------------------------------
    def _on_key(self, _widget, event) -> bool:
        keyval = event.keyval
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)

        if keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.activate_selected()
            return True
        if keyval in (Gdk.KEY_Left, Gdk.KEY_Up):
            self._move(-1)
            return True
        if keyval in (Gdk.KEY_Right, Gdk.KEY_Down):
            self._move(1)
            return True
        if keyval == Gdk.KEY_Home:
            self._selected = 0 if self._tiles else -1
            self._refresh_selection()
            return True
        if keyval == Gdk.KEY_End:
            self._selected = len(self._tiles) - 1
            self._refresh_selection()
            return True
        if keyval == Gdk.KEY_Delete:
            self.delete_selected()
            return True
        if ctrl and keyval in (Gdk.KEY_p, Gdk.KEY_P):
            self.pin_selected()
            return True
        if ctrl and Gdk.KEY_1 <= keyval <= Gdk.KEY_9:
            idx = keyval - Gdk.KEY_1
            if idx < len(self._tiles):
                self._selected = idx
                self.activate_selected()
            return True
        return False  # let typing flow to the search entry

    def _reset_to_history(self) -> None:
        # If the active tab is a custom one that was deleted elsewhere, fall
        # back to Recent; otherwise keep the user's place across reopens.
        # Every opening starts on Recent: a tab picked last time is not where
        # the next copy lands, so reopening there hid the newest clips.
        self._tab = "recent"
        self._build_tabbar()

    def _select_tab(self, tab: str) -> None:
        if tab == self._tab:
            return
        self._switching_tab = True
        try:
            self._tab = tab
            self.search.set_text("")
        finally:
            self._switching_tab = False
        self._build_tabbar()
        self.reload()

    def _on_search(self, _entry) -> None:
        if not self._switching_tab:
            self.reload()

    def _on_settings(self, _btn) -> None:
        self.hide()
        self._controller.open_settings()

    # -- show / hide ------------------------------------------------------
    def show(self) -> None:
        self._controller.refresh_theme()
        self._set_active_monitor()
        self._reset_to_history()
        # Rebuild from scratch on open: new clips may have been copied (and
        # retention may have pruned old ones) since the panel was last shown.
        self._invalidate_cache()
        self.reload()
        self._grab_keyboard()
        self.window.show_all()
        self._hide_actions()  # show_all reveals it; keep hidden until invoked
        from . import telemetry
        telemetry.count("panel_opens")
        self._visible = True
        self._shown_at = time.monotonic()
        self.search.grab_focus()
        self._start_refresh_timer()

    def _grab_keyboard(self) -> None:
        """Make sure the keyboard reaches the panel, however it was opened.

        On COSMIC, ON_DEMAND alone works for the global shortcut but NOT for the
        tray menu — cosmic-comp won't hand focus to a layer surface mapped from
        a menu, leaving the panel stuck (Escape, click-away and search all need
        focus). EXCLUSIVE makes the grab unconditional; _relax_keyboard drops
        back to ON_DEMAND a moment later so a real click elsewhere can still
        move focus away and dismiss us (_on_focus_out).

        On wlroots that same dance is what left the panel deaf: changing the
        interactivity makes the compositor re-evaluate focus and give it to the
        window under the panel, costing us the keyboard we had on map. There we
        ask for nothing and leave the mode exactly as _init_layer_shell set it —
        the panel is focused when it maps, and clicking it focuses it again.
        """
        if not self._focus_dismiss:
            return
        GtkLayerShell.set_keyboard_mode(
            self.window, GtkLayerShell.KeyboardMode.EXCLUSIVE
        )
        GLib.timeout_add(180, self._relax_keyboard)

    def _relax_keyboard(self) -> bool:
        # Drop back to ON_DEMAND so click-away dismissal works again. This fires
        # inside the _on_focus_out settle window (0.25s), so if the mode change
        # momentarily blips focus it's ignored rather than self-dismissing.
        if self._visible:
            GtkLayerShell.set_keyboard_mode(
                self.window, GtkLayerShell.KeyboardMode.ON_DEMAND
            )
        return False

    def hide(self) -> None:
        self._stop_refresh_timer()
        self._hide_actions()
        self.window.hide()
        self.search.set_text("")
        self._visible = False

    # -- live refresh while open ------------------------------------------
    def _start_refresh_timer(self) -> None:
        if self._refresh_source is None:
            self._refresh_source = GLib.timeout_add(600, self._refresh_tick)

    def _stop_refresh_timer(self) -> None:
        if self._refresh_source is not None:
            GLib.source_remove(self._refresh_source)
            self._refresh_source = None

    def _refresh_tick(self) -> bool:
        # Runs only while the panel is open; reload (preserving the selected
        # tile + search text) when a clip arrives from a peer or a local copy.
        if not self._visible:
            self._refresh_source = None
            return False  # stop the timer
        try:
            if self._history_sig() != self._last_sig:
                self._reload_preserving_selection()
        except Exception:
            pass
        return True  # keep ticking

    def _reload_preserving_selection(self) -> None:
        prev = self._selected
        # The DB changed, so any cached tab tiles are stale.
        self._invalidate_cache()
        self.reload()
        if self._tiles and prev > 0:
            self._selected = min(prev, len(self._tiles) - 1)
            self._refresh_selection()

    # -- background file thumbnails ---------------------------------------
    def _warm_file_thumb(self, path: str, key: str, mime: str, ext: str) -> None:
        """Render a file's thumbnail off the UI thread; when it lands, rebuild so
        the type card is replaced by the preview. Deduped per key."""
        import os
        import threading
        if key in self._thumb_pending:
            return
        self._thumb_pending.add(key)
        out = str(config.THUMB_DIR / f"{os.path.basename(key)}.png")

        def work():
            ok = _generate_file_thumb(path, out, mime, ext)
            GLib.idle_add(self._thumb_ready, key, ok)

        threading.Thread(target=work, daemon=True).start()

    def _thumb_ready(self, key: str, ok: bool) -> bool:
        self._thumb_pending.discard(key)
        # Coalesce a burst of finished thumbs into a single rebuild while open.
        if ok and self._visible and not self._thumb_reload_scheduled:
            self._thumb_reload_scheduled = True
            GLib.timeout_add(250, self._do_thumb_reload)
        return False

    def _do_thumb_reload(self) -> bool:
        self._thumb_reload_scheduled = False
        if self._visible:
            # Cached thumbs now short-circuit the warm path, so this won't loop.
            self._reload_preserving_selection()
        return False

    def toggle(self) -> None:
        self.hide() if self._visible else self.show()

    def handle_command(self, command: str) -> bool:
        if command == "toggle":
            self.toggle()
        elif command == "show":
            self.show()
        elif command == "hide":
            self.hide()
        elif command == "refresh":
            if self._visible:
                self._invalidate_cache()
                self.reload()
        return False
