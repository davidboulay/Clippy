"""The Clippy settings window (a normal, skip-taskbar GTK window).

Exposes: open-at-login, copy sound, always-paste-as-plain-text, history
retention with auto-delete, a clear-history action, a shortcut picker that
writes the desktop's binding directly, and an About section showing the version
with a "check for updates" button (GitHub Releases).
"""
from __future__ import annotations

import os
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")  # else an unversioned Gdk import can grab GTK4
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, PangoCairo  # noqa: E402

from . import config, settings, setup, sound, storage, updates

# Links out of the app. Website links carry UTM tags so Google Analytics can
# tell visits from Clippy apart (source=clippy, medium=app, one campaign each).
_UTM = "utm_source=clippy&utm_medium=app"
WEBSITE_URL = ("https://davidboulay.com/apps/clippy/?" + _UTM
               + "&utm_campaign=settings_about&utm_content=website")
GITHUB_URL = f"https://github.com/{updates.REPO}"
ISSUES_URL = GITHUB_URL + "/issues"


def clip_guide_url(route: str) -> str:
    """The illustrated Clip install guide, at the TestFlight or AltStore part."""
    return ("https://davidboulay.com/apps/clippy/install-clip/?" + _UTM
            + f"&utm_campaign=iphone_setup&utm_content={route}#{route}")

_MOD_KEYS = {
    Gdk.KEY_Super_L, Gdk.KEY_Super_R, Gdk.KEY_Control_L, Gdk.KEY_Control_R,
    Gdk.KEY_Alt_L, Gdk.KEY_Alt_R, Gdk.KEY_Shift_L, Gdk.KEY_Shift_R,
    Gdk.KEY_Meta_L, Gdk.KEY_Meta_R, Gdk.KEY_ISO_Level3_Shift,
    Gdk.KEY_Hyper_L, Gdk.KEY_Hyper_R,
}


def _mods_from_state(state) -> list:
    mods = []
    if state & (Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.MOD4_MASK):
        mods.append("Super")
    if state & Gdk.ModifierType.CONTROL_MASK:
        mods.append("Ctrl")
    if state & Gdk.ModifierType.MOD1_MASK:
        mods.append("Alt")
    if state & Gdk.ModifierType.SHIFT_MASK:
        mods.append("Shift")
    return mods


def _combo_text(mods: list, key: str) -> str:
    shown_key = key.upper() if len(key) == 1 else key
    return "+".join(list(mods) + [shown_key]) if key else "Not set"


def _ago(ts) -> str:
    import time
    secs = max(0, int(time.time() - (ts or 0)))
    if secs < 90:
        return "just now" if secs < 5 else f"{secs} s ago"
    if secs < 5400:
        return f"{secs // 60} min ago"
    if secs < 172800:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} days ago"


def _app_icon(size: int):
    from gi.repository import GdkPixbuf
    for path in (config.ICON_PATH, config.BUNDLED_ICON):
        try:
            if path.exists():
                return GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
        except Exception:
            continue
    return None


def _qr_pixbuf(text: str, scale: int = 5):
    """A QR code of ``text`` as a GdkPixbuf, via qrencode; None without it."""
    import shutil
    import subprocess
    exe = shutil.which("qrencode")
    if not exe:
        return None
    try:
        p = subprocess.run([exe, "-t", "PNG", "-s", str(scale), "-m", "2", "-o", "-", text],
                           capture_output=True, timeout=5)
        if p.returncode != 0 or not p.stdout:
            return None
        from gi.repository import GdkPixbuf
        loader = GdkPixbuf.PixbufLoader.new_with_type("png")
        loader.write(p.stdout)
        loader.close()
        return loader.get_pixbuf()
    except Exception:
        return None


class Badge(Gtk.Label):
    """The circle around a step number or a sub-point letter. A label centers
    its line box, which leaves room under the baseline for descenders, so a
    digit or a capital sits a little high in a small circle. This draws the
    glyph centered on its ink instead; the CSS still draws the circle."""

    def do_draw(self, cr):
        ctx = self.get_style_context()
        w, h = self.get_allocated_width(), self.get_allocated_height()
        Gtk.render_background(ctx, cr, 0, 0, w, h)
        Gtk.render_frame(ctx, cr, 0, 0, w, h)
        layout = self.create_pango_layout(self.get_text())
        ink, _logical = layout.get_pixel_extents()
        Gdk.cairo_set_source_rgba(cr, ctx.get_color(ctx.get_state()))
        cr.move_to((w - ink.width) / 2 - ink.x, (h - ink.height) / 2 - ink.y)
        PangoCairo.show_layout(cr, layout)
        return True


def _accent_icon(name, size, widget=None):
    """One of Clippy's line icons (icons/symbolic/<name>.svg) in the theme's
    accent colour. Loaded directly, not through the icon theme: GTK's
    symbolic recolouring fills every shape, which turns outlines into blobs."""
    from gi.repository import GdkPixbuf
    from . import theme as _theme
    try:
        accent = _theme._palette(_theme.resolve_dark())["accent"]
        if not str(accent).startswith("#"):
            nums = [int(float(x)) for x in str(accent).split("(")[1].split(")")[0].split(",")[:3]]
            accent = "#%02x%02x%02x" % tuple(nums)
        svg = (config.PACKAGE_ROOT / "icons" / "symbolic" / f"{name}.svg").read_text()
        svg = svg.replace("#bebebe", accent)
        scale = widget.get_scale_factor() if widget is not None else 1
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.set_size(size * scale, size * scale)
        loader.write(svg.encode())
        loader.close()
        pix = loader.get_pixbuf()
        if scale > 1:
            surf = Gdk.cairo_surface_create_from_pixbuf(pix, scale, None)
            return Gtk.Image.new_from_surface(surf)
        return Gtk.Image.new_from_pixbuf(pix)
    except Exception:
        return Gtk.Image()


class ScanAnimation(Gtk.DrawingArea):
    """A phone that scans a QR code, on a loop: it lifts, the viewfinder
    finds the code, a scan line sweeps it, and the "Open in Shortcuts" banner
    drops in. Drawn with cairo, so it needs no image files and follows the
    window's scale."""

    PERIOD = 3.2  # seconds per loop

    def __init__(self, accent=(0.35, 0.55, 0.98)):
        super().__init__()
        self.set_size_request(150, 250)
        self._accent = accent
        import random
        rnd = random.Random(7)
        self._grid = [[rnd.random() < 0.5 for _ in range(9)] for _ in range(9)]
        self._t0 = None
        self._tick = self.add_tick_callback(self._on_tick)
        self.connect("draw", self._draw)
        self.connect("destroy", lambda *_: self.remove_tick_callback(self._tick))

    def _on_tick(self, _w, clock):
        now = clock.get_frame_time() / 1e6
        if self._t0 is None:
            self._t0 = now
        self._t = (now - self._t0) % self.PERIOD
        self.queue_draw()
        return True

    @staticmethod
    def _rrect(cr, x, y, w, h, r):
        import math
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw(self, _w, cr):
        import math
        t = getattr(self, "_t", 0.0)
        p = t / self.PERIOD
        W, H = self.get_allocated_width(), self.get_allocated_height()
        bob = math.sin(p * 2 * math.pi) * 4
        pw, ph = 120, 230
        x0, y0 = (W - pw) / 2, (H - ph) / 2 + bob
        # body and screen
        self._rrect(cr, x0, y0, pw, ph, 22)
        cr.set_source_rgb(0.12, 0.12, 0.13)
        cr.fill_preserve()
        cr.set_source_rgb(0.42, 0.42, 0.45)
        cr.set_line_width(2)
        cr.stroke()
        sx, sy, sw, shh = x0 + 7, y0 + 7, pw - 14, ph - 14
        self._rrect(cr, sx, sy, sw, shh, 16)
        cr.set_source_rgb(0.05, 0.05, 0.06)
        cr.fill()
        self._rrect(cr, x0 + pw / 2 - 18, y0 + 12, 36, 9, 4.5)  # island
        cr.set_source_rgb(0, 0, 0)
        cr.fill()
        # the code in the viewfinder, getting into focus
        focus = min(1.0, p / 0.25)
        q = 62
        qx, qy = sx + (sw - q) / 2, sy + 62
        cr.set_source_rgba(1, 1, 1, 0.35 + 0.65 * focus)
        cr.rectangle(qx - 5, qy - 5, q + 10, q + 10)
        cr.fill()
        cell = q / 9
        cr.set_source_rgb(0.05, 0.05, 0.06)
        for r, row in enumerate(self._grid):
            for c, on in enumerate(row):
                finder = (r < 3 and c < 3) or (r < 3 and c > 5) or (r > 5 and c < 3)
                if finder:
                    edge = r in (0, 2, 6, 8) or c in (0, 2, 6, 8)
                    on = edge or (r in (1, 7) and c in (1, 7))
                if on:
                    cr.rectangle(qx + c * cell, qy + r * cell, cell + 0.3, cell + 0.3)
        cr.fill()
        # viewfinder corners
        ar, ag, ab = (1.0, 0.8, 0.0)
        cr.set_source_rgb(ar, ag, ab)
        cr.set_line_width(3)
        m, L = 12, 12
        for cx, cy, dx, dy in ((qx - m, qy - m, 1, 1), (qx + q + m, qy - m, -1, 1),
                               (qx - m, qy + q + m, 1, -1), (qx + q + m, qy + q + m, -1, -1)):
            cr.move_to(cx, cy + dy * L)
            cr.line_to(cx, cy)
            cr.line_to(cx + dx * L, cy)
        cr.stroke()
        # the scan line sweeps once
        if 0.25 <= p < 0.6:
            k = (p - 0.25) / 0.35
            ly = qy - 4 + k * (q + 8)
            r_, g_, b_ = self._accent
            grad_h = 14
            import cairo
            g = cairo.LinearGradient(0, ly - grad_h, 0, ly)
            g.add_color_stop_rgba(0, r_, g_, b_, 0)
            g.add_color_stop_rgba(1, r_, g_, b_, 0.45)
            cr.set_source(g)
            cr.rectangle(qx - 6, ly - grad_h, q + 12, grad_h)
            cr.fill()
            cr.set_source_rgb(r_, g_, b_)
            cr.rectangle(qx - 6, ly - 1, q + 12, 2.5)
            cr.fill()
        # the banner drops in
        if p >= 0.6:
            k = min(1.0, (p - 0.6) / 0.12)
            by = sy + 26 - (1 - k) * 30
            self._rrect(cr, sx + 6, by, sw - 12, 26, 9)
            cr.set_source_rgba(0.95, 0.95, 0.97, k)
            cr.fill()
            cr.set_source_rgba(0.1, 0.1, 0.12, k)
            cr.select_font_face("Sans", 0, 1)
            cr.set_font_size(9.5)
            txt = "Open in Shortcuts"
            ext = cr.text_extents(txt)
            cr.move_to(sx + sw / 2 - ext.width / 2 - ext.x_bearing, by + 17)
            cr.show_text(txt)
            # a tap on it
            if p > 0.8:
                k2 = (p - 0.8) / 0.2
                cr.set_source_rgba(1, 1, 1, 0.55 * (1 - k2))
                cr.arc(sx + sw / 2, by + 13, 6 + 16 * k2, 0, 2 * math.pi)
                cr.fill()
        # caption under the code
        cr.set_source_rgba(1, 1, 1, 0.55)
        cr.select_font_face("Sans", 0, 0)
        cr.set_font_size(9)
        txt = "Camera"
        ext = cr.text_extents(txt)
        cr.move_to(sx + sw / 2 - ext.width / 2 - ext.x_bearing, sy + shh - 18)
        cr.show_text(txt)
        return False


class Dropdown(Gtk.MenuButton):
    """A drop-down list: a button with the current choice and a chevron, and
    a popover with one row per choice and a check on the current one. It
    replaces GtkComboBoxText, whose menu (with scroll arrows) looked out of
    place. Same calls as the combo it replaces: append(), set_active_id(),
    get_active_id(), and connect("changed", cb) with cb(dropdown)."""

    def __init__(self):
        super().__init__()
        self.get_style_context().add_class("dropdown")
        self._items = []
        self._active = None
        self._cbs = []
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._label = Gtk.Label(xalign=0.0)
        box.pack_start(self._label, True, True, 0)
        box.pack_end(Gtk.Image.new_from_icon_name("pan-down-symbolic", Gtk.IconSize.MENU),
                     False, False, 0)
        self.add(box)
        self._pop = Gtk.Popover()
        self._pop.get_style_context().add_class("dropdown-popover")
        self._list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for m in ("top", "bottom", "start", "end"):
            getattr(self._list, f"set_margin_{m}")(6)
        self._pop.add(self._list)
        self.set_popover(self._pop)

    def append(self, item_id, label):
        self._items.append((item_id, label))
        row = Gtk.Button()
        row.get_style_context().add_class("dropdown-row")
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        h.pack_start(Gtk.Label(label=label, xalign=0.0), True, True, 0)
        check = Gtk.Image.new_from_icon_name("object-select-symbolic", Gtk.IconSize.MENU)
        check.set_no_show_all(True)
        h.pack_end(check, False, False, 0)
        row.add(h)
        row._check = check
        row.connect("clicked", lambda _b: (self._pop.popdown(), self._pick(item_id)))
        self._list.pack_start(row, False, False, 0)
        self._list.show_all()
        self._sync()

    def connect(self, signal, cb, *args):
        if signal == "changed":
            self._cbs.append((cb, args))
            return 0
        return super().connect(signal, cb, *args)

    def _pick(self, item_id):
        if item_id == self._active:
            return
        self.set_active_id(item_id)
        for cb, args in self._cbs:
            cb(self, *args)

    def set_active_id(self, item_id):
        if item_id is None or not any(i == item_id for i, _l in self._items):
            return False
        self._active = item_id
        self._sync()
        return True

    def get_active_id(self):
        return self._active

    def _sync(self):
        self._label.set_text(next((l for i, l in self._items if i == self._active), ""))
        for row, (i, _l) in zip(self._list.get_children(), self._items):
            row._check.set_visible(i == self._active)


