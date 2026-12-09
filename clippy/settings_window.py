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
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import config, settings, setup, sound, storage, updates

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
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        self.window.set_resizable(False)
        self.window.set_default_size(460, -1)
        self.window.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        self.window.connect("delete-event", lambda *_: (self.hide(), True)[1])
        self.window.connect("key-press-event", self._on_key)

        self._build()

    # -- UI helpers -------------------------------------------------------
    def _switch_row(self, box, label, desc, active, on_toggle):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        name = Gtk.Label(label=label)
        name.set_xalign(0.0)
        name.get_style_context().add_class("settings-label")
        text.pack_start(name, False, False, 0)
        if desc:
            d = Gtk.Label(label=desc)
            d.set_xalign(0.0)
            d.set_line_wrap(True)
            d.get_style_context().add_class("settings-desc")
            text.pack_start(d, False, False, 0)
        row.pack_start(text, True, True, 0)

        sw = Gtk.Switch()
        sw.set_active(active)
        sw.set_valign(Gtk.Align.CENTER)
        sw.connect("notify::active", lambda s, _p: on_toggle(s.get_active()))
        row.pack_end(sw, False, False, 0)
        box.pack_start(row, False, False, 0)
        return sw

    # -- sync section -----------------------------------------------------
    def _build_sync_section(self, body, prefs):
        from . import sync as sync_mod
        self._switch_row(
            body, "Sync clipboard over LAN",
            "Encrypted sync with paired devices on your network. "
            "Restart Clippy after changing this.",
            bool(prefs.get("sync_enabled")), self._on_sync_enabled,
        )

        def note(text):
            lbl = Gtk.Label(label=text)
            lbl.set_xalign(0.0)
            lbl.set_line_wrap(True)
            lbl.get_style_context().add_class("settings-desc")
            body.pack_start(lbl, False, False, 0)
            return lbl

        if not sync_mod.sync_available():
            note(sync_mod.missing_packages_hint())
            return
        engine = getattr(self._controller, "sync", None)
        if engine is None:
            note("Enable sync above, then restart Clippy to pair devices.")
            return

        st = engine.status()
        note(f"This device: {st['device']}  ·  {st['fingerprint']}")

        # Pairing and every clip from a peer arrive inbound. A firewall that
        # drops them leaves this tab looking healthy, so say it here, where
        # the user is about to pair, with a way to act on it.
        self._fw_card = self._build_firewall_card()
        if self._fw_card is not None:
            body.pack_start(self._fw_card, False, False, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        show_btn = Gtk.Button(label="Show pairing code")
        show_btn.connect("clicked", self._on_show_code)
        btn_row.pack_start(show_btn, False, False, 0)
        self._sync_entry = Gtk.Entry()
        self._sync_entry.set_placeholder_text("Enter code from other device")
        self._sync_entry.set_max_length(6)
        self._sync_entry.set_width_chars(8)
        btn_row.pack_start(self._sync_entry, True, True, 0)
        pair_btn = Gtk.Button(label="Pair")
        pair_btn.connect("clicked", self._on_pair_clicked)
        btn_row.pack_start(pair_btn, False, False, 0)
        body.pack_start(btn_row, False, False, 0)

        # Max media size to sync.
        size_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        size_lbl = Gtk.Label(label="Max media size to sync")
        size_lbl.set_xalign(0.0)
        size_lbl.get_style_context().add_class("settings-label")
        size_row.pack_start(size_lbl, True, True, 0)
        self._sync_size = Gtk.ComboBoxText()
        self._size_opts = [("128 MB", 128), ("256 MB", 256), ("512 MB", 512),
                           ("1 GB", 1024), ("2 GB", 2048)]
        cur_mb = int(settings.get("sync_max_bytes")) // (1024 * 1024)
        for label, mb in self._size_opts:
            self._sync_size.append(str(mb), label)
        self._sync_size.set_active_id(str(min(self._size_opts, key=lambda o: abs(o[1] - cur_mb))[1]))
        self._sync_size.connect("changed", self._on_sync_size)
        size_row.pack_end(self._sync_size, False, False, 0)
        body.pack_start(size_row, False, False, 0)

        self._sync_status_lbl = note("")
        # Per-device list: one row each (name + online dot + Unpair button),
        # rebuilt by _refresh_peers().
        self._peers_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        body.pack_start(self._peers_box, False, False, 0)
        self._sync_check_lbl = note("")
        self._sync_check_lbl.get_style_context().add_class("settings-desc")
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

    def _build_iphone_section(self, body):
        """Add / list / remove iPhones that reach Clippy through a Shortcut.

        Setup is meant to need no typing and no terminal: a name, one QR code
        to scan, and the firewall fixed from here. The steps turn green by
        themselves as the phone checks in."""
        self._note(body,
                   "Copy on your iPhone and paste here, or the other way round, "
                   "with an iOS Shortcut. Clips travel unencrypted on your local "
                   "network; only devices on it can connect.")
        bridge = getattr(self._controller, "bridge", None)
        if bridge is None:
            self._note(body, "The iPhone bridge failed to start. Restart Clippy.")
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
            body.pack_start(card.widget, False, False, 0)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        # A real label, not only a placeholder: GTK hides the placeholder as
        # soon as the field has focus, and in this tab it keeps focus, so the
        # hint vanished for good after one click.
        name_lbl = Gtk.Label(label="iPhone name")
        name_lbl.get_style_context().add_class("settings-label")
        add_row.pack_start(name_lbl, False, False, 0)
        self._iphone_name = Gtk.Entry()
        self._iphone_name.set_placeholder_text("e.g. David's iPhone (optional)")
        self._iphone_name.set_max_length(60)
        self._iphone_name.connect("activate", self._on_iphone_add)
        add_row.pack_start(self._iphone_name, True, True, 0)
        add_btn = Gtk.Button(label="Add iPhone")
        add_btn.get_style_context().add_class("normal-btn")
        add_btn.connect("clicked", self._on_iphone_add)
        add_row.pack_start(add_btn, False, False, 0)
        body.pack_start(add_row, False, False, 0)

        # The link panel: shown after Add (or "Show code"), until linked.
        self._iphone_setup = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._iphone_setup.set_no_show_all(True)
        self._iphone_step1 = self._note(self._iphone_setup, "")
        self._iphone_setup.pack_start(self._shortcut_codes(), False, False, 0)
        self._iphone_step1b = self._note(self._iphone_setup, "")
        self._iphone_qr = Gtk.Image()
        self._iphone_qr.set_halign(Gtk.Align.CENTER)
        self._iphone_setup.pack_start(self._iphone_qr, False, False, 0)
        self._iphone_step2 = self._note(self._iphone_setup, "")
        setup_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        copy_link = Gtk.Button(label="Copy link text")
        copy_link.get_style_context().add_class("normal-btn")
        copy_link.set_tooltip_text("What the QR code holds, for a phone that can't "
                                   "scan it. It contains the key: keep it private.")
        copy_link.connect("clicked", self._on_iphone_copy_link)
        setup_btns.pack_start(copy_link, False, False, 0)
        done = Gtk.Button(label="Done")
        done.get_style_context().add_class("normal-btn")
        done.connect("clicked", lambda _b: self._iphone_close_setup())
        setup_btns.pack_end(done, False, False, 0)
        self._iphone_setup.pack_start(setup_btns, False, False, 0)
        body.pack_start(self._iphone_setup, False, False, 0)
        self._iphone_linking = None      # (id, link text) while the panel is up

        self._iphone_msg = self._note(body, "")
        self._iphone_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        body.pack_start(self._iphone_box, False, False, 0)
        self._iphone_where = self._note(body, "")
        self._refresh_iphones()

    def _shortcut_codes(self):
        """One small QR code per shared shortcut, named under it. Setup happens
        at the computer but the links must open on the iPhone, so they are
        codes to scan with the Camera, not buttons."""
        from . import iphone
        grid = Gtk.FlowBox()
        grid.set_selection_mode(Gtk.SelectionMode.NONE)
        grid.set_homogeneous(True)
        grid.set_min_children_per_line(3)
        grid.set_max_children_per_line(5)
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)
        for i, (name, url) in enumerate(iphone.SHORTCUTS, 1):
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            pix = _qr_pixbuf(url, scale=3)
            if pix is not None:
                cell.pack_start(Gtk.Image.new_from_pixbuf(pix), False, False, 0)
            lbl = Gtk.Label()
            lbl.set_markup(f"<b>{i}.</b> <a href=\"{GLib.markup_escape_text(url)}\">"
                           f"{GLib.markup_escape_text(name)}</a>")
            lbl.set_line_wrap(True)
            lbl.set_justify(Gtk.Justification.CENTER)
            lbl.set_max_width_chars(16)
            lbl.set_tooltip_text(url)
            cell.pack_start(lbl, False, False, 0)
            grid.add(cell)
        return grid

    def _on_iphone_add(self, _w):
        bridge = getattr(self._controller, "bridge", None)
        if bridge is None:
            return
        rec = bridge.add_phone(self._iphone_name.get_text())
        try:
            bridge.start()
        except OSError as exc:
            bridge.remove_phone(rec["id"])
            self._iphone_msg.set_text(
                f"Clippy can't listen on port {bridge.port}: {exc}. "
                f"Another program may be using it.")
            return
        self._iphone_name.set_text("")
        self._iphone_show_setup(rec["id"], rec["name"], rec["link"])
        self._refresh_iphones()

    def _iphone_show_setup(self, pid, name, link):
        self._iphone_linking = (pid, link)
        self._iphone_step1.set_markup(
            f"<b>1.</b> On {GLib.markup_escape_text(name)}, scan each code with "
            f"the Camera and tap <b>Add Shortcut</b>. Keep their names: they call "
            f"each other by name.")
        self._iphone_step1b.set_markup(
            "<i>The last one sends automatically on every copy and needs the Clip "
            "app (TestFlight); with Clip from AltStore, pick Clip again in its "
            "trigger. Sending while the iPhone shares its connection: see "
            "docs/iphone-shortcut.md.</i>\n"
            "<b>2.</b> Run <b>Clippy Link</b> once and scan this code:")
        self._iphone_step2.set_text("Waiting for the iPhone…")
        # no_show_all keeps the panel hidden through the window's show_all();
        # lift it while the panel is up (show_all is a no-op on such a widget).
        self._iphone_setup.set_no_show_all(False)
        self._iphone_setup.show_all()
        pix = _qr_pixbuf(link)
        if pix is not None:
            self._iphone_qr.set_from_pixbuf(pix)
        else:
            self._iphone_qr.hide()
            self._iphone_step1.set_markup(
                self._iphone_step1.get_label()
                + "\n<i>Install qrencode to see the code, or use Copy link text.</i>")

    def _iphone_close_setup(self):
        self._iphone_linking = None
        self._iphone_setup.hide()
        self._iphone_setup.set_no_show_all(True)

    def _on_iphone_copy_link(self, _btn):
        if self._iphone_linking:
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(
                self._iphone_linking[1], -1)
            self._iphone_step2.set_text("Copied. Paste it into the shortcut when "
                                        "it asks for the code.")

    def _refresh_iphones(self):
        bridge = getattr(self._controller, "bridge", None)
        if bridge is None or not hasattr(self, "_iphone_box"):
            return
        st = bridge.status()
        for child in self._iphone_box.get_children():
            self._iphone_box.remove(child)
        phones = st.get("phones", [])
        if not phones and not self._iphone_linking:
            self._note(self._iphone_box,
                       "No iPhones yet. Next: type a name for your iPhone above and "
                       "click Add iPhone. A QR code appears; the Clippy shortcut on "
                       "the iPhone scans it once, and that's the whole setup.")
        for p in phones:
            self._iphone_box.pack_start(self._iphone_row(p), False, False, 0)
        self._iphone_box.show_all()
        if self._iphone_linking:
            pid = self._iphone_linking[0]
            me = next((p for p in phones if p["id"] == pid), None)
            if me is None:
                self._iphone_close_setup()
            elif me.get("linked"):
                self._iphone_step2.set_markup(
                    f"<span foreground='{self._DOT_ONLINE}'>●</span>  "
                    f"<b>{GLib.markup_escape_text(me['name'])} is linked ✓</b>  "
                    f"Tip: Settings → Accessibility → Touch → Back Tap runs "
                    f"the shortcut with a double tap.")
            elif me.get("last_problem"):
                self._iphone_step2.set_text(f"Problem: {me['last_problem']}")
        if phones:
            state = (f"Listening on {st['host']} ({st['ip']}), port {st['port']}."
                     if st.get("running") else
                     f"Not listening: port {st['port']} may be in use. Restart Clippy.")
            self._iphone_where.set_text(state)
        else:
            self._iphone_where.set_text("")

    def _iphone_row(self, p):
        import time
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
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
        rm = Gtk.Button(label="Remove")
        rm.get_style_context().add_class("danger")
        rm.set_valign(Gtk.Align.CENTER)
        rm.connect("clicked", self._on_iphone_remove, p)
        row.pack_end(rm, False, False, 0)
        code = Gtk.Button(label="Show code")
        code.get_style_context().add_class("normal-btn")
        code.set_valign(Gtk.Align.CENTER)
        code.connect("clicked", self._on_iphone_code, p)
        row.pack_end(code, False, False, 0)
        return row

    def _on_iphone_code(self, _btn, p):
        bridge = getattr(self._controller, "bridge", None)
        try:
            link = bridge.link_text(p["id"])
        except Exception:
            return
        self._iphone_show_setup(p["id"], p["name"], link)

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
        code = engine.enter_pairing()
        extra = ""
        if getattr(self, "_fw_block", None):
            extra = "\nAllow the firewall above first, or pairing will fail."
        self._sync_status_lbl.set_markup(
            f"Pairing code: <b>{code}</b> — enter it on the other device "
            f"within 2 minutes.{GLib.markup_escape_text(extra)}")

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
            empty = Gtk.Label(label="No paired devices yet.")
            empty.set_xalign(0.0)
            empty.get_style_context().add_class("settings-desc")
            self._peers_box.pack_start(empty, False, False, 0)
        else:
            for p in peers:
                self._peers_box.pack_start(self._peer_row(engine, p), False, False, 0)
            for s in stale:
                self._peers_box.pack_start(self._stale_row(engine, s), False, False, 0)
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
        name = Gtk.Label(label=peer["name"])
        name.set_xalign(0.0)
        name.get_style_context().add_class("settings-label")
        row.pack_start(name, True, True, 0)
        unpair = Gtk.Button(label="Unpair")
        unpair.get_style_context().add_class("danger")
        unpair.connect("clicked", self._on_unpair, peer)
        row.pack_end(unpair, False, False, 0)
        return row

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

    def _add_page(self, notebook, title):
        """Add a notebook tab whose content scrolls only if it outgrows the
        screen cap (the Sync tab does, once several devices are paired); short
        tabs never scroll, which is the whole point of splitting into tabs."""
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.get_style_context().add_class("settings-page")
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.set_propagate_natural_height(True)
        sc.set_propagate_natural_width(True)
        # Leave room for the title, tab strip and Close row (all outside the page).
        sc.set_max_content_height(max(300, self._screen_cap() - 130))
        sc.set_overlay_scrolling(False)
        sc.add(page)
        notebook.append_page(sc, Gtk.Label(label=title))
        return page

    def _build(self):
        prefs = settings.load()

        # Title + tabs + a fixed Close row. Splitting the sections into tabs
        # keeps each view short enough to fit without scrolling; the title and
        # Close button live outside the notebook so they're always visible.
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.get_style_context().add_class("settings-body")
        self.window.add(outer)

        title = Gtk.Label(label="Clippy Settings")
        title.set_xalign(0.0)
        title.get_style_context().add_class("settings-title")
        outer.pack_start(title, False, False, 0)

        notebook = Gtk.Notebook()
        notebook.set_scrollable(True)
        outer.pack_start(notebook, True, True, 0)

        # ---- General --------------------------------------------------
        gen = self._add_page(notebook, "General")
        theme_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        theme_lbl = Gtk.Label(label="Theme")
        theme_lbl.set_xalign(0.0)
        theme_lbl.get_style_context().add_class("settings-label")
        theme_row.pack_start(theme_lbl, True, True, 0)
        self._theme = Gtk.ComboBoxText()
        for tid, tlabel in (("system", "Follow system"), ("dark", "Dark"), ("light", "Light")):
            self._theme.append(tid, tlabel)
        self._theme.set_active_id(prefs["theme_mode"])
        self._theme.connect("changed", self._on_theme_mode)
        theme_row.pack_end(self._theme, False, False, 0)
        gen.pack_start(theme_row, False, False, 0)

        self._switch_row(
            gen, "Open at login", None, bool(prefs["open_at_login"]),
            self._on_open_at_login,
        )
        self._switch_row(
            gen, "Sound on copy", "Play a short sound whenever you copy.",
            bool(prefs["sound_on_copy"]), self._on_sound,
        )

        sound_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        sound_lbl = Gtk.Label(label="Copy sound")
        sound_lbl.set_xalign(0.0)
        sound_lbl.get_style_context().add_class("settings-label")
        sound_row.pack_start(sound_lbl, True, True, 0)
        self._sound_choice = Gtk.ComboBoxText()
        valid_ids = set()
        for sid, slabel in sound.SOUND_CHOICES:
            self._sound_choice.append(sid, slabel)
            valid_ids.add(sid)
        stored = prefs.get("sound_choice")
        self._sound_choice.set_active_id(
            stored if stored in valid_ids else sound.DEFAULT_SOUND
        )
        self._sound_choice.connect("changed", self._on_sound_choice)
        preview = Gtk.Button(label="▶")
        preview.get_style_context().add_class("iconbtn")
        preview.set_tooltip_text("Preview")
        preview.connect(
            "clicked", lambda _b: sound.play(self._sound_choice.get_active_id())
        )
        sound_row.pack_end(preview, False, False, 0)
        sound_row.pack_end(self._sound_choice, False, False, 0)
        gen.pack_start(sound_row, False, False, 0)

        self._switch_row(
            gen, "Always paste as plain text",
            "When off, copied formatting is preserved on paste.",
            bool(prefs["always_plain_text"]), self._on_plain,
        )

        self._switch_row(
            gen, "Keep the clipboard when apps close",
            "Closing the app you copied from no longer empties the clipboard.",
            bool(prefs["keep_clipboard"]), self._on_keep,
        )

        sc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        sc_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        sc_lbl = Gtk.Label(label="Open Clippy")
        sc_lbl.set_xalign(0.0)
        sc_lbl.get_style_context().add_class("settings-label")
        sc_text.pack_start(sc_lbl, False, False, 0)
        self._sc_desc = Gtk.Label(label="Click, then press your key combo.")
        self._sc_desc.set_xalign(0.0)
        self._sc_desc.set_line_wrap(True)
        self._sc_desc.get_style_context().add_class("settings-desc")
        sc_text.pack_start(self._sc_desc, False, False, 0)
        sc_row.pack_start(sc_text, True, True, 0)
        self._sc_btn = Gtk.Button(label=self._current_combo_text())
        self._sc_btn.get_style_context().add_class("shortcut-btn")
        self._sc_btn.connect("clicked", self._on_capture_start)
        sc_row.pack_end(self._sc_btn, False, False, 0)
        gen.pack_start(sc_row, False, False, 0)

        # ---- History --------------------------------------------------
        hist = self._add_page(notebook, "History")
        ret_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        ret_lbl = Gtk.Label(label="Keep history for")
        ret_lbl.set_xalign(0.0)
        ret_lbl.get_style_context().add_class("settings-label")
        ret_row.pack_start(ret_lbl, True, True, 0)
        self._retention = Gtk.ComboBoxText()
        for key, label, _secs in config.RETENTION_OPTIONS:
            self._retention.append(key, label)
        self._retention.set_active_id(prefs["retention"])
        self._retention.connect("changed", self._on_retention)
        ret_row.pack_end(self._retention, False, False, 0)
        hist.pack_start(ret_row, False, False, 0)

        clear_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        clear_lbl = Gtk.Label(label="Clear all history now")
        clear_lbl.set_xalign(0.0)
        clear_lbl.get_style_context().add_class("settings-label")
        clear_row.pack_start(clear_lbl, True, True, 0)
        clear_btn = Gtk.Button(label="Clear history")
        clear_btn.get_style_context().add_class("normal-btn")
        clear_btn.get_style_context().add_class("danger")
        clear_btn.connect("clicked", self._on_clear)
        clear_row.pack_end(clear_btn, False, False, 0)
        hist.pack_start(clear_row, False, False, 0)

        # ---- Sync -----------------------------------------------------
        syncp = self._add_page(notebook, "Sync")
        self._build_sync_section(syncp, prefs)

        iph = self._add_page(notebook, "iPhone")
        self._build_iphone_section(iph)

        # ---- About ----------------------------------------------------
        about = self._add_page(notebook, "About")
        self._switch_row(
            about, "Check for updates automatically",
            "Periodically check GitHub for a newer version.",
            bool(prefs["auto_check_updates"]), self._on_auto_updates,
        )
        about_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        about_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        ver_lbl = Gtk.Label(label=f"Clippy {updates.current_version()}")
        ver_lbl.set_xalign(0.0)
        ver_lbl.get_style_context().add_class("settings-label")
        about_text.pack_start(ver_lbl, False, False, 0)
        self._update_status = Gtk.Label(label="")
        self._update_status.set_xalign(0.0)
        self._update_status.set_line_wrap(True)
        self._update_status.get_style_context().add_class("settings-desc")
        about_text.pack_start(self._update_status, False, False, 0)
        about_row.pack_start(about_text, True, True, 0)

        self._check_btn = Gtk.Button(label="Check for updates")
        self._check_btn.get_style_context().add_class("normal-btn")
        self._check_btn.connect("clicked", self._on_check_updates)
        about_row.pack_end(self._check_btn, False, False, 0)
        about.pack_start(about_row, False, False, 0)

        # Action row shown only when an update is available.
        self._update_url = updates.RELEASES_PAGE
        self._deb_url = None
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.END)
        actions.set_no_show_all(True)
        self._update_actions = actions

        self._update_btn = Gtk.Button(label="Update now")
        self._update_btn.get_style_context().add_class("normal-btn")
        self._update_btn.connect("clicked", self._on_update_now)
        self._update_btn.set_no_show_all(True)
        actions.pack_start(self._update_btn, False, False, 0)

        self._download_btn = Gtk.Button(label="Open download page")
        self._download_btn.get_style_context().add_class("normal-btn")
        self._download_btn.connect("clicked", self._on_open_download)
        actions.pack_start(self._download_btn, False, False, 0)
        about.pack_start(actions, False, False, 0)

        # ---- Close (always visible, outside the tabs) -----------------
        close_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        close_btn = Gtk.Button(label="Close")
        close_btn.get_style_context().add_class("normal-btn")
        close_btn.connect("clicked", lambda _b: self.hide())
        close_row.pack_end(close_btn, False, False, 0)
        outer.pack_start(close_row, False, False, 12)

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
            # One-click install only where we can drive the package manager
            # safely — a .deb install. Everywhere else, say what to run.
            self._deb_url = (
                result.deb_url if updates.self_install_supported() else None
            )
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
                path = updates.download_deb(self._deb_url)
            except Exception as exc:  # network/disk failure
                GLib.idle_add(self._install_failed, f"Download failed: {exc}")
                return
            GLib.idle_add(
                lambda: self._update_status.set_text(
                    "Installing… enter your password in the dialog."
                )
            )
            ok, msg = updates.install_deb(path)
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