class FirewallCard:
    """A firewall is dropping one of our ports: say so, and fix it.

    Two ways out, side by side, because the first can fail on a given desktop
    (no polkit agent, password prompt dismissed, an unusual firewall setup):

    * "Allow on my network" runs the rule as root through pkexec: one password
      prompt, nothing to type.
    * "Copy command" puts the exact same command on the clipboard to paste into
      a terminal. After a copy the card re-reads the rules every few seconds and
      disappears by itself once the port is open.

    Success is judged by re-reading the rules (``recheck``), never by the exit
    code alone.
    """

    _POLL_SECONDS = 3
    _POLL_FOR = 600          # stop watching after 10 minutes

    def __init__(self, block, title: str, desc: str, recheck, on_fixed=None):
        from . import firewall
        self.block = block
        self._recheck = recheck
        self._on_fixed = on_fixed
        self._poll = None
        self._poll_until = 0.0
        self._checking = False

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.get_style_context().add_class("fw-card")
        t = Gtk.Label(label=title)
        t.set_xalign(0.0)
        t.get_style_context().add_class("fw-title")
        card.pack_start(t, False, False, 0)
        d = Gtk.Label(label=desc)
        d.set_xalign(0.0)
        d.set_line_wrap(True)
        d.get_style_context().add_class("settings-desc")
        card.pack_start(d, False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if firewall.can_elevate():
            allow_btn = Gtk.Button(label="Allow on my network")
            allow_btn.get_style_context().add_class("normal-btn")
            allow_btn.set_tooltip_text("Asks for your password, then runs:\n"
                                       + block.shell.replace("sudo ", ""))
            allow_btn.connect("clicked", self._on_allow)
            row.pack_start(allow_btn, False, False, 0)
        copy_btn = Gtk.Button(label="Copy command")
        copy_btn.get_style_context().add_class("normal-btn")
        copy_btn.set_tooltip_text(block.shell)
        copy_btn.connect("clicked", self._on_copy)
        row.pack_start(copy_btn, False, False, 0)
        card.pack_start(row, False, False, 0)

        self.status = Gtk.Label(label="")
        self.status.set_xalign(0.0)
        self.status.set_line_wrap(True)
        self.status.get_style_context().add_class("settings-desc")
        self.status.set_no_show_all(True)     # no empty line until there's news
        card.pack_start(self.status, False, False, 0)
        self.widget = card

    def _say(self, text: str) -> None:
        self.status.set_text(text)
        self.status.show()

    def _on_copy(self, _btn):
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(self.block.shell, -1)
        self._say("Copied. Paste it into a terminal and enter your password. "
                  "This card goes away by itself once the port is open.")
        self._watch()

    def _on_allow(self, btn):
        from . import firewall
        btn.set_sensitive(False)
        self._say("Waiting for your password…")

        def work():
            err = firewall.allow(self.block)
            still = self._recheck() if err is None else self.block
            GLib.idle_add(self._allow_done, btn, err, still)

        threading.Thread(target=work, daemon=True).start()

    def _allow_done(self, btn, err, still):
        if err is None and still is None:
            self._fixed()
        else:
            btn.set_sensitive(True)
            self._say(f"Didn't work: {err or 'the port still looks closed'}. "
                      "Use Copy command and paste it into a terminal instead.")
        return False

    def _watch(self):
        import time
        self._poll_until = time.time() + self._POLL_FOR
        if self._poll is None:
            self._poll = GLib.timeout_add_seconds(self._POLL_SECONDS, self._tick)

    def _tick(self):
        import time
        if not self.widget.get_visible() or time.time() > self._poll_until:
            self._poll = None
            return False
        if not self._checking:
            self._checking = True

            def work():
                still = self._recheck()
                GLib.idle_add(self._tick_done, still)

            threading.Thread(target=work, daemon=True).start()
        return True

    def _tick_done(self, still):
        self._checking = False
        if still is None and self.widget.get_visible():
            self._fixed()
        return False

    def _fixed(self):
        if self._poll is not None:
            GLib.source_remove(self._poll)
            self._poll = None
        self.widget.hide()
        if self._on_fixed is not None:
            self._on_fixed()


class SettingsWindow:
    def __init__(self, controller):
        self._controller = controller
        self._capturing = False

        self.window = Gtk.Window(title="Clippy Settings")
        self.window.set_icon_name("clippy")
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        self.window.set_resizable(True)
        self.window.set_default_size(860, min(640, self._screen_cap()))
        self.window.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        self.window.connect("delete-event", lambda *_: (self.hide(), True)[1])
        # A modal sheet blocks every window of its group. Without a group of
        # its own that is the whole app, the clipboard panel included: its
        # tiles couldn't be clicked while a sheet was open (2026-12-20).
        self._group = Gtk.WindowGroup()
        self._group.add_window(self.window)
        self.window.connect("key-press-event", self._on_key)

        self._build()
        self._fit_height()

    def _fit_height(self):
        """Open tall enough for the longest page, so no page scrolls by a
        few rows; still capped to what fits on the smallest screen."""
        width = 860 - 200      # the window less the sidebar
        need = 0
        for sc in self._stack.get_children():
            page = sc.get_child()
            if isinstance(page, Gtk.Viewport):
                page = page.get_child()
            if page is None:
                continue
            page.show_all()
            need = max(need, page.get_preferred_height_for_width(width)[1])
        self._natural_height = need
        self.window.set_default_size(860, min(max(640, need + 4), self._screen_cap()))

    # -- layout helpers -------------------------------------------------
    # The window is a sidebar of pages; each page is a title and grouped
    # cards of rows (label and description on the left, the control on the
    # right), in the manner of macOS System Settings.
    def _page(self, key, title, icon, desc=None):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        page.get_style_context().add_class("settings-page")
        t = Gtk.Label(label=title)
        t.set_xalign(0.0)
        t.get_style_context().add_class("page-title")
        page.pack_start(t, False, False, 0)
        if desc:
            d = Gtk.Label(label=desc)
            d.set_xalign(0.0)
            d.set_line_wrap(True)
            d.get_style_context().add_class("page-desc")
            page.pack_start(d, False, False, 4)
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.set_overlay_scrolling(False)
        sc.get_style_context().add_class("settings-scroll")
        sc.add(page)
        self._stack.add_named(sc, key)

        row = Gtk.ListBoxRow()
        row.set_name(key)
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        h.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU), False, False, 0)
        h.pack_start(Gtk.Label(label=title, xalign=0.0), True, True, 0)
        row.add(h)
        self._nav.add(row)
        return page

    def _heading(self, page, text, button=None):
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        h.get_style_context().add_class("card-heading")
        lbl = Gtk.Label(label=text)
        lbl.set_xalign(0.0)
        h.pack_start(lbl, True, True, 0)
        if button is not None:
            h.pack_end(button, False, False, 0)
        page.pack_start(h, False, False, 0)
        return h

    def _step_heading(self, page, n, text):
        """A section heading with its step number in an accent badge."""
        h = self._heading(page, text)
        num = Badge(label=str(n))
        num.get_style_context().add_class("step-num")
        num.get_style_context().add_class("heading-num")
        num.set_valign(Gtk.Align.CENTER)
        h.pack_start(num, False, False, 0)
        h.reorder_child(num, 0)
        h.get_children()[1].set_hexpand(False)
        return h

    def _card(self, page, heading=None, button=None):
        if heading:
            self._heading(page, heading, button)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.get_style_context().add_class("card")
        page.pack_start(card, False, False, 0)
        return card

    def _add(self, card, widget):
        """Put one row in a card, with a hairline above all but the first."""
        if card.get_children():
            sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            sep.get_style_context().add_class("card-sep")
            card.pack_start(sep, False, False, 0)
        widget.get_style_context().add_class("card-row")
        card.pack_start(widget, False, False, 0)
        return widget

    def _row(self, card, label, desc=None, control=None, icon=None, letter=None):
        """A card row; returns its description label (to update it later).
        ``icon`` names a symbolic icon shown in an accent tile on the left.
        ``letter`` marks a sub-point (A, B) in an outlined circle before it."""
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        if letter:
            mark = Badge(label=letter)
            mark.get_style_context().add_class("sub-num")
            mark.set_valign(Gtk.Align.CENTER)
            row.pack_start(mark, False, False, 0)
        if icon:
            tile = Gtk.Box()
            tile.get_style_context().add_class("row-icon")
            tile.set_valign(Gtk.Align.CENTER)
            img = _accent_icon(icon, 20, self.window)
            tile.pack_start(img, True, True, 0)
            row.pack_start(tile, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_valign(Gtk.Align.CENTER)
        name = Gtk.Label(label=label)
        name.set_xalign(0.0)
        name.get_style_context().add_class("settings-label")
        text.pack_start(name, False, False, 0)
        d = Gtk.Label(label=desc or "")
        d.set_xalign(0.0)
        d.set_line_wrap(True)
        d.get_style_context().add_class("settings-desc")
        text.pack_start(d, False, False, 0)
        if not desc:
            d.set_no_show_all(True)
        row.pack_start(text, True, True, 0)
        if control is not None:
            control.set_valign(Gtk.Align.CENTER)
            row.pack_end(control, False, False, 0)
        self._add(card, row)
        return d

    def _footnote(self, page, text=""):
        lbl = Gtk.Label(label=text)
        lbl.set_xalign(0.0)
        lbl.set_line_wrap(True)
        lbl.get_style_context().add_class("card-note")
        # An empty note takes no room; it appears when something sets text.
        lbl.set_no_show_all(True)
        lbl.set_visible(bool(text))
        lbl.connect("notify::label", lambda l, _p: l.set_visible(bool(l.get_text())))
        page.pack_start(lbl, False, False, 0)
        return lbl

    @staticmethod
    def _button(label, cb, kind="normal-btn", tip=None):
        b = Gtk.Button(label=label)
        b.get_style_context().add_class(kind)
        if tip:
            b.set_tooltip_text(tip)
        b.connect("clicked", cb)
        return b

    def _open_url(self, url):
        Gtk.show_uri_on_window(self.window, url, Gdk.CURRENT_TIME)

    def _switch_row(self, card, label, desc, active, on_toggle):
        sw = Gtk.Switch()
        sw.set_active(active)
        sw.connect("notify::active", lambda s, _p: on_toggle(s.get_active()))
        self._row(card, label, desc, sw)
        return sw

    # -- sync section -----------------------------------------------------
    def _build_sync_section(self, page, prefs):
        from . import sync as sync_mod
        card = self._card(page, "This computer")
        self._switch_row(
            card, "Sync clipboard over LAN",
            "Encrypted sync with paired devices on your network. "
            "Restart Clippy after changing this.",
            bool(prefs.get("sync_enabled")), self._on_sync_enabled,
        )
        if not sync_mod.sync_available():
            self._row(card, "Not available", sync_mod.missing_packages_hint())
            return
        engine = getattr(self._controller, "sync", None)
        if engine is None:
            self._sync_status_lbl = self._footnote(
                page, "Turn sync on, then restart Clippy to pair devices.")
            return

        st = engine.status()
        self._row(card, "This device", f"{st['device']}  ·  {st['fingerprint']}")

        # Pairing and every clip from a peer arrive inbound. A firewall that
        # drops them leaves this page looking healthy, so say it here, where
        # the user is about to pair, with a way to act on it.
        self._fw_card = self._build_firewall_card()
        if self._fw_card is not None:
            page.pack_start(self._fw_card, False, False, 0)

        pair = self._card(page, "Pair a device")
        self._row(pair, "Show a code here",
                  "Then type it on the other device within 2 minutes.",
                  self._button("Show pairing code", self._on_show_code))
        entry_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._sync_entry = Gtk.Entry()
        self._sync_entry.set_placeholder_text("6-digit code")
        self._sync_entry.set_max_length(6)
        self._sync_entry.set_width_chars(10)
        self._sync_entry.connect("activate", self._on_pair_clicked)
        entry_box.pack_start(self._sync_entry, False, False, 0)
        entry_box.pack_start(self._button("Pair", self._on_pair_clicked), False, False, 0)
        self._row(pair, "Or enter a code from the other device", None, entry_box)
        self._code_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._code_box.get_style_context().add_class("code-box")
        self._code_box.set_no_show_all(True)
        self._code_lbl = Gtk.Label()
        self._code_lbl.get_style_context().add_class("code-digits")
        self._code_box.pack_start(self._code_lbl, False, False, 0)
        self._code_hint = Gtk.Label()
        self._code_hint.set_line_wrap(True)
        self._code_hint.set_justify(Gtk.Justification.CENTER)
        self._code_hint.get_style_context().add_class("settings-desc")
        self._code_box.pack_start(self._code_hint, False, False, 0)
        page.pack_start(self._code_box, False, False, 0)
        self._sync_status_lbl = self._footnote(page)

        # Per-device list: one row each (online dot, name, Unpair), rebuilt by
        # _refresh_peers().
        self._peers_box = self._card(page, "Paired devices")
        self._sync_check_lbl = self._footnote(page)

        opts = self._card(page, "Options")
        self._sync_size = Dropdown()
        self._size_opts = [("128 MB", 128), ("256 MB", 256), ("512 MB", 512),
                           ("1 GB", 1024), ("2 GB", 2048)]
        cur_mb = int(settings.get("sync_max_bytes")) // (1024 * 1024)
        for label, mb in self._size_opts:
            self._sync_size.append(str(mb), label)
        self._sync_size.set_active_id(str(min(self._size_opts, key=lambda o: abs(o[1] - cur_mb))[1]))
        self._sync_size.connect("changed", self._on_sync_size)
        self._row(opts, "Largest image or file to sync",
                  "Bigger clips stay on this computer.", self._sync_size)
        self._refresh_peers()

    # -- firewall card ---------------------------------------------------
    def _build_firewall_card(self):
        """The sync port's firewall card, or None when nothing blocks."""
        from . import firewall
        b = firewall.hint_block()
        self._fw_block = b
        if b is None:
            return None

        def fixed():
            self._fw_block = None
            self._sync_status_lbl.set_text(
                "Firewall rule added: pairing and incoming clips now work.")

        card = FirewallCard(
            b, f"⚠  {b.name} is blocking sync",
            f"Your other devices can't connect to this one on TCP {b.port}, "
            f"so pairing fails and their clips never arrive. Allow it from "
            f"{b.scope}.",
            recheck=lambda: firewall.hint_block(b.port), on_fixed=fixed)
        return card.widget

    # -- iPhone bridge ----------------------------------------------------
    def _note(self, box, text, markup=False):
        lbl = Gtk.Label()
        if markup:
            lbl.set_markup(text)
        else:
            lbl.set_text(text)
        lbl.set_xalign(0.0)
        lbl.set_line_wrap(True)
        lbl.get_style_context().add_class("settings-desc")
        box.pack_start(lbl, False, False, 0)
        return lbl

    def _shortcuts_notice(self, page, bridge):
        """For someone who already linked an iPhone: some shared shortcuts
        changed (iphone.SHORTCUTS_REV), so the ones on the phone are old.
        Shown until closed. A new install gets the new ones and no notice."""
        from . import iphone
        show, store = iphone.shortcuts_notice(
            settings.get("shortcuts_rev_seen"), bridge.has_phones())
        if store is not None:
            settings.set_value("shortcuts_rev_seen", store)
        if not show:
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.get_style_context().add_class("notice-card")
        title = Gtk.Label(label="Three shortcuts changed: install them again")
        title.set_xalign(0.0)
        title.get_style_context().add_class("mini-title")
        box.pack_start(title, False, False, 0)
        names = ", ".join(f"<b>{GLib.markup_escape_text(iphone.SHORTCUTS[i][0])}</b>"
                          for i in iphone.SHORTCUTS_RENEWED)
        box.pack_start(self._text(
            f"{names}. The new ones show their banner without sound, and stop "
            "trying to send while this computer is off. On the iPhone, delete "
            "the old three, then scan the new codes."), False, False, 0)

        def close(_b):
            settings.set_value("shortcuts_rev_seen", iphone.SHORTCUTS_REV)
            box.hide()
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.pack_start(self._button(
            "Show the new codes…",
            lambda _b: self._open_sheet("renew", direct=True), "primary-btn"),
            False, False, 0)
        row.pack_start(self._button("Close", close), False, False, 0)
        box.pack_start(row, False, False, 2)
        page.pack_start(box, False, False, 0)

    def _build_iphone_section(self, page):
        """Your iPhones, the connection, and optional automatic sending.

        Adding an iPhone happens in a sheet (see _open_sheet): install four
        shortcuts, scan one code, done; automatic sending is a later, optional
        step because it needs the Clip app."""
        bridge = getattr(self._controller, "bridge", None)
        if bridge is not None:
            self._shortcuts_notice(page, bridge)
        if bridge is None:
            self._footnote(page, "The iPhone bridge failed to start. Restart Clippy.")
            return

        from . import firewall

        def fw_fixed():
            self._iphone_fw = None
            self._iphone_msg.set_text("Firewall rule added: your iPhone can connect.")

        b = firewall.iphone_block()
        self._iphone_fw = b
        if b is not None:
            card = FirewallCard(
                b, f"⚠  {b.name} would block your iPhone",
                f"Your iPhone can't reach this computer on TCP {b.port} until the "
                f"firewall allows it from {b.scope}.",
                recheck=firewall.iphone_block, on_fixed=fw_fixed)
            page.pack_start(card.widget, False, False, 0)

        # The setup reads as three numbered steps: link a device, Back Tap,
        # then the optional automatic sending.
        self._step_heading(page, 1, "Link your iPhone or iPad")
        self._iphone_box = self._card(page)
        self._iphone_msg = self._footnote(page)

        # Part of the setup, not optional: without it, sending or getting a
        # clip means opening the Shortcuts app every time.
        self._step_heading(page, 2, "Send and get with Back Tap")
        quick = self._card(page)
        self._row(quick, "Back Tap",
                  "Tap the back of the iPhone twice to send, three times to get. "
                  "On an iPad: Control Center or a widget.",
                  self._button("Show the steps",
                               lambda _b: self._open_sheet("sbt", direct=True)),
                  icon="clippy-backtap-symbolic")

        # Optional and secondary: hidden until a device is linked, and drawn
        # apart from the main setup (no card fill, a dashed edge, a pill).
        opt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        opt.set_no_show_all(True)
        self._auto_section = opt
        page.pack_start(opt, False, False, 0)
        # Two directions, set up independently: each is its own numbered
        # section, built like sections 1 and 2 (heading, then one card).
        def direction(number, title):
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            head.get_style_context().add_class("card-heading")
            head.get_style_context().add_class("optional-heading")
            num = Badge(label=number)
            num.get_style_context().add_class("step-num")
            num.get_style_context().add_class("heading-num")
            num.set_valign(Gtk.Align.CENTER)
            head.pack_start(num, False, False, 0)
            pill = Gtk.Label(label="Optional")
            pill.get_style_context().add_class("pill")
            head.pack_start(pill, False, False, 0)
            head.pack_start(Gtk.Label(label=title, xalign=0.0), False, False, 0)
            opt.pack_start(head, False, False, 0)
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            card.get_style_context().add_class("card")
            card.get_style_context().add_class("card-optional")
            opt.pack_start(card, False, False, 0)
            return card
        auto = direction("3", "Automatic: iPhone to this computer")
        # The three buttons share one width, so the column lines up.
        same = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)

        def sized(btn):
            same.add_widget(btn)
            return btn
        self._row(auto, "Every iPhone copy arrives here",
                  "Copy on the iPhone, paste here, on any Wi‑Fi this computer is "
                  "on. Needs the free Clip app and shortcut 5.",
                  sized(self._button("Set up…",
                                     lambda _b: self._open_sheet("s3a", direct=True))),
                  icon="clippy-autosend-symbolic", letter="A")
        # Its companion: without it, the iPhone tries to send while this
        # computer is off. Named by what it does; the hotspot is a side benefit.
        self._bt_row_btn = sized(self._button(
            "Set up…", lambda _b: self._open_sheet("tether", direct=True)))
        self._bt_row_desc = self._row(
            auto, "Skip sending when this computer is off", " ",
            self._bt_row_btn, icon="clippy-bluetooth-symbolic", letter="B")
        auto = direction("4", "Automatic: this computer to iPhone")
        self._row(auto, "Every copy here arrives on the iPhone",
                  "Copy here, paste on the iPhone a few seconds later, while it is "
                  "on this computer's network. Needs the free ntfy app and shortcut 6.",
                  sized(self._button("Set up…",
                                     lambda _b: self._open_sheet("push", direct=True))),
                  icon="clippy-autoreceive-symbolic")
        # Where the shortcuts reach this computer: information, not a step,
        # so a quiet line at the end rather than a card between the steps.
        self._iphone_where = self._footnote(page)
        self._iphone_where.set_margin_top(18)
        self._sheet = None
        self._refresh_iphones()

    def _add_device_row(self):
        btn = Gtk.Button()
        btn.get_style_context().add_class("add-row")
        h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        h.pack_start(Gtk.Image.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON),
                     False, False, 0)
        h.pack_start(Gtk.Label(label="Add iPhone or iPad…", xalign=0.0), True, True, 0)
        btn.add(h)
        btn.connect("clicked", lambda _b: self._open_sheet("s1"))
        return btn

    # -- Add iPhone sheet ---------------------------------------------------
    # s1 install the four shortcuts -> s2 link (Cancel until linked) -> sbt
    # Back Tap (part of the setup) -> optional s3a install Clip -> s3b scan
    # shortcut 5.
    def _qr_cell(self, name, url, number, scale=3):
        cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        pix = _qr_pixbuf(url, scale=scale)
        if pix is not None:
            cell.pack_start(Gtk.Image.new_from_pixbuf(pix), False, False, 0)
        lbl = Gtk.Label()
        lbl.set_markup(f"<b>{number}.</b> <a href=\"{GLib.markup_escape_text(url)}\">"
                       f"{GLib.markup_escape_text(name)}</a>")
        lbl.set_line_wrap(True)
        lbl.set_justify(Gtk.Justification.CENTER)
        lbl.set_max_width_chars(16)
        lbl.set_tooltip_text(url)
        lbl.get_style_context().add_class("qr-name")
        cell.pack_start(lbl, False, False, 0)
        return cell

    def _qr_picker(self, shortcuts):
        """One large code at a time: the shortcuts as a list on the left, the
        chosen one's code on the right. Several codes side by side were too
        close: the Camera kept reading a neighbour (seen on a real iPhone)."""
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        box.set_halign(Gtk.Align.CENTER)
        picks = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        picks.set_valign(Gtk.Align.CENTER)
        codes = Gtk.Stack()
        codes.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        buttons = []

        def choose(i):
            codes.set_visible_child_name(str(i))
            for j, b in enumerate(buttons):
                ctx = b.get_style_context()
                (ctx.add_class if j == i else ctx.remove_class)("selected")
            nxt.set_visible(i < len(shortcuts) - 1)
            nxt._target = i + 1

        for i, (name, url) in enumerate(shortcuts):
            b = Gtk.Button()
            b.get_style_context().add_class("qr-pick")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            num = Badge(label=str(i + 1))
            num.get_style_context().add_class("step-num")
            row.pack_start(num, False, False, 0)
            row.pack_start(Gtk.Label(label=name, xalign=0.0), True, True, 0)
            b.add(row)
            b.connect("clicked", lambda _b, i=i: choose(i))
            picks.pack_start(b, False, False, 0)
            buttons.append(b)
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            pix = _qr_pixbuf(url, scale=5)
            if pix is not None:
                cell.pack_start(Gtk.Image.new_from_pixbuf(pix), False, False, 0)
            lbl = Gtk.Label()
            lbl.set_markup(f"<a href=\"{GLib.markup_escape_text(url)}\">"
                           f"{GLib.markup_escape_text(name)}</a>")
            lbl.set_tooltip_text(url)
            lbl.get_style_context().add_class("qr-name")
            cell.pack_start(lbl, False, False, 0)
            codes.add_named(cell, str(i))
        nxt = self._button("Next shortcut ›", lambda b: choose(b._target), "link-btn")
        picks.pack_start(nxt, False, False, 8)
        box.pack_start(picks, False, False, 0)
        box.pack_start(codes, False, False, 0)
        choose(0)
        nxt.set_no_show_all(False)
        return box

    @staticmethod
    def _text(markup, cls="settings-desc"):
        lbl = Gtk.Label()
        lbl.set_markup(markup)
        lbl.set_xalign(0.0)
        lbl.set_line_wrap(True)
        lbl.set_max_width_chars(70)
        lbl.get_style_context().add_class(cls)
        return lbl

    def _mini_card(self, title, desc, button=None, logo=None, tag=None):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.get_style_context().add_class("mini-card")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        if logo is not None:
            head.pack_start(logo, False, False, 0)
        t = Gtk.Label(label=title)
        t.set_xalign(0.0)
        t.set_line_wrap(True)
        t.get_style_context().add_class("mini-title")
        head.pack_start(t, False, False, 0)
        if tag:
            pill = Gtk.Label(label=tag)
            pill.get_style_context().add_class("pill")
            pill.set_valign(Gtk.Align.CENTER)
            head.pack_start(pill, False, False, 0)
        box.pack_start(head, False, False, 0)
        box.pack_start(self._text(GLib.markup_escape_text(desc)), False, False, 0)
        if button is not None:
            button.set_halign(Gtk.Align.START)
            box.pack_start(button, False, False, 2)
        return box

    def _quiet_card(self, app, automation):
        """The iPhone settings that work, as tested on 2026-12-20. Quiet: each
        automatic copy otherwise shows up to three notifications (the app's
        trigger, "automation ran", the shortcut's own result); the trigger
        has to stay allowed. Locked: a copy arrived on a locked iPhone with
        the shortcuts allowed to run when locked, and with only Banners
        checked for ntfy (Lock Screen and Notification Center unchecked)."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.get_style_context().add_class("mini-card")
        t = Gtk.Label(label="iPhone settings")
        t.set_xalign(0.0)
        t.get_style_context().add_class("mini-title")
        box.pack_start(t, False, False, 0)
        for line in (
                f"<b>Settings › Notifications › {app}</b>: turn off <b>Sounds</b>. "
                "Leave <b>Allow Notifications</b> on, with <b>Immediate "
                "Delivery</b>: the notification is what starts the automation.",
                f"<b>Shortcuts › Automation › {automation}</b>: turn off "
                "<b>Notify When Run</b>.",
                "<b>To work while the iPhone is locked</b>: in each Clippy "
                "shortcut, tap <b>ⓘ</b> › <b>Privacy</b> and turn on <b>Allow "
                f"Running When Locked</b>. {app} doesn't need <b>Lock Screen</b> "
                "checked."):
            box.pack_start(self._text(line), False, False, 0)
        shot = self._guide_image("locked-privacy.png", 300)   # where that switch is
        if shot is not None:
            shot.set_halign(Gtk.Align.START)
            box.pack_start(shot, False, False, 2)
        return box

    def _steps(self, steps):
        """Numbered steps, each a big number, a line of text and, optionally,
        the path to tap as a row of chips (Settings › Accessibility › …)."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for i, step in enumerate(steps, 1):
            markup, path = step[0], step[1]
            extra = step[2] if len(step) > 2 else None   # a widget in the step
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            num = Badge(label=str(i))
            num.get_style_context().add_class("step-num")
            num.set_valign(Gtk.Align.START)
            row.pack_start(num, False, False, 0)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            col.pack_start(self._text(markup), False, False, 0)
            if path:
                chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                for j, part in enumerate(path):
                    if j:
                        sep = Gtk.Label(label="›")
                        sep.get_style_context().add_class("settings-desc")
                        chips.pack_start(sep, False, False, 0)
                    c = Gtk.Label(label=part)
                    c.get_style_context().add_class("path-chip")
                    chips.pack_start(c, False, False, 0)
                col.pack_start(chips, False, False, 0)
            if extra is not None:
                col.pack_start(extra, False, False, 0)
            row.pack_start(col, True, True, 0)
            box.pack_start(row, False, False, 0)
        return box

    @staticmethod
    def _guide_image(name, width):
        """A picture from clippy/guide/, scaled to ``width``; None if missing."""
        from gi.repository import GdkPixbuf
        try:
            pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                str(config.PACKAGE_ROOT / "guide" / name), width, -1, True)
        except Exception:
            return None
        img = Gtk.Image.new_from_pixbuf(pix)
        img.get_style_context().add_class("guide-shot")
        return img

    @staticmethod
    def _logo(name, size=36):
        """A bundled brand logo (icons/<name>.png), or None if it's missing."""
        from gi.repository import GdkPixbuf
        path = config.PACKAGE_ROOT / "icons" / f"{name}.png"
        try:
            pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
        except Exception:
            return None
        return Gtk.Image.new_from_pixbuf(pix)

    def _open_sheet(self, step, phone=None, direct=False):
        """Open the Add iPhone sheet at ``step``. ``phone`` (a status row)
        reopens the link code of an iPhone already in the list; ``direct``
        means the automatic-sending steps were opened on their own."""
        from . import iphone
        if self._sheet is not None:
            self._sheet["win"].present()
            return
        win = Gtk.Window(title="Add iPhone" if phone is None else "Link again")
        win.set_transient_for(self.window)
        self._group.add_window(win)
        win.set_modal(True)
        win.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        win.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        win.set_resizable(False)
        win.set_skip_taskbar_hint(True)
        sh = {"win": win, "pid": phone["id"] if phone else None,
              "name": phone["name"] if phone else "", "created": False,
              "existing": phone is not None, "direct": direct, "linked": False}
        self._sheet = sh

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.get_style_context().add_class("sheet")
        body.set_size_request(600, -1)
        win.add(body)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sh["title"] = Gtk.Label(xalign=0.0)
        sh["title"].get_style_context().add_class("sheet-title")
        top.pack_start(sh["title"], True, True, 0)
        sh["dots"] = Gtk.Label()
        sh["dots"].get_style_context().add_class("sheet-dots")
        top.pack_end(sh["dots"], False, False, 0)
        body.pack_start(top, False, False, 0)
        stack = Gtk.Stack()
        # No fade while the window opens: it would first show page 1 (the
        # shortcut codes) and fade to the page asked for. Fades start below,
        # once the right page is up.
        stack.set_transition_type(Gtk.StackTransitionType.NONE)
        stack.set_vhomogeneous(False)
        stack.set_interpolate_size(True)
        sh["stack"] = stack
        body.pack_start(stack, True, True, 0)

        def footer(page, left=(), right=()):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.set_margin_top(8)
            for w in left:
                row.pack_start(w, False, False, 0)
            for w in reversed(right):
                row.pack_end(w, False, False, 0)
            page.pack_end(row, False, False, 0)

        def vbox():
            return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        # -- s1: name + the four shortcuts
        s1 = vbox()
        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        nl = Gtk.Label(label="Name")
        nl.get_style_context().add_class("settings-label")
        name_row.pack_start(nl, False, False, 0)
        sh["entry"] = Gtk.Entry()
        sh["entry"].set_placeholder_text("e.g. David's iPhone")
        sh["entry"].set_max_length(60)
        sh["entry"].connect("activate", lambda _e: self._sheet_next())
        name_row.pack_start(sh["entry"], True, True, 0)
        s1.pack_start(name_row, False, False, 0)
        s1.pack_start(self._text(
            "<b>Install the four shortcuts, one by one.</b> Scan the code with the "
            "iPhone's Camera and tap <b>Add Shortcut</b>, then click <b>Next shortcut</b>. "
            "Keep their names: they call each other by name. No other app needed."),
            False, False, 0)
        s1.pack_start(self._qr_picker(iphone.SHORTCUTS[:4]), False, False, 4)
        sh["s1msg"] = self._text("", "danger")
        s1.pack_start(sh["s1msg"], False, False, 0)
        footer(s1, right=(self._button("Cancel", lambda _b: self._sheet_cancel()),
                          self._button("Next: link it", lambda _b: self._sheet_next(),
                                       "primary-btn")))
        stack.add_named(s1, "s1")

        # -- s2: the link code, then the result
        s2 = vbox()
        sh["s2text"] = self._text(
            "Scan this code with the iPhone's Camera, then tap <b>Open in Shortcuts</b>. "
            "Scanning it in <b>Clippy Link</b> works too.")
        s2.pack_start(sh["s2text"], False, False, 0)
        sh["qr"] = Gtk.Image()
        qrrow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=28)
        qrrow.set_halign(Gtk.Align.CENTER)
        sh["anim"] = ScanAnimation()
        sh["anim"].set_valign(Gtk.Align.CENTER)
        qrrow.pack_start(sh["anim"], False, False, 0)
        qrrow.pack_start(sh["qr"], False, False, 0)
        s2.pack_start(qrrow, False, False, 0)
        hint = self._text("If the iPhone says it can't find Clippy Link, go back and "
                          "install the shortcuts first.")
        hint.get_style_context().add_class("settings-desc")
        hint.set_justify(Gtk.Justification.CENTER)
        hint.set_halign(Gtk.Align.CENTER)
        s2.pack_start(hint, False, False, 0)
        sh["s2hint"] = hint
        pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pill.set_halign(Gtk.Align.CENTER)
        pill.get_style_context().add_class("status-pill")
        pill.get_style_context().add_class("pending")
        sh["dot"] = Gtk.Label(label="●")
        sh["dot"].get_style_context().add_class("status-dot")
        pill.pack_start(sh["dot"], False, False, 0)
        sh["status"] = Gtk.Label(label="Waiting for the iPhone…")
        sh["status"].set_line_wrap(True)
        pill.pack_start(sh["status"], False, False, 0)
        sh["pill"] = pill
        s2.pack_start(pill, False, False, 0)

        def pulse():
            if self._sheet is not sh:
                return False
            ctx = pill.get_style_context()
            if ctx.has_class("pending"):
                sh["dot"].set_opacity(0.35 if sh["dot"].get_opacity() > 0.7 else 1.0)
            else:
                sh["dot"].set_opacity(1.0)
            return True
        GLib.timeout_add(600, pulse)
        sh["copy"] = self._button(
            "Copy link text", self._on_sheet_copy,
            tip="What the QR code holds, for a phone that can't scan it. "
                "It contains the key: keep it private.")
        sh["copy"].set_halign(Gtk.Align.CENTER)
        s2.pack_start(sh["copy"], False, False, 0)
        linked = vbox()
        linked.pack_start(self._text(
            "<b>One last step: Back Tap.</b> Without it, sending or getting a clip "
            "means opening the Shortcuts app every time. With it, you tap the back "
            "of the iPhone. It takes a minute in the iPhone's Settings."),
            False, False, 0)
        sh["linkedbox"] = linked
        s2.pack_start(linked, False, False, 0)
        sh["back2"] = self._button("Back", lambda _b: self._sheet_go("s1"))
        sh["cancel2"] = self._button(
            "Cancel", lambda _b: self._sheet_cancel(),
            tip="Closes this. An iPhone added here and not linked yet is removed.")
        sh["done2"] = self._button("Done", lambda _b: self._sheet_close(), "primary-btn")
        sh["next2"] = self._button("Next: Back Tap", lambda _b: self._sheet_go("sbt"),
                                   "primary-btn")
        footer(s2, left=(sh["back2"],), right=(sh["cancel2"], sh["done2"], sh["next2"]))
        stack.add_named(s2, "s2")

        # -- s3a: install Clip, two routes
        s3a = vbox()
        s3a.pack_start(self._text(
            "<b>A. Install the Clip app</b> on the iPhone, one of two ways. Each "
            "guide shows every screen."), False, False, 0)
        # Two routes as tabs, AltStore first: it's Clip's main home, while the
        # TestFlight build is a beta.
        routes = Gtk.Stack()
        routes.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        routes.add_titled(self._mini_card(
            "AltStore",
            "Clip's main home. AltStore PAL in the EU, Japan and Brazil installs "
            "like a normal app. Elsewhere, AltStore Classic needs a Mac, and Clip "
            "must be refreshed from it every 7 days.",
            self._button("Step-by-step guide →",
                         lambda _b: self._open_url(clip_guide_url("altstore")),
                         "link-btn"),
            self._logo("altstore")), "altstore", "AltStore · recommended")
        routes.add_titled(self._mini_card(
            "TestFlight",
            "Clip's beta, free and in every country. The invitation is on the "
            "developer's Patreon. Each beta build works 90 days, then you install "
            "the next one.",
            self._button("Step-by-step guide →",
                         lambda _b: self._open_url(clip_guide_url("testflight")),
                         "link-btn"),
            self._logo("testflight")), "testflight", "TestFlight · beta")
        switcher = Gtk.StackSwitcher()
        switcher.set_stack(routes)
        switcher.set_halign(Gtk.Align.START)
        switcher.get_style_context().add_class("segmented")
        s3a.pack_start(switcher, False, False, 0)
        s3a.pack_start(routes, False, False, 0)
        s3a.pack_start(self._text(
            "Then open Clip and accept its setup screens (<b>Add Shortcut</b>, "
            "<b>Hide Alerts</b>). Needs iOS 27 or later."), False, False, 0)
        sh["back3a"] = self._button("Back", lambda _b: self._sheet_go("sbt"))
        footer(s3a, left=(sh["back3a"],),
               right=(self._button("Close" if direct else "Cancel",
                                   lambda _b: self._sheet_close()),
                      self._button("Clip is installed", lambda _b: self._sheet_go("s3b"),
                                   "primary-btn")))
        stack.add_named(s3a, "s3a")

        # -- sbt: Back Tap, step by step
        sbt = vbox()
        sbt.pack_start(self._steps([
            ("On the iPhone, open the Settings app:", ["Settings"]),
            ("Go to <b>Back Tap</b>:", ["Accessibility", "Touch", "Back Tap"]),
            ("Tap <b>Double Tap</b>. Scroll to the end of the list and choose "
             "<b>Send to Clippy</b>, under <i>Shortcuts</i>.", None),
            ("Go back. Tap <b>Triple Tap</b> and choose <b>Get from Clippy</b>.", None),
            ("Try it: copy some text on the iPhone, then tap the back of the iPhone "
             "twice. The text appears in Clippy.", None),
        ]), False, False, 0)
        shot = self._guide_image("backtap.png", 300)   # how it looks when done
        if shot is not None:
            shot.set_halign(Gtk.Align.CENTER)
            sbt.pack_start(shot, False, False, 0)
        note = self._text(
            "<b>iPad, or no Back Tap?</b> Run the two shortcuts from Control Center "
            "(swipe down, tap <b>+</b>, <b>Add a Control</b>, <b>Shortcuts</b>), from "
            "the Action button, or from a Home Screen widget.")
        note.get_style_context().add_class("settings-desc")
        sbt.pack_start(note, False, False, 0)
        sh["sbt_opt"] = self._mini_card(
            "Every iPhone copy arrives here",
            "Everything you copy on the iPhone arrives here by itself. Needs the "
            "free Clip app. You can also set it up later in iOS sync settings.",
            self._button("Set up…", lambda _b: self._sheet_go("s3a")),
            tag="Optional")
        sh["sbt_opt"].set_no_show_all(True)
        sbt.pack_start(sh["sbt_opt"], False, False, 0)
        sh["backbt"] = self._button("Back", lambda _b: self._sheet_go("s2"))
        footer(sbt, left=(sh["backbt"],),
               right=(self._button("Done", lambda _b: self._sheet_close(),
                                   "primary-btn"),))
        stack.add_named(sbt, "sbt")

        # -- renew: the shortcuts that changed, for someone updating
        rn = vbox()
        rn.pack_start(self._text(
            "On the iPhone, delete the old shortcut first (touch and hold it, "
            "<b>Delete</b>). Then scan its code with the Camera and tap <b>Add "
            "Shortcut</b>. Keep the names. Back Tap and the automations keep "
            "working: they find the shortcuts by name."), False, False, 0)
        rn.pack_start(self._qr_picker(
            [iphone.SHORTCUTS[i] for i in iphone.SHORTCUTS_RENEWED]), False, False, 4)
        footer(rn, right=(self._button("Done", lambda _b: self._sheet_close(),
                                       "primary-btn"),))
        stack.add_named(rn, "renew")

        # -- tether: Bluetooth, page 1 of 2: this computer (clippy/btlink.py)
        tet = vbox()
        tet.pack_start(self._text(
            "By Bluetooth, the iPhone knows when this computer is on and near. "
            "It then sends nothing while this computer is off or asleep."),
            False, False, 0)
        tet.pack_start(self._bt_card(sh), False, False, 0)
        sh["tet_back"] = self._button("Back", lambda _b: self._bt_back())
        sh["tet_back"].set_no_show_all(True)
        sh["tet_next"] = self._button("Next: on the iPhone",
                                      lambda _b: self._sheet_go("tether2"),
                                      "primary-btn")
        footer(tet, left=(sh["tet_back"],),
               right=(self._button("Close", lambda _b: self._sheet_close()),
                      sh["tet_next"]))
        sh["bt_state"] = None     # the Next button exists now: apply the state
        self._bt_refresh(sh)
        stack.add_named(tet, "tether")

        # -- tether2: page 2 of 2: the two iPhone automations, side by side.
        # What they share is said once; each column shows only what differs.
        tet2 = vbox()
        holder = self._bt_holder()
        me = GLib.markup_escape_text(
            (holder.computer_name() if holder is not None else "") or "this computer")
        lead = self._steps([
            (f"In <b>Shortcuts</b>, make two automations for the device <b>{me}</b>.",
             ["Shortcuts", "Automation", "+", "Bluetooth"]),
        ])
        num = lead.get_children()[0].get_children()[0]
        num.set_no_show_all(True)     # one instruction, not a numbered list
        num.hide()
        tet2.pack_start(lead, False, False, 0)
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_homogeneous(True)
        for name, when, text, fname in (
                ("Laptop connected", "Is Connected", "on", "tether-connected.png"),
                ("Laptop disconnected", "Is Disconnected", "off",
                 "tether-disconnected.png")):
            col = vbox()
            col.get_style_context().add_class("mini-card")
            title = self._text(f"<b>{name}</b>", "mini-title")
            col.pack_start(title, False, False, 0)
            col.pack_start(self._text(
                f"<b>{when}</b> · text <tt>{text}</tt>"), False, False, 0)
            img = self._guide_image(fname, 215)
            if img is not None:
                img.set_halign(Gtk.Align.CENTER)
                col.pack_start(img, False, False, 0)
            cols.pack_start(col, True, True, 0)
        tet2.pack_start(cols, False, False, 0)
        tet2.pack_start(self._text(
            "In both: <b>Confirm Before Run</b> off. In <b>Save File</b>: "
            "<b>Ask Where to Save</b> off, <b>Overwrite If File Exists</b> on."),
            False, False, 0)
        tet2.pack_start(self._text(
            "<b>Test:</b> turn Bluetooth off here, then copy on the iPhone. "
            "Nothing is sent, and no error shows."), False, False, 0)
        footer(tet2, left=(self._button("Back", lambda _b: self._sheet_go("tether")),),
               right=(self._button("Done", lambda _b: self._sheet_close(),
                                   "primary-btn"),))
        stack.add_named(tet2, "tether2")

        # -- btpair: pair a new iPhone by Bluetooth (clippy/btlink.py)
        bp = vbox()
        from . import btlink
        others = btlink.mirroring_apps()
        if others:
            app = GLib.markup_escape_text(others[0])
            warn = self._text(
                f"<b>{app} is installed.</b> Keep it running while you pair "
                f"here; the pairing then works for both. Paired with {app} "
                f"stopped, it works for Clippy only.")
            warn.get_style_context().add_class("notice-card")
            bp.pack_start(warn, False, False, 0)
        # Each control sits in the step that uses it: the iPhones found in
        # step 2, the code and its two answers in step 3.
        sh["bp_list"] = vbox()
        sh["bp_list"].get_style_context().add_class("mini-card")
        codebox = vbox()
        codebox.get_style_context().add_class("code-box")
        sh["bp_code"] = Gtk.Label()
        sh["bp_code"].get_style_context().add_class("code-digits")
        codebox.pack_start(sh["bp_code"], False, False, 0)
        answers = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        answers.set_halign(Gtk.Align.CENTER)
        answers.pack_start(self._button("Different code",
                                        lambda _b: self._bt_pair_answer(False)),
                           False, False, 0)
        answers.pack_start(self._button("Same code",
                                        lambda _b: self._bt_pair_answer(True),
                                        "primary-btn"), False, False, 0)
        codebox.pack_start(answers, False, False, 0)
        codebox.show_all()
        codebox.set_no_show_all(True)
        codebox.hide()
        sh["bp_codebox"] = codebox
        sh["bp_msg"] = self._text("")
        sh["bp_msg"].set_no_show_all(True)
        step3 = vbox()
        step3.pack_start(codebox, False, False, 0)
        step3.pack_start(sh["bp_msg"], False, False, 0)
        bp.pack_start(self._steps([
            ("On the iPhone, open <b>Settings</b> and tap <b>Bluetooth</b>. Keep "
             "that screen open: the iPhone is only visible while it shows.",
             ["Settings", "Bluetooth"]),
            ("Click <b>Pair</b> next to the iPhone:", None, sh["bp_list"]),
            ("Both screens show a code. If it is the same, click <b>Same code</b> "
             "here and tap <b>Pair</b> on the iPhone.", None, step3),
        ]), False, False, 0)
        footer(bp, left=(self._button("Back", lambda _b: self._bt_pair_close()),))
        stack.add_named(bp, "btpair")

        # -- push: computer -> iPhone through an ntfy ping (clippy/push.py)
        pg = vbox()
        pg.pack_start(self._text(
            "Each copy here pings the free <b>ntfy</b> app on the iPhone, which "
            "then fetches the clip over Wi‑Fi."), False, False, 0)
        sh["push_builtin"] = Gtk.RadioButton.new_with_label(None, "This computer")
        sh["push_server"] = Gtk.RadioButton.new_with_label_from_widget(
            sh["push_builtin"], "My own")
        # First: the steps below depend on this choice.
        which = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        which.pack_start(self._text("ntfy server:", "settings-label"), False, False, 0)
        which.pack_start(sh["push_builtin"], False, False, 0)
        which.pack_start(sh["push_server"], False, False, 0)
        pg.pack_start(which, False, False, 0)

        # built-in: what to type in the ntfy app
        bi = Gtk.Grid(column_spacing=10, row_spacing=8)
        sh["push_bi_box"] = bi
        sh["push_addr"], sh["push_topic"] = Gtk.Entry(hexpand=True), Gtk.Entry(hexpand=True)
        for i, (label, entry) in enumerate((("Server", sh["push_addr"]),
                                            ("Topic", sh["push_topic"]))):
            lab = Gtk.Label(label=label, xalign=0.0)
            lab.get_style_context().add_class("settings-label")
            entry.set_editable(False)
            bi.attach(lab, 0, i, 1, 1)
            bi.attach(entry, 1, i, 1, 1)
            bi.attach(self._button("Copy", lambda _b, e=entry: Gtk.Clipboard.get(
                Gdk.SELECTION_CLIPBOARD).set_text(e.get_text(), -1)), 2, i, 1, 1)

        # own server: topic URL + token
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        sh["push_sv_box"] = grid
        for i, label in enumerate(("Topic address", "Access token")):
            lab = Gtk.Label(label=label, xalign=0.0)
            lab.get_style_context().add_class("settings-label")
            grid.attach(lab, 0, i, 1, 1)
        sh["push_url"] = Gtk.Entry(hexpand=True)
        sh["push_url"].set_placeholder_text("https://ntfy.example.com/your-topic")
        sh["push_token"] = Gtk.Entry(hexpand=True)
        sh["push_token"].set_visibility(False)
        sh["push_token"].set_placeholder_text("If your server needs one")
        grid.attach(sh["push_url"], 1, 0, 1, 1)
        grid.attach(sh["push_token"], 1, 1, 1, 1)

        def mode_changed(_w=None):
            builtin = sh["push_builtin"].get_active()
            sh["push_bi_box"].set_visible(builtin)
            sh["push_sv_box"].set_visible(not builtin)
            sh["push_steps_bi"].set_visible(builtin)
            sh["push_steps_sv"].set_visible(not builtin)
        sh["push_mode_changed"] = mode_changed
        sh["push_builtin"].connect("toggled", mode_changed)

        auto = ("In the Shortcuts app, open <b>Automation</b>, tap <b>+</b> and choose "
                "<b>Notification</b>. App: <b>ntfy</b>, Title contains <tt>Clippy</tt>. "
                "Choose <b>Run Immediately</b>. Action: <b>Run Shortcut</b> › "
                "<b>Get from Clippy</b>. Name it <b>Automatic receive from Clippy</b>.")
        name6, url6 = iphone.SHORTCUTS[5]
        cell6 = self._qr_cell(name6, url6, 6, scale=3)
        cell6.set_halign(Gtk.Align.START)
        sh["push_steps_bi"] = self._steps([
            ("Install <b>ntfy</b> from the App Store and tap <b>Allow</b> when it "
             "asks to send notifications.", None),
            ("In ntfy, tap <b>+</b>, turn on <b>Use another server</b>, and type:",
             None, bi),
            ("Scan with the Camera and tap <b>Add Shortcut</b>.", None, cell6),
            ("Click <b>Save and test</b>.", None),
        ])
        sh["push_steps_sv"] = self._steps([
            ("Install <b>ntfy</b> from the App Store and tap <b>Allow</b> when it "
             "asks to send notifications.", None),
            ("In ntfy, subscribe to your topic. Type the same here:", None, grid),
            (auto, ["Shortcuts", "Automation", "+"]),
            ("Click <b>Save and test</b>.", None),
        ])
        for w in (sh["push_bi_box"], sh["push_sv_box"],
                  sh["push_steps_bi"], sh["push_steps_sv"]):
            w.show_all()          # children shown once, then the box
            w.set_no_show_all(True)  # alone follows the mode
        pg.pack_start(sh["push_steps_bi"], False, False, 0)
        pg.pack_start(sh["push_steps_sv"], False, False, 0)
        sh["push_msg"] = self._text("")
        pg.pack_start(sh["push_msg"], False, False, 0)
        pg.pack_start(self._quiet_card("ntfy", "Automatic receive from Clippy"),
                      False, False, 0)
        # The fine print: last, and quiet.
        pg.pack_start(self._text(
            "Works on this computer's network. Nothing is sent for passwords. "
            "About 250 notifications a day.", "settings-desc"), False, False, 0)
        sh["push_off"] = self._button("Turn off", lambda _b: self._push_save(False))
        footer(pg, left=(sh["push_off"],),
               right=(self._button("Save and test", lambda _b: self._push_save(True)),
                      self._button("Done", lambda _b: self._sheet_close(),
                                   "primary-btn")))
        stack.add_named(pg, "push")
        self._push_fill(sh)

        # -- s3b: shortcut 5
        s3b = vbox()
        s3b.pack_start(self._text(
            "<b>B. Scan this code</b> with the Camera and tap <b>Add Shortcut</b>. "
            "It's the automation that sends every copy."), False, False, 0)
        name5, url5 = iphone.SHORTCUTS[4]
        cell = self._qr_cell(name5, url5, 5, scale=4)
        cell.set_halign(Gtk.Align.CENTER)
        s3b.pack_start(cell, False, False, 0)
        s3b.pack_start(self._text(
            "Then copy some text on the iPhone: it should appear in Clippy within a "
            "few seconds. If the automation's trigger shows no app after "
            "<i>from</i>, tap it and choose Clip."), False, False, 0)
        s3b.pack_start(self._quiet_card("Clip", "Automatic send with the Clip app"),
                       False, False, 0)
        footer(s3b, left=(self._button("Back", lambda _b: self._sheet_go("s3a")),),
               right=(self._button("Done", lambda _b: self._sheet_close(),
                                   "primary-btn"),))
        stack.add_named(s3b, "s3b")

        win.connect("delete-event", lambda *_: (self._sheet_cancel(), True)[1])
        win.connect("key-press-event", lambda _w, e: (
            self._sheet_cancel() or True) if e.keyval == Gdk.KEY_Escape else False)
        body.show_all()  # realise the pages, window still hidden
        if phone is not None:
            self._sheet_show_code()
        self._sheet_go(step)
        self._refresh_iphones()
        win.show()
        GLib.idle_add(lambda: stack.set_transition_type(
            Gtk.StackTransitionType.CROSSFADE) and False)

    def _sheet_go(self, step):
        sh = self._sheet
        if sh is None:
            return
        sh["stack"].set_visible_child_name(step)
        n = {"s1": 1, "s2": 2}.get(step, 3)
        titles = {"s1": "Add an iPhone", "s2": "Link it",
                  "s3a": "Every iPhone copy arrives here",
                  "s3b": "Every iPhone copy arrives here",
                  "sbt": "Set up Back Tap",
                  "renew": "Install the changed shortcuts again",
                  "push": "Every copy here arrives on the iPhone",
                  "tether": "Skip sending when this computer is off",
                  "tether2": "Skip sending when this computer is off",
                  "btpair": "Pair the iPhone by Bluetooth"}
        title = titles[step]
        if sh["existing"] and step == "s2":
            title = f"Link {sh['name']} again"
        sh["title"].set_text(title)
        if step in ("tether", "tether2", "btpair"):
            # Two pages of its own: this computer, then the iPhone.
            sh["dots"].set_text("○ ●" if step == "tether2" else "● ○")
        elif sh["direct"]:
            sh["dots"].set_text("")
        else:
            sh["dots"].set_text(" ".join("●" if i == n else "○" for i in (1, 2, 3)))
        sh["tet_back"].set_visible(bool(sh.get("bt_back")))
        sh["back3a"].set_visible(not sh["direct"])
        sh["backbt"].set_visible(not sh["direct"])
        if not sh["direct"]:
            sh["sbt_opt"].set_no_show_all(False)
            sh["sbt_opt"].show_all()
        self._sheet_state()

    # -- Bluetooth link to the iPhone (clippy/btlink.py) ---------------------
    def _bt_holder(self):
        bridge = getattr(self._controller, "bridge", None)
        return getattr(bridge, "bluetooth", None)

    def _bt_summary(self):
        """(available, on, one line) for the row and the optional block."""
        holder = self._bt_holder()
        if holder is None:
            return False, False, "Not available on this computer."
        st = holder.status()
        name = st["name"] or "the iPhone"
        if st["state"] in ("unavailable", "no_adapter"):
            return False, False, "This computer has no Bluetooth."
        if st["state"] == "connected":
            return True, True, f"On. Connected to {name} by Bluetooth."
        if st["state"] == "searching":
            return True, True, f"On. Looking for {name}…"
        if st["state"] == "off" and st["enabled"]:
            return True, True, "On, but Bluetooth is switched off on this computer."
        return True, False, ("No error on the iPhone while this computer is off or "
                             "asleep. Uses Bluetooth and two iPhone automations.")

    def _bt_row_refresh(self):
        """The row on the main page, and the block in the sending setup."""
        if not hasattr(self, "_bt_row_desc"):
            return
        available, on, line = self._bt_summary()
        self._bt_row_desc.set_text(line)
        self._bt_row_btn.set_sensitive(available)
        sh = self._sheet
        if sh is not None and "s3b_bt" in sh:
            # No Bluetooth here: the offer would lead nowhere, so it isn't made.
            sh["s3b_bt"].set_visible(available)
            sh["s3b_bt_btn"].set_label("Bluetooth is on · Open…" if on
                                       else "Set up Bluetooth…")

    def _bt_from_sending(self):
        if self._sheet is not None:
            self._sheet["bt_back"] = True
            self._sheet_go("tether")

    def _bt_back(self):
        if self._sheet is not None:
            self._sheet["bt_back"] = False
            self._sheet_go("s3b")
            self._bt_row_refresh()

    def _bt_card(self, sh):
        """One status line and one control: what is missing is the button."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.get_style_context().add_class("mini-card")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        pill = Gtk.Box()
        pill.get_style_context().add_class("status-pill")
        sh["bt_status"] = Gtk.Label()
        pill.pack_start(sh["bt_status"], False, False, 0)
        sh["bt_pill"] = pill
        head.pack_start(pill, False, False, 0)
        sh["bt_switch"] = Gtk.Switch()
        sh["bt_switch"].set_valign(Gtk.Align.CENTER)
        sh["bt_switch"].connect("notify::active", self._on_bt_switch)
        sh["bt_switch_label"] = Gtk.Label(label="Keep connected")
        sh["bt_switch_label"].get_style_context().add_class("settings-label")
        sh["bt_action"] = self._button("", self._on_bt_action, "primary-btn")
        for w in (sh["bt_switch"], sh["bt_switch_label"], sh["bt_action"]):
            head.pack_end(w, False, False, 0)
        box.pack_start(head, False, False, 0)
        sh["bt_desc"] = self._text("")
        box.pack_start(sh["bt_desc"], False, False, 0)
        tail = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sh["bt_forget"] = self._button("Forget this iPhone…", self._on_bt_forget)
        sh["bt_keep"] = self._button("Cancel", self._on_bt_forget_cancel)
        tail.pack_start(sh["bt_forget"], False, False, 0)
        tail.pack_start(sh["bt_keep"], False, False, 0)
        box.pack_start(tail, False, False, 0)
        for w in (sh["bt_switch"], sh["bt_switch_label"], sh["bt_action"],
                  sh["bt_forget"], sh["bt_keep"], sh["bt_desc"]):
            w.set_no_show_all(True)
        sh.update(bt_state=None, bt_confirm=False, bt_note="", bt_pairing=None,
                  bt_setting=False)

        def tick():
            if self._sheet is not sh:
                return False
            self._bt_refresh()
            return True
        GLib.timeout_add(1000, tick)
        self._bt_refresh(sh)
        return box

    def _bt_refresh(self, sh=None):
        sh = sh or self._sheet
        holder = self._bt_holder()
        if sh is None or "bt_pill" not in sh:
            return
        st = holder.status() if holder is not None else {"state": "unavailable",
                                                         "name": "", "enabled": False}
        state, name = st["state"], st["name"] or "the iPhone"
        key = (state, name, sh["bt_confirm"], sh["bt_note"])
        if key == sh["bt_state"]:
            return
        sh["bt_state"] = key
        pill, text, desc, action = {
            "unavailable": ("problem", "No Bluetooth on this computer", "", ""),
            "no_adapter": ("problem", "No Bluetooth on this computer", "", ""),
            "off": ("problem", "Bluetooth is off", "", "Turn on"),
            "unpaired": ("pending", "No iPhone paired yet", "", "Pair iPhone…"),
            "paired": ("idle", f"{name} is paired",
                       "Turn on <b>Keep connected</b>.", ""),
            "searching": ("pending", f"Looking for {name}…",
                          "The iPhone is away, or its Bluetooth is off.", ""),
            "connected": ("linked", f"Connected to {name} ✓", "", ""),
        }[state]
        ctx = sh["bt_pill"].get_style_context()
        for c in ("pending", "linked", "problem", "idle"):
            (ctx.add_class if c == pill else ctx.remove_class)(c)
        sh["bt_status"].set_text(text)
        has_phone = state in ("paired", "searching", "connected")
        if has_phone and st.get("classic_only"):
            desc = (desc + "\n" if desc else "") + (
                "This pairing works for Clippy. For an app that mirrors iPhone "
                "notifications, such as Tether: forget the iPhone, then pair "
                "it again while that app is running.")
        if sh["bt_confirm"] and has_phone:
            desc = (f"Forget {GLib.markup_escape_text(name)}? Every app on this "
                    "computer loses the pairing. On the iPhone, also tap ⓘ next to "
                    "this computer in Settings › Bluetooth, then <b>Forget This "
                    "Device</b>.")
        elif sh["bt_note"]:
            desc = GLib.markup_escape_text(sh["bt_note"])
        sh["bt_desc"].set_markup(desc)
        sh["bt_desc"].set_visible(bool(desc))
        sh["bt_action"].set_label(action)
        sh["bt_action"].set_visible(bool(action))
        for w in (sh["bt_switch"], sh["bt_switch_label"]):
            w.set_visible(has_phone and not sh["bt_confirm"])
        sh["bt_setting"] = True
        sh["bt_switch"].set_active(bool(st["enabled"]))
        sh["bt_setting"] = False
        # The iPhone part only makes sense once the connection is kept.
        if "tet_next" in sh:      # the card is built before its page's footer
            sh["tet_next"].set_sensitive(bool(st["enabled"]) and has_phone)
        sh["bt_forget"].set_visible(has_phone)
        sh["bt_forget"].set_label("Forget" if sh["bt_confirm"] else "Forget this iPhone…")
        sh["bt_keep"].set_visible(has_phone and sh["bt_confirm"])

    def _on_bt_switch(self, switch, _param):
        sh, holder = self._sheet, self._bt_holder()
        if sh is None or holder is None or sh["bt_setting"]:
            return
        st = holder.status()
        holder.configure(enabled=switch.get_active(), address=st["address"],
                         name=st["name"])
        sh["bt_note"] = ""
        self._bt_refresh()

    def _on_bt_action(self, _button):
        sh, holder = self._sheet, self._bt_holder()
        if sh is None or holder is None:
            return
        state = holder.status()["state"]
        if state == "off":
            why = holder.power_on()
            sh["bt_note"] = (f"Couldn't turn Bluetooth on ({why}). Turn it on in "
                             "the system settings.") if why else ""
            self._bt_refresh()
        elif state == "unpaired":
            self._bt_pair_open()

    def _on_bt_forget(self, _button):
        sh, holder = self._sheet, self._bt_holder()
        if sh is None or holder is None:
            return
        if not sh["bt_confirm"]:
            sh["bt_confirm"] = True
        else:
            sh["bt_confirm"] = False
            why = holder.forget()
            sh["bt_note"] = f"Couldn't forget the iPhone: {why}" if why else ""
        self._bt_refresh()

    def _on_bt_forget_cancel(self, _button):
        if self._sheet is not None:
            self._sheet["bt_confirm"] = False
            self._bt_refresh()

    def _bt_pair_open(self):
        from . import btlink
        sh, holder = self._sheet, self._bt_holder()
        if sh is None or holder is None:
            return
        pairing = btlink.Pairing(self._bt_pair_changed, holder.bluez)
        sh["bt_pairing"] = pairing
        sh["bp_seen"] = None
        sh["bp_note"] = ""
        self._sheet_go("btpair")
        why = pairing.start()
        if why:
            sh["bp_note"] = f"Can't search for the iPhone: {why}"

        def tick():
            if self._sheet is not sh or sh["bt_pairing"] is not pairing:
                return False
            self._bt_pair_list()
            return True
        GLib.timeout_add(1000, tick)
        self._bt_pair_changed()

    def _bt_pair_list(self):
        sh = self._sheet
        pairing = sh["bt_pairing"]
        found = pairing.found() if pairing.state in ("searching", "failed") else []
        seen = (pairing.state, tuple(p["path"] for p in found))
        if seen == sh["bp_seen"]:
            return
        sh["bp_seen"] = seen
        box = sh["bp_list"]
        for child in box.get_children():
            box.remove(child)
        if pairing.state in ("pairing", "confirm", "done"):
            box.pack_start(self._text(
                f"Pairing with {GLib.markup_escape_text(pairing.phone['name'])}…"),
                False, False, 0)
        elif sh.get("bp_note"):
            box.pack_start(self._text(GLib.markup_escape_text(sh["bp_note"])),
                           False, False, 0)
        elif not found:
            box.pack_start(self._text("Searching for the iPhone…"), False, False, 0)
        for p in found:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            name = Gtk.Label(label=p["name"], xalign=0.0)
            name.get_style_context().add_class("settings-label")
            row.pack_start(name, True, True, 0)
            row.pack_end(self._button("Pair", lambda _b, ph=p: pairing.pair(ph),
                                      "primary-btn"), False, False, 0)
            box.pack_start(row, False, False, 0)
        box.show_all()

    def _bt_pair_changed(self):
        sh = self._sheet
        if sh is None or sh.get("bt_pairing") is None:
            return
        pairing = sh["bt_pairing"]
        sh["bp_codebox"].set_visible(pairing.state == "confirm")
        sh["bp_code"].set_text(" ".join((pairing.code[:3], pairing.code[3:])).strip())
        msg = {"pairing": "Waiting for the iPhone… Tap Pair on it when it asks.",
               "failed": pairing.message}.get(pairing.state, "")
        sh["bp_msg"].set_text(msg)
        sh["bp_msg"].set_visible(bool(msg))
        self._bt_pair_list()
        if pairing.state == "done":
            holder = self._bt_holder()
            if holder is not None:
                holder.configure(enabled=True, address=pairing.phone["address"],
                                 name=pairing.phone["name"])
            self._bt_pair_close()

    def _bt_pair_answer(self, same):
        sh = self._sheet
        if sh is not None and sh.get("bt_pairing") is not None:
            sh["bt_pairing"].answer(same)

    def _bt_pair_close(self):
        sh = self._sheet
        if sh is None:
            return
        pairing, sh["bt_pairing"] = sh.get("bt_pairing"), None
        if pairing is not None:
            pairing.close()
        sh["bt_note"] = ""
        self._sheet_go("tether")
        self._bt_refresh()

    def _pusher(self):
        bridge = getattr(self._controller, "bridge", None)
        return getattr(bridge, "push", None)

    def _push_fill(self, sh):
        """Saved mode, address and token."""
        p = self._pusher()
        if p is None:
            sh["push_mode_changed"]()
            return
        cfg = p.settings()
        sh["push_server"].set_active(cfg["mode"] == "server")
        sh["push_url"].set_text(cfg["url"])
        sh["push_token"].set_text(cfg["token"])
        self._push_show_builtin(sh, p)
        sh["push_mode_changed"]()
        sh["push_off"].set_no_show_all(True)
        sh["push_off"].set_visible(cfg["enabled"])
        if cfg["enabled"]:
            st = p.status()
            sh["push_msg"].set_text(f"On. Last problem: {st['last_error']}"
                                    if st["last_error"] else "On.")

    @staticmethod
    def _push_show_builtin(sh, p):
        st = p.status()
        sh["push_addr"].set_text(p.base_url())
        sh["push_topic"].set_text(st.get("topic") or "Click Save and test to create it")

    def _push_save(self, enabled):
        sh, p = self._sheet, self._pusher()
        if sh is None:
            return
        if p is None:
            sh["push_msg"].set_text("The iPhone bridge failed to start. Restart Clippy.")
            return
        mode = "builtin" if sh["push_builtin"].get_active() else "server"
        try:
            p.configure(sh["push_url"].get_text(), sh["push_token"].get_text(),
                        enabled, mode)
        except ValueError as exc:
            sh["push_msg"].set_text(str(exc))
            return
        self._push_show_builtin(sh, p)
        sh["push_off"].set_visible(enabled)
        if not enabled:
            sh["push_msg"].set_text("Off. Copies here are no longer announced.")
            return
        sh["push_msg"].set_text("Sending a test…")

        def work():
            ok, msg = p.send(test=True)
            GLib.idle_add(lambda: (self._sheet is sh and sh["push_msg"].set_text(
                ("✓ " if ok else "✗ ") + msg)) and False)
        threading.Thread(target=work, daemon=True).start()

    def _sheet_pill(self, state, text):
        """The link status: pending (amber, pulsing), linked (green), problem (red)."""
        sh = self._sheet
        ctx = sh["pill"].get_style_context()
        for c in ("pending", "linked", "problem"):
            (ctx.add_class if c == state else ctx.remove_class)(c)
        sh["status"].set_text(text)

    def _sheet_state(self):
        """Cancel until the iPhone is linked; then the result and Done."""
        sh = self._sheet
        linked = sh["linked"]
        for w in (sh["qr"], sh["anim"], sh["copy"], sh["s2text"], sh["s2hint"]):
            w.set_visible(not linked)
        sh["linkedbox"].set_visible(linked)
        sh["back2"].set_visible(not linked and not sh["existing"])
        sh["cancel2"].set_visible(not linked)
        sh["done2"].set_visible(linked and sh["existing"])
        sh["next2"].set_visible(linked and not sh["existing"])

    def _sheet_next(self):
        sh = self._sheet
        bridge = getattr(self._controller, "bridge", None)
        if sh is None or bridge is None:
            return
        if sh["pid"] is None:
            rec = bridge.add_phone(sh["entry"].get_text())
            try:
                bridge.start()
            except OSError as exc:
                bridge.remove_phone(rec["id"])
                sh["s1msg"].set_text(
                    f"Clippy can't listen on port {bridge.port}: {exc}. "
                    f"Another program may be using it.")
                return
            sh.update(pid=rec["id"], name=rec["name"], created=True)
        self._sheet_show_code()
        self._sheet_go("s2")
        self._refresh_iphones()

    def _sheet_show_code(self):
        sh = self._sheet
        bridge = getattr(self._controller, "bridge", None)
        try:
            sh["link"] = bridge.link_text(sh["pid"])
        except Exception:
            sh["link"] = ""
        from . import iphone as _iphone
        pix = _qr_pixbuf(_iphone.link_url(sh["link"]), scale=4) if sh["link"] else None
        if pix is not None:
            sh["qr"].set_from_pixbuf(pix)
        else:
            sh["status"].set_text("Install qrencode to see the code, or use Copy link text.")

    def _on_sheet_copy(self, _btn):
        sh = self._sheet
        if sh and sh.get("link"):
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(sh["link"], -1)
            sh["status"].set_text("Copied. Paste it into the shortcut when it asks "
                                  "for the code.")

    def _sheet_cancel(self):
        """Close; an iPhone this sheet added and that never linked goes away,
        so a half-done attempt leaves no grey row behind."""
        sh = self._sheet
        if sh is None:
            return
        bridge = getattr(self._controller, "bridge", None)
        if sh["created"] and not sh["linked"] and bridge is not None:
            bridge.remove_phone(sh["pid"])
            if not bridge.has_phones():
                bridge.stop()
        self._sheet_close()

    def _sheet_close(self):
        sh, self._sheet = self._sheet, None
        if sh is not None:
            if sh.get("bt_pairing") is not None:
                sh["bt_pairing"].close()
            sh["win"].destroy()
        self._refresh_iphones()

    def _refresh_iphones(self):
        bridge = getattr(self._controller, "bridge", None)
        if bridge is None or not hasattr(self, "_iphone_box"):
            return
        self._bt_row_refresh()
        st = bridge.status()
        for child in self._iphone_box.get_children():
            self._iphone_box.remove(child)
        phones = st.get("phones", [])
        if not phones:
            self._row(self._iphone_box, "No iPhone or iPad yet",
                      "Click Add iPhone or iPad… to link one. It takes a few minutes, once.")
        for p in phones:
            self._add(self._iphone_box, self._iphone_row(p))
        self._add(self._iphone_box, self._add_device_row())
        self._iphone_box.show_all()
        linked = any(p.get("linked") for p in phones)
        self._auto_section.set_no_show_all(not linked)
        if linked:
            self._auto_section.show_all()
        else:
            self._auto_section.hide()
        sh = self._sheet
        if sh is not None and sh["pid"]:
            me = next((p for p in phones if p["id"] == sh["pid"]), None)
            if me is None:
                self._sheet_close()
                return
            if me.get("linked") and not sh["linked"]:
                sh["linked"] = True
                self._sheet_pill("linked", f"{me['name']} is linked ✓")
                sh["title"].set_text("Linked")
                self._sheet_state()
            elif not sh["linked"] and me.get("last_problem"):
                self._sheet_pill("problem", f"Problem: {me['last_problem']}")
        if phones:
            state = (f"Listening on {st['host']} ({st['ip']}), port {st['port']}."
                     if st.get("running") else
                     f"Not listening: port {st['port']} may be in use. Restart Clippy.")
        else:
            state = "Starts listening when you add an iPhone."
        self._iphone_where.set_text("This computer: " + state[0].lower() + state[1:])

    def _iphone_row(self, p):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        dot = Gtk.Label()
        colour = self._DOT_ONLINE if p.get("linked") else self._DOT_OFFLINE
        dot.set_markup(f"<span foreground='{colour}' size='large'>●</span>")
        row.pack_start(dot, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        name = Gtk.Label(label=p["name"])
        name.set_xalign(0.0)
        name.get_style_context().add_class("settings-label")
        text.pack_start(name, False, False, 0)
        if p.get("last_contact"):
            sub = f"Last: {p.get('last_action') or 'contact'}, {_ago(p['last_contact'])}"
        else:
            sub = "Not linked yet"
        problem = p.get("last_problem")
        if problem and (p.get("last_problem_at") or 0) >= (p.get("last_contact") or 0):
            sub += f"\nProblem {_ago(p['last_problem_at'])}: {problem}"
        d = Gtk.Label(label=sub)
        d.set_xalign(0.0)
        d.set_line_wrap(True)
        d.get_style_context().add_class("settings-desc")
        text.pack_start(d, False, False, 0)
        row.pack_start(text, True, True, 0)
        rm = self._button("Remove", lambda _b: self._on_iphone_remove(_b, p), "normal-btn")
        rm.get_style_context().add_class("danger")
        rm.set_valign(Gtk.Align.CENTER)
        row.pack_end(rm, False, False, 0)
        code = self._button("Show code", lambda _b: self._open_sheet("s2", phone=p))
        code.set_valign(Gtk.Align.CENTER)
        row.pack_end(code, False, False, 0)
        return row

    def _on_iphone_remove(self, _btn, p):
        dialog = Gtk.MessageDialog(
            transient_for=self.window, modal=True,
            message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.NONE,
            text=f"Remove “{p['name']}”?")
        dialog.format_secondary_text(
            "Its shortcut will stop working until you add it again.")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        ok = dialog.add_button("Remove", Gtk.ResponseType.OK)
        ok.get_style_context().add_class("destructive-action")
        resp = dialog.run()
        dialog.destroy()
        if resp != Gtk.ResponseType.OK:
            return
        bridge = getattr(self._controller, "bridge", None)
        if bridge is not None:
            bridge.remove_phone(p["id"])
            if not bridge.has_phones():
                bridge.stop()
        self._refresh_iphones()

    def _on_sync_size(self, combo):
        mb = int(combo.get_active_id())
        settings.set_value("sync_max_bytes", mb * 1024 * 1024)

    def _on_sync_enabled(self, active):
        settings.set_value("sync_enabled", active)
        if hasattr(self, "_sync_status_lbl"):
            self._sync_status_lbl.set_text("Restart Clippy to apply.")

    def _on_show_code(self, _btn):
        engine = getattr(self._controller, "sync", None)
        if engine is None:
            return
        import time
        code = str(engine.enter_pairing())
        self._code_until = time.time() + 120
        self._code_lbl.set_text(" ".join(code[i:i + 3] for i in range(0, len(code), 3)))
        self._code_box.set_no_show_all(False)
        self._code_box.show_all()
        self._sync_status_lbl.set_text(
            "Allow the firewall above first, or pairing will fail."
            if getattr(self, "_fw_block", None) else "")
        self._code_tick()
        if getattr(self, "_code_timer", None) is None:
            self._code_timer = GLib.timeout_add_seconds(1, self._code_tick)

    def _code_tick(self):
        import time
        left = int(getattr(self, "_code_until", 0) - time.time())
        if left <= 0:
            self._code_box.hide()
            self._code_box.set_no_show_all(True)
            self._code_timer = None
            return False
        self._code_hint.set_text(
            f"Type this code on the other device. It works for {left // 60}:{left % 60:02d} more.")
        return True

    def _on_pair_clicked(self, _btn):
        engine = getattr(self._controller, "sync", None)
        code = self._sync_entry.get_text().strip()
        if engine is None or not code:
            return
        self._sync_status_lbl.set_text("Pairing…")

        def work():
            res = engine.join_pairing(code)
            GLib.idle_add(self._pair_done, res)

        threading.Thread(target=work, daemon=True).start()

    def _pair_done(self, res):
        if res.get("ok"):
            self._sync_status_lbl.set_text(f"Paired with {res.get('name', 'device')}.")
            self._sync_entry.set_text("")
        else:
            self._sync_status_lbl.set_text(f"Pairing failed: {res.get('error', 'unknown')}")
        self._refresh_peers()
        return False

    # Bulb colours: green = reachable now, grey = not. Chosen to read on both
    # light and dark; they don't depend on the theme accent.
    _DOT_ONLINE = "#3fb950"
    _DOT_OFFLINE = "#8b949e"

    def _refresh_peers(self):
        engine = getattr(self._controller, "sync", None)
        if engine is None or not hasattr(self, "_peers_box"):
            return
        for child in self._peers_box.get_children():
            self._peers_box.remove(child)
        status = engine.status()
        peers = status.get("peers", [])
        stale = status.get("stale", [])
        if not peers and not stale:
            self._row(self._peers_box, "No paired devices yet",
                      "Show a code above, or enter one from your other device.")
        else:
            for p in peers:
                self._add(self._peers_box, self._peer_row(engine, p))
            for s in stale:
                self._add(self._peers_box, self._stale_row(engine, s))
        # "Last checked" line, so the bulb's freshness is legible rather than
        # implied. Only meaningful once a sweep has run and a peer exists.
        if hasattr(self, "_sync_check_lbl"):
            import time
            lc = status.get("last_check")
            if peers and lc:
                ago = max(0, int(time.time() - lc))
                self._sync_check_lbl.set_text(
                    "Checked just now" if ago < 2 else f"Checked {ago}s ago")
            else:
                self._sync_check_lbl.set_text("")
        self._peers_box.show_all()

    def _peer_row(self, engine, peer):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        online = peer["online"]
        dot = Gtk.Label()
        dot.set_markup(
            f"<span foreground='{self._DOT_ONLINE if online else self._DOT_OFFLINE}'"
            f" size='large'>●</span>")
        import time
        seen = peer.get("last_seen")
        if online:
            tip = "Connected"
        elif seen:
            tip = f"Last reachable {int(time.time() - seen)}s ago"
        else:
            tip = "Not reachable"
        dot.set_tooltip_text(tip)
        row.pack_start(dot, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        name = Gtk.Label(label=peer["name"])
        name.set_xalign(0.0)
        name.get_style_context().add_class("settings-label")
        text.pack_start(name, False, False, 0)
        if online:
            seen_txt = "Connected now"
        elif seen:
            seen_txt = f"Last seen {_ago(seen)}"
        else:
            seen_txt = "Not seen since Clippy started"
        own = peer.get("device_name")
        if own and own != peer["name"]:
            seen_txt += f" · its name: {own}"
        sub = Gtk.Label(label=seen_txt, xalign=0.0)
        sub.get_style_context().add_class("settings-desc")
        text.pack_start(sub, False, False, 0)
        row.pack_start(text, True, True, 0)
        rename = Gtk.Button(label="Rename")
        rename.get_style_context().add_class("normal-btn")
        rename.set_tooltip_text("Give this device a name of your own. "
                                "Only this computer sees it.")
        rename.connect("clicked", self._on_rename_peer, peer)
        unpair = Gtk.Button(label="Unpair")
        unpair.get_style_context().add_class("normal-btn")
        unpair.get_style_context().add_class("danger")
        unpair.connect("clicked", self._on_unpair, peer)
        row.pack_end(unpair, False, False, 0)
        row.pack_end(rename, False, False, 0)
        return row

    def _on_rename_peer(self, _btn, peer):
        own = peer.get("device_name") or peer["name"]
        dialog = Gtk.MessageDialog(
            transient_for=self.window, modal=True,
            message_type=Gtk.MessageType.OTHER, buttons=Gtk.ButtonsType.NONE,
            text="Rename this device")
        dialog.format_secondary_text(
            f"It calls itself “{own}”. The name you choose shows only on this "
            "computer. Leave it empty to use the device's own name again.")
        entry = Gtk.Entry()
        entry.set_max_length(40)
        entry.set_placeholder_text(own)
        if peer["name"] != own:
            entry.set_text(peer["name"])
        entry.set_activates_default(True)
        entry.set_margin_start(12)
        entry.set_margin_end(12)
        dialog.get_message_area().pack_start(entry, False, False, 0)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        save = dialog.add_button("Save", Gtk.ResponseType.OK)
        save.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.OK)
        dialog.show_all()
        resp = dialog.run()
        name = entry.get_text()
        dialog.destroy()
        if resp != Gtk.ResponseType.OK:
            return
        engine = getattr(self._controller, "sync", None)
        if engine is not None:
            engine.rename_peer(peer["id"], name)
        self._refresh_peers()

    def _stale_row(self, engine, stale):
        """A device paired before the security update: disabled, needs re-pair."""
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        warn = Gtk.Label()
        warn.set_markup("<span foreground='#d29922' size='large'>⚠</span>")
        warn.set_tooltip_text("Paired before the security update — re-pair to sync")
        row.pack_start(warn, False, False, 0)
        name = Gtk.Label()
        name.set_markup(f"{GLib.markup_escape_text(stale['name'])}  "
                        f"<i>re-pair required</i>")
        name.set_xalign(0.0)
        name.get_style_context().add_class("settings-label")
        row.pack_start(name, True, True, 0)
        remove = Gtk.Button(label="Remove")
        remove.get_style_context().add_class("normal-btn")
        remove.get_style_context().add_class("danger")
        remove.connect("clicked", lambda _b: (engine.forget_stale(stale["id"]),
                                              self._refresh_peers()))
        row.pack_end(remove, False, False, 0)
        return row

    def _on_unpair(self, _btn, peer):
        dialog = Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text=f"Unpair “{peer['name']}”?",
        )
        dialog.format_secondary_text(
            "This device will stop syncing with it until you pair again.")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        unpair_btn = dialog.add_button("Unpair", Gtk.ResponseType.OK)
        unpair_btn.get_style_context().add_class("destructive-action")
        resp = dialog.run()
        dialog.destroy()
        if resp == Gtk.ResponseType.OK:
            engine = getattr(self._controller, "sync", None)
            if engine is not None:
                engine.unpair(peer["id"])
            self._refresh_peers()

    def _screen_cap(self) -> int:
        """A height cap so the window fits on *any* monitor: ~88% of the
        smallest monitor's work area. Wayland places (and lets the user drag)
        the window on any output and the app can't reposition it, so capping to
        the smallest screen is what guarantees it never runs off-screen."""
        try:
            disp = Gdk.Display.get_default()
            heights = [disp.get_monitor(i).get_workarea().height
                       for i in range(disp.get_n_monitors())]
            return max(360, int(min(heights) * 0.88))
        except Exception:
            return 720

    def _build(self):
        prefs = settings.load()

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        outer.get_style_context().add_class("settings-body")
        self.window.add(outer)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        side.get_style_context().add_class("sidebar-pane")
        side.set_size_request(200, -1)
        # No logo here: the title bar already shows Clippy's icon and name.
        self._nav = Gtk.ListBox()
        self._nav.get_style_context().add_class("sidebar")
        self._nav.set_margin_top(12)
        self._nav.set_selection_mode(Gtk.SelectionMode.BROWSE)
        side.pack_start(self._nav, True, True, 0)
        outer.pack_start(side, False, False, 0)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(120)
        outer.pack_start(self._stack, True, True, 0)
        self._nav.connect("row-selected", lambda _l, r: r is not None and
                          self._stack.set_visible_child_name(r.get_name()))

        # ---- General --------------------------------------------------
        gen = self._page("general", "General", "emblem-system-symbolic")
        look = self._card(gen, "Appearance")
        self._theme = Dropdown()
        for tid, tlabel in (("system", "Follow system"), ("dark", "Dark"), ("light", "Light")):
            self._theme.append(tid, tlabel)
        self._theme.set_active_id(prefs["theme_mode"])
        self._theme.connect("changed", self._on_theme_mode)
        self._row(look, "Theme", "Colors follow your desktop theme.", self._theme)

        start = self._card(gen, "Startup and shortcut")
        self._switch_row(start, "Open at login", None, bool(prefs["open_at_login"]),
                         self._on_open_at_login)
        self._sc_btn = Gtk.Button(label=self._current_combo_text())
        self._sc_btn.get_style_context().add_class("shortcut-btn")
        self._sc_btn.connect("clicked", self._on_capture_start)
        self._sc_desc = self._row(start, "Open Clippy",
                                  "Click, then press your key combo.", self._sc_btn)

        snd = self._card(gen, "Sound")
        self._switch_row(snd, "Sound on copy", "Play a short sound whenever you copy.",
                         bool(prefs["sound_on_copy"]), self._on_sound)
        self._sound_choice = Dropdown()
        valid_ids = set()
        for sid, slabel in sound.SOUND_CHOICES:
            self._sound_choice.append(sid, slabel)
            valid_ids.add(sid)
        stored = prefs.get("sound_choice")
        self._sound_choice.set_active_id(
            stored if stored in valid_ids else sound.DEFAULT_SOUND)
        self._sound_choice.connect("changed", self._on_sound_choice)
        sound_ctl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sound_ctl.pack_start(self._sound_choice, False, False, 0)
        preview = Gtk.Button()
        preview.set_image(Gtk.Image.new_from_icon_name(
            "media-playback-start-symbolic", Gtk.IconSize.BUTTON))
        preview.get_style_context().add_class("normal-btn")
        preview.set_tooltip_text("Preview")
        preview.connect("clicked",
                        lambda _b: sound.play(self._sound_choice.get_active_id()))
        sound_ctl.pack_start(preview, False, False, 0)
        self._row(snd, "Copy sound", None, sound_ctl)

        paste = self._card(gen, "Pasting")
        self._switch_row(paste, "Always paste as plain text",
                         "When off, copied formatting is kept on paste.",
                         bool(prefs["always_plain_text"]), self._on_plain)
        self._switch_row(paste, "Keep the clipboard when apps close",
                         "Closing the app you copied from no longer empties the "
                         "clipboard.", bool(prefs["keep_clipboard"]), self._on_keep)

        # ---- History --------------------------------------------------
        hist = self._page("history", "History", "document-open-recent-symbolic")
        keep = self._card(hist, "Keep")
        self._retention = Dropdown()
        for key, label, _secs in config.RETENTION_OPTIONS:
            self._retention.append(key, label)
        self._retention.set_active_id(prefs["retention"])
        self._retention.connect("changed", self._on_retention)
        self._row(keep, "Keep history for",
                  "Older clips are deleted. Pinned clips are always kept.",
                  self._retention)
        self._excl_card = self._card(
            hist, "Excluded apps",
            button=self._button("Add app…", self._on_add_excluded, tip="Exclude an app"))
        self._fill_excluded()
        self._footnote(hist, "Right-click a clip in Clippy to exclude the app it came "
                             "from. Dictation apps such as Handy work too: the clip "
                             "they put back after pasting is left alone.")
        secret = self._card(hist, "Passwords")
        self._switch_row(secret, "Skip copies marked as secret",
                         "Password managers such as Bitwarden and KeePassXC mark "
                         "what they copy. Those copies are not kept or synced.",
                         bool(prefs["skip_secret_copies"]),
                         lambda on: settings.set_value("skip_secret_copies", on))

        clear = self._card(hist, "Clear")
        clear_btn = self._button("Clear history…", self._on_clear)
        clear_btn.get_style_context().add_class("danger")
        self._row(clear, "Clear all history now",
                  "Removes every clip, pinned ones too. This cannot be undone.",
                  clear_btn)

        # ---- Sync / iPhone -------------------------------------------
        syncp = self._page("sync", "Desktop sync", "emblem-synchronizing-symbolic",
                           "Copy on one computer, paste on another.")
        self._build_sync_section(syncp, prefs)
        iph = self._page("iphone", "iOS sync", "phone-symbolic",
                         "Copy on your iPhone or iPad and paste here, or the other way round, "
                         "with iOS Shortcuts. Clips travel unencrypted on your local "
                         "network; only devices on it can connect.")
        self._build_iphone_section(iph)

        # ---- About ----------------------------------------------------
        about = self._page("about", "About", "help-about-symbolic")
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hero.set_halign(Gtk.Align.CENTER)
        hero.set_margin_top(10)
        pix = _app_icon(72)
        if pix is not None:
            hero.pack_start(Gtk.Image.new_from_pixbuf(pix), False, False, 0)
        nm = Gtk.Label(label="Clippy")
        nm.get_style_context().add_class("about-name")
        hero.pack_start(nm, False, False, 0)
        ver = Gtk.Label(label=f"Version {updates.current_version()}")
        ver.get_style_context().add_class("about-version")
        hero.pack_start(ver, False, False, 0)
        self._update_status = Gtk.Label(label="")
        self._update_status.set_line_wrap(True)
        self._update_status.set_justify(Gtk.Justification.CENTER)
        self._update_status.get_style_context().add_class("settings-desc")
        hero.pack_start(self._update_status, False, False, 0)
        links = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        links.set_halign(Gtk.Align.CENTER)
        links.set_margin_top(10)
        for label, url in (("Website", WEBSITE_URL), ("Source on GitHub", GITHUB_URL),
                           ("Report a problem", ISSUES_URL)):
            links.pack_start(self._button(label, lambda _b, u=url: self._open_url(u),
                                          tip=url.split("?")[0]), False, False, 0)
        hero.pack_start(links, False, False, 0)
        about.pack_start(hero, False, False, 0)

        upd = self._card(about, "Updates")
        self._switch_row(upd, "Check for updates automatically",
                         "Looks for a newer version on GitHub now and then.",
                         bool(prefs["auto_check_updates"]), self._on_auto_updates)
        self._check_btn = self._button("Check now", self._on_check_updates)
        self._row(upd, "Check for updates", None, self._check_btn)

        # Shown only when an update is available.
        self._update_url = updates.RELEASES_PAGE
        self._deb_url = None
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.END)
        actions.set_margin_top(8)
        actions.set_no_show_all(True)
        self._update_actions = actions
        self._update_btn = self._button("Update now", self._on_update_now, "primary-btn")
        self._update_btn.set_no_show_all(True)
        actions.pack_start(self._update_btn, False, False, 0)
        self._download_btn = self._button("Open download page", self._on_open_download)
        actions.pack_start(self._download_btn, False, False, 0)
        about.pack_start(actions, False, False, 0)

        priv = self._card(about, "Privacy")
        # Its own Gtk.Switch (not _switch_row): turning it off asks first, and
        # state-set lets us hold the switch on while the question is open.
        self._stats_switch = Gtk.Switch()
        self._stats_switch.set_active(bool(prefs["usage_stats"]))
        self._stats_switch.connect("state-set", self._on_usage_stats)
        self._row(priv, "Share anonymous usage stats",
                  "Anonymous. It only shows me which features people use, so I "
                  "can improve Clippy. Never what you copy.",
                  self._stats_switch)

        foot = Gtk.Label(label="Made by David Boulay · Open source under the MIT License")
        foot.get_style_context().add_class("about-footer")
        about.pack_start(foot, False, False, 0)

        self._nav.select_row(self._nav.get_row_at_index(0))

    # -- excluded apps (exclusions.py) ------------------------------------
    @staticmethod
    def _app_image(icon, size=24):
        if icon and icon.startswith("/"):
            try:
                return Gtk.Image.new_from_pixbuf(
                    GdkPixbuf.Pixbuf.new_from_file_at_scale(icon, size, size, True))
            except GLib.Error:
                icon = ""
        img = Gtk.Image.new_from_icon_name(icon or "application-x-executable",
                                           Gtk.IconSize.LARGE_TOOLBAR)
        img.set_pixel_size(size)
        return img

    def _fill_excluded(self):
        from . import exclusions, sources
        card = self._excl_card
        for child in card.get_children():
            card.remove(child)
        items = exclusions.load()
        if not items:
            self._row(card, "No excluded apps",
                      "Copies from every app are kept and synced.")
        for it in items:
            app = sources.display(it["id"])
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            icon = self._app_image(app["icon"])
            icon.set_valign(Gtk.Align.CENTER)
            row.pack_start(icon, False, False, 0)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.set_valign(Gtk.Align.CENTER)
            name = Gtk.Label(label=it["name"] or app["name"], xalign=0.0)
            name.get_style_context().add_class("settings-label")
            text.pack_start(name, False, False, 0)
            desc = Gtk.Label(label=exclusions.MODE_HELP[it["mode"]], xalign=0.0)
            desc.get_style_context().add_class("settings-desc")
            text.pack_start(desc, False, False, 0)
            row.pack_start(text, True, True, 0)
            mode = Dropdown()
            for mid, mlabel in exclusions.MODES:
                mode.append(mid, mlabel)
            mode.set_active_id(it["mode"])
            mode.set_valign(Gtk.Align.CENTER)
            mode.connect("changed", lambda d, i=it, l=desc: (
                exclusions.set_rule(i["id"], i["name"], d.get_active_id()),
                l.set_text(exclusions.MODE_HELP[d.get_active_id()])))
            remove = Gtk.Button()
            remove.set_image(Gtk.Image.new_from_icon_name("list-remove-symbolic",
                                                          Gtk.IconSize.BUTTON))
            remove.get_style_context().add_class("normal-btn")
            remove.set_tooltip_text("Stop excluding")
            remove.set_valign(Gtk.Align.CENTER)
            remove.connect("clicked", lambda _b, i=it: (
                exclusions.set_rule(i["id"], i["name"], None), self._fill_excluded()))
            row.pack_end(remove, False, False, 0)
            row.pack_end(mode, False, False, 0)
            self._add(card, row)
        card.show_all()

    def _on_add_excluded(self, btn):
        """Pick an app: the apps recent clips came from, then running apps."""
        from . import exclusions, sources
        taken = {it["id"].lower() for it in exclusions.load()}
        seen, groups = set(), []
        try:
            recent = storage.recent_sources()
        except OSError:
            recent = []
        for title, ids in (("Recent clips came from", recent),
                           ("Running now", sources.running_apps())):
            picks = []
            for app_id in ids:
                low = app_id.lower()
                if low in taken or low in seen or sources.is_self(app_id):
                    continue
                seen.add(low)
                picks.append(sources.display(app_id))
            if picks:
                groups.append((title, picks))

        pop = Gtk.Popover()
        pop.set_relative_to(btn)
        pop.get_style_context().add_class("dropdown-popover")
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for m in ("top", "bottom", "start", "end"):
            getattr(outer, f"set_margin_{m}")(6)
        if not groups:
            outer.pack_start(Gtk.Label(label="No apps found."), False, False, 6)
        for title, picks in groups:
            head = Gtk.Label(label=title, xalign=0.0)
            head.get_style_context().add_class("settings-desc")
            head.set_margin_top(6)
            head.set_margin_start(8)
            outer.pack_start(head, False, False, 0)
            for app in sorted(picks, key=lambda a: a["name"].lower()) \
                    if title == "Running now" else picks:
                row = Gtk.Button()
                row.get_style_context().add_class("dropdown-row")
                h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                h.pack_start(self._app_image(app["icon"], 20), False, False, 0)
                h.pack_start(Gtk.Label(label=app["name"], xalign=0.0), True, True, 0)
                row.add(h)
                row.connect("clicked", lambda _b, a=app: (
                    pop.popdown(), exclusions.set_rule(a["id"], a["name"], "ignore"),
                    self._fill_excluded()))
                outer.pack_start(row, False, False, 0)
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.set_propagate_natural_height(True)
        sc.set_max_content_height(420)
        sc.set_min_content_width(260)
        sc.add(outer)
        pop.add(sc)
        sc.show_all()
        pop.popup()

    def show_page(self, key):
        for row in self._nav.get_children():
            if row.get_name() == key:
                self._nav.select_row(row)

    # -- current shortcut -------------------------------------------------
    def _current_combo(self):
        live = setup.read_shortcut() or setup.read_unmanaged_shortcut()
        if live:
            return live
        sc = settings.get("shortcut") or {}
        return sc.get("modifiers", []), sc.get("key", "")

    def _current_combo_text(self) -> str:
        mods, key = self._current_combo()
        return _combo_text(mods, key)

    # -- callbacks --------------------------------------------------------
    def _on_open_at_login(self, active):
        settings.set_value("open_at_login", active)
        setup.set_open_at_login(active)

    def _on_theme_mode(self, combo):
        tid = combo.get_active_id()
        if tid:
            settings.set_value("theme_mode", tid)
            self._controller.settings_changed()  # re-applies CSS live

    def _on_auto_updates(self, active):
        settings.set_value("auto_check_updates", active)

    def _on_usage_stats(self, switch, state):
        """state-set handler. Turning stats off only asks: the switch is held
        on (return True) and the question opens from idle, never from inside
        this handler. Running a modal dialog here froze the window on KDE
        Wayland, mid-gesture on the switch."""
        from . import telemetry
        if getattr(self, "_stats_reverting", False):
            return False
        if state:
            telemetry.set_enabled(True)
            return False
        GLib.idle_add(self._ask_stats_off)
        return True

    def _ask_stats_off(self):
        from . import telemetry
        dialog = Gtk.MessageDialog(
            transient_for=self.window, modal=True,
            message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.NONE,
            text=telemetry.OFF_TITLE)
        dialog.format_secondary_text(telemetry.OFF_MESSAGE)
        dialog.add_button(telemetry.OFF_FEEDBACK, 2)
        dialog.add_button(telemetry.OFF_TURN_OFF, 1)
        keep = dialog.add_button(telemetry.OFF_KEEP, Gtk.ResponseType.CANCEL)
        keep.get_style_context().add_class("suggested-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)

        def on_response(dlg, resp):
            dlg.destroy()
            sw = self._stats_switch
            if resp in (1, 2):
                # 'active' already says off; commit the held state to match.
                sw.set_state(False)
                telemetry.set_enabled(False)
                if resp == 2:
                    self._open_url(telemetry.FEEDBACK_URL)
            else:
                # Kept (or closed): move the knob back without re-asking.
                self._stats_reverting = True
                sw.set_active(True)
                sw.set_state(True)
                self._stats_reverting = False

        dialog.connect("response", on_response)
        dialog.show_all()
        return False

    def _on_check_updates(self, _btn):
        self._check_btn.set_sensitive(False)
        self._update_status.set_text("Checking…")
        self._update_actions.hide()

        def worker():
            result = updates.check()
            GLib.idle_add(self._show_update_result, result)

        threading.Thread(target=worker, daemon=True).start()

    def _show_update_result(self, result):
        self._check_btn.set_sensitive(True)
        if result.error:
            self._update_status.set_text(f"Couldn't check: {result.error}")
            self._update_actions.hide()
        elif result.update_available:
            note = (
                f"Update available: {result.latest} (you have "
                f"{updates.current_version()})"
            )
            self._update_url = result.url
            # One-click install where we can drive the package manager
            # safely: a .deb (apt) or an Arch package (pacman). Everywhere
            # else, say what to run.
            self._deb_url = updates.install_url(result)
            if not self._deb_url:
                hint = updates.manual_update_hint()
                if hint:
                    note += f"\n{hint}"
            self._update_status.set_text(note)
            self._update_btn.set_visible(bool(self._deb_url))
            self._update_actions.show()
        else:
            self._update_status.set_text("You're up to date.")
            self._update_actions.hide()
        return False

    def _on_open_download(self, _btn):
        Gtk.show_uri_on_window(self.window, self._update_url, Gdk.CURRENT_TIME)

    def _on_update_now(self, _btn):
        if not self._deb_url:
            return
        self._update_btn.set_sensitive(False)
        self._check_btn.set_sensitive(False)
        self._update_status.set_text("Downloading update…")

        def worker():
            try:
                path = updates.download_update(self._deb_url)
            except Exception as exc:  # network/disk failure
                GLib.idle_add(self._install_failed, f"Download failed: {exc}")
                return
            GLib.idle_add(
                lambda: self._update_status.set_text(
                    "Installing… enter your password in the dialog."
                )
            )
            ok, msg = updates.install_update(path)
            try:
                os.remove(path)
            except OSError:
                pass
            GLib.idle_add(self._install_done, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _install_failed(self, message):
        self._update_status.set_text(message)
        self._update_btn.set_sensitive(True)
        self._check_btn.set_sensitive(True)
        return False

    def _install_done(self, ok, msg):
        if ok:
            self._update_status.set_text("Updated — restarting Clippy…")
            self._controller.restart_for_update()
        else:
            self._install_failed(f"Update failed: {msg}")
        return False

    def _on_sound(self, active):
        settings.set_value("sound_on_copy", active)

    def _on_sound_choice(self, combo):
        sid = combo.get_active_id()
        if sid:
            settings.set_value("sound_choice", sid)
            sound.play(sid)  # audition the pick

    def _on_plain(self, active):
        settings.set_value("always_plain_text", active)

    def _on_keep(self, active):
        settings.set_value("keep_clipboard", active)

    def _on_retention(self, combo):
        key = combo.get_active_id()
        if key:
            settings.set_value("retention", key)
            storage.apply_retention()
            self._controller.settings_changed()

    def _on_clear(self, _btn):
        dlg = Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.OK_CANCEL,
            text="Clear all clipboard history?",
        )
        dlg.format_secondary_text("Pinned items are removed too. This cannot be undone.")
        if dlg.run() == Gtk.ResponseType.OK:
            storage.clear(include_pinned=True)
            self._controller.settings_changed()
        dlg.destroy()

    def _set_capturing(self, on: bool) -> None:
        """Enter/leave key capture, and tell the desktop: on Plasma, KWin acts
        on an already-bound combo before this window sees it, so global
        shortcuts are suspended while we record. That suspension is global and
        outlives us, hence the timeout and the hide() hook -- it must never be
        left on."""
        if on == self._capturing:
            return
        self._capturing = on
        desktop = setup.shortcut_backend()
        timer = getattr(self, "_capture_timer", None)
        if timer is not None:
            GLib.source_remove(timer)
            self._capture_timer = None
        if on:
            getattr(desktop, "begin_capture", lambda: None)()
            self._capture_timer = GLib.timeout_add_seconds(20, self._capture_timeout)
        else:
            getattr(desktop, "end_capture", lambda: None)()

    def _capture_timeout(self):
        self._capture_timer = None
        if self._capturing:
            self._set_capturing(False)
            self._sc_btn.get_style_context().remove_class("capturing")
            self._sc_btn.set_label(self._current_combo_text())
        return False

    def _on_capture_start(self, _btn):
        self._set_capturing(True)
        self._sc_btn.set_label("Press keys… (Esc to cancel)")
        self._sc_btn.get_style_context().add_class("capturing")

    def _finish_capture(self, mods, key):
        self._set_capturing(False)
        self._sc_btn.get_style_context().remove_class("capturing")
        if setup.spawn_command() is None:
            self._sc_desc.set_text(
                "Install the launcher first (run scripts/install.sh)."
            )
            self._sc_btn.set_label(self._current_combo_text())
            return
        desktop = setup.shortcut_backend()
        if not desktop.can_bind():
            # Nowhere to write it -- record the choice so the label is right and
            # point at `clippy setup-shortcut`, which prints the manual steps.
            settings.set_value("shortcut", {"modifiers": mods, "key": key})
            self._sc_btn.set_label(_combo_text(mods, key))
            self._sc_desc.set_text(
                f"{desktop.label} shortcuts can't be set from here — "
                "run `clippy setup-shortcut` for the steps."
            )
            return
        # We only ever rewrite our own managed block, so a binding the user
        # wrote by hand survives this and both fire on the same press. Saying so
        # beats silently leaving a duplicate for them to find later.
        hand = setup.read_unmanaged_shortcut()
        if setup.set_shortcut(mods, key):
            settings.set_value("shortcut", {"modifiers": mods, "key": key})
            self._sc_btn.set_label(_combo_text(mods, key))
            if hand:
                self._sc_desc.set_text(
                    f"Saved. You also have {_combo_text(*hand)} bound to Clippy "
                    "by hand — remove it yourself if you don't want both."
                )
            else:
                self._sc_desc.set_text("Saved. Try it now.")
        else:
            self._sc_btn.set_label(self._current_combo_text())
            self._sc_desc.set_text(
                f"Could not write the {desktop.label} shortcut."
            )

    def _on_key(self, _w, event):
        if self._capturing:
            if event.keyval == Gdk.KEY_Escape:
                self._set_capturing(False)
                self._sc_btn.get_style_context().remove_class("capturing")
                self._sc_btn.set_label(self._current_combo_text())
                return True
            if event.keyval in _MOD_KEYS:
                return True  # wait for a non-modifier key
            key = Gdk.keyval_name(Gdk.keyval_to_lower(event.keyval)) or ""
            self._finish_capture(_mods_from_state(event.state), key)
            return True
        if event.keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        return False

    # -- show / hide ------------------------------------------------------
    def show(self):
        self._sc_btn.set_label(self._current_combo_text())
        self.window.show_all()
        self.window.present()
        # Live-refresh the peer bulbs + "checked Ns ago" while the window is open,
        # so status reflects the background liveness sweeps. Cancelled on hide.
        if getattr(self, "_sync_timer", None) is None and (
                hasattr(self, "_peers_box") or hasattr(self, "_iphone_box")):
            self._refresh_peers()
            self._refresh_iphones()
            self._sync_timer = GLib.timeout_add_seconds(2, self._sync_tick)

    def _sync_tick(self):
        if not self.window.get_visible():
            self._sync_timer = None
            return False
        self._refresh_peers()
        self._refresh_iphones()
        return True

    def hide(self):
        if self._capturing:
            self._set_capturing(False)
            self._sc_btn.get_style_context().remove_class("capturing")
            self._sc_btn.set_label(self._current_combo_text())
        if getattr(self, "_sync_timer", None) is not None:
            GLib.source_remove(self._sync_timer)
            self._sync_timer = None
        self.window.hide()
