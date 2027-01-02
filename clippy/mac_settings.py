"""macOS Settings window (PyObjC / AppKit).

Same structure as the Linux settings: a sidebar (General, History, Device sync,
About) and pages of cards. Opened from the menubar "Settings…" item and the
panel's gear. UI work that
starts on a worker thread is marshalled back to the main thread.

Untested on Linux CI — validated on a Mac.
"""
from __future__ import annotations

import threading

from . import config, exclusions, settings, sound, updates

_W, _H, _SIDE = 720.0, 520.0, 190.0     # window and sidebar
_PAD = 28.0                            # around a page
_PAGES = (("general", "General", "gearshape.fill"),
          ("history", "History", "clock"),
          ("sync", "Device sync", "arrow.triangle.2.circlepath"),
          ("about", "About", "info.circle"))
_THEMES = (("system", "Follow system"), ("dark", "Dark"), ("light", "Light"))

try:
    import objc
    from AppKit import (
        NSApp, NSButton, NSBezelStyleRounded, NSColor,
        NSImage, NSImageScaleProportionallyUpOrDown, NSImageView,
        NSMakeRect, NSMakeSize, NSPopover, NSPopUpButton, NSTextField,
        NSTrackingArea, NSView, NSViewController, NSWindow,
        NSWindowStyleMaskClosable, NSWindowStyleMaskMiniaturizable,
        NSWindowStyleMaskTitled, NSBackingStoreBuffered, NSFont, NSScrollView,
        NSSwitch, NSVisualEffectView, NSWindowStyleMaskFullSizeContentView,
    )
    from Foundation import NSObject, NSTimer
    from . import mac_style as ui
    _HAVE_APPKIT = True
except Exception:  # pragma: no cover
    _HAVE_APPKIT = False
    NSObject = object
    NSView = object


def _button(title, target, action, small=False):
    """A standard push button, sized to its title."""
    b = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 80, 28))
    b.setTitle_(title)
    b.setBezelStyle_(NSBezelStyleRounded)
    if small:
        b.setControlSize_(1)
        b.setFont_(ui.font(11))
    b.setTarget_(target)
    b.setAction_(action)
    b.sizeToFit()
    return b


def _switch(on, target, action):
    s = NSSwitch.alloc().initWithFrame_(NSMakeRect(0, 0, 40, 24))
    s.setState_(1 if on else 0)
    s.setTarget_(target)
    s.setAction_(action)
    s.sizeToFit()
    return s


def _popup(titles, index, target, action):
    p = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(0, 0, 150, 26), False)
    for t in titles:
        p.addItemWithTitle_(t)
    if index is not None:
        p.selectItemAtIndex_(index)
    p.setTarget_(target)
    p.setAction_(action)
    p.sizeToFit()
    return p


class _Page:
    """Stacks a title, headings and cards from the top of a flipped view."""

    def __init__(self, title):
        self.w = _W - _SIDE
        self.view = ui.Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, self.w, _H))
        self.y = _PAD + 6
        self._put(ui.text(title, 22, NSColor.labelColor(), ui.SEMIBOLD), _PAD, 12)

    def _put(self, view, x, after):
        view.setFrameOrigin_((x, self.y))
        self.view.addSubview_(view)
        self.y += view.frame().size.height + after

    def heading(self, title, marker=None):
        self.y += 12
        lbl = ui.text(title, 13, NSColor.labelColor(), ui.SEMIBOLD)
        if marker is not None:
            marker.setFrameOrigin_((_PAD + 4 + lbl.frame().size.width + 6, self.y))
            self.view.addSubview_(marker)
        self._put(lbl, _PAD + 4, 8)

    def card(self, rows):
        box = _card(self.w - 2 * _PAD, rows)
        self._put(box, _PAD, 6)
        return box

    def fit(self):
        self.view.setFrameSize_((self.w, max(_H, self.y + _PAD)))


def _row(label, desc=None, *controls):
    """One row of a card. ``desc`` is a string, or a label kept by the caller
    because its text changes."""
    return (label, desc, controls)


def _desc(text=""):
    return ui.text(text, 11.5, NSColor.secondaryLabelColor())


def _card(width, rows):
    """A rounded card: label and description on the left, controls on the right,
    a hairline between rows."""
    box = ui.box(NSMakeRect(0, 0, width, 10), fill=_card_fill,
                 edge=lambda: ui.color("border"), radius=12.0)
    y = 0.0
    for i, (label, desc, controls) in enumerate(rows):
        if i:
            box.addSubview_(ui.box(NSMakeRect(16, y, width - 32, 1),
                                   fill=lambda: ui.color("border")))
        h = 58.0 if desc is not None else 46.0
        x = width - 16
        for c in reversed(controls):
            size = c.frame().size
            x -= size.width
            c.setFrameOrigin_((x, y + (h - size.height) / 2))
            box.addSubview_(c)
            x -= 8
        room = max(40.0, x - 16)
        if not hasattr(label, "setFrameOrigin_"):
            label = ui.text(label, 13, NSColor.labelColor())
        lh = label.frame().size.height
        if desc is not None:
            if isinstance(desc, str):
                desc = _desc(desc)
            dh = desc.frame().size.height
            top = y + (h - lh - 2 - dh) / 2
            desc.setFrame_(NSMakeRect(16, top + lh + 2, room, dh))
            box.addSubview_(desc)
        else:
            top = y + (h - lh) / 2
        label.setFrame_(NSMakeRect(16, top, min(room, label.frame().size.width), lh))
        box.addSubview_(label)
        y += h
    box.setFrameSize_((width, y))
    return box


def _card_fill():
    return ui.color("tile") if ui.is_dark() else NSColor.whiteColor()


class HelpMarker(NSView):
    """A '?' in a circle that pops a small explanatory bubble on hover.

    Tooltips render unreliably (empty) in this background/agent app, so we use
    an NSPopover driven by a tracking area instead — same hover UX, full
    control over the content."""

    def initWithText_frame_(self, text, frame):
        self = objc.super(HelpMarker, self).initWithFrame_(frame)
        if self is None:
            return None
        self._text = text
        self._popover = None
        iv = NSImageView.alloc().initWithFrame_(
            NSMakeRect(0, 0, frame.size.width, frame.size.height))
        try:
            img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                "questionmark.circle", "Help")
            if img is not None:
                img.setTemplate_(True)
                iv.setImage_(img)
                iv.setImageScaling_(NSImageScaleProportionallyUpOrDown)
                iv.setContentTintColor_(NSColor.secondaryLabelColor())
        except Exception:
            pass
        self.addSubview_(iv)
        return self

    def updateTrackingAreas(self):
        objc.super(HelpMarker, self).updateTrackingAreas()
        for ta in list(self.trackingAreas()):
            self.removeTrackingArea_(ta)
        opts = 0x01 | 0x80    # NSTrackingMouseEnteredAndExited | ActiveAlways
        self.addTrackingArea_(NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), opts, self, None))

    def mouseEntered_(self, _ev):
        if self._popover is not None:
            return
        pad, w = 12.0, 300.0
        tf = NSTextField.wrappingLabelWithString_(self._text)
        tf.setFont_(NSFont.systemFontOfSize_(12))
        tf.setPreferredMaxLayoutWidth_(w - 2 * pad)
        h = tf.fittingSize().height
        tf.setFrame_(NSMakeRect(pad, pad, w - 2 * pad, h))
        content = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, w, h + 2 * pad))
        content.addSubview_(tf)
        vc = NSViewController.alloc().init()
        vc.setView_(content)
        pop = NSPopover.alloc().init()
        pop.setContentViewController_(vc)
        pop.setContentSize_(NSMakeSize(w, h + 2 * pad))
        pop.setBehavior_(0)            # ApplicationDefined — we close it on exit,
                                       # so a click elsewhere won't dismiss it
        pop.showRelativeToRect_ofView_preferredEdge_(self.bounds(), self, 1)  # below
        self._popover = pop

    def mouseExited_(self, _ev):
        if self._popover is not None:
            self._popover.close()
            self._popover = None


def _help_marker(tip, x, y, sz=15):
    """A '?'-in-a-circle hover marker (see HelpMarker)."""
    return HelpMarker.alloc().initWithText_frame_(tip, NSMakeRect(x, y, sz, sz))


def _alert_icon(symbol, color=None):
    """A themed SF-Symbol icon for an NSAlert — replaces the generic app/Python
    icon AND fills NSAlert's reserved icon slot (so it isn't an empty void)."""
    try:
        from AppKit import NSImageSymbolConfiguration
        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, None)
        if img is None:
            return None
        cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(40.0, 0.0)
        if color is not None:
            try:
                ccfg = NSImageSymbolConfiguration.configurationWithHierarchicalColor_(color)
                cfg = cfg.configurationByApplyingConfiguration_(ccfg)
            except Exception:
                pass
        return img.imageByApplyingSymbolConfiguration_(cfg) or img
    except Exception:
        return None


class NavRow(NSView):
    """One entry of the sidebar: icon and name, tinted when its page is open."""

    def set_up(self, title, symbol, ctrl, key):
        self._ctrl, self._key = ctrl, key
        self._back = ui.box(self.bounds(), fill=lambda: ui.color("accent_soft"), radius=8.0)
        self.addSubview_(self._back)
        self._icon = ui.symbol(symbol, 16, NSColor.secondaryLabelColor())
        self._icon.setFrameOrigin_((10, 8))
        self.addSubview_(self._icon)
        lbl = ui.text(title, 13, NSColor.labelColor(), ui.MEDIUM)
        lbl.setFrameOrigin_((36, (32 - lbl.frame().size.height) / 2))
        self.addSubview_(lbl)
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_("AXButton")
        self.setAccessibilityLabel_(title)

    def set_active(self, on):
        self._back.setHidden_(not on)
        self._icon.setContentTintColor_(NSColor.controlAccentColor() if on
                                        else NSColor.secondaryLabelColor())

    def hitTest_(self, point):
        return self if objc.super(NavRow, self).hitTest_(point) is not None else None

    def mouseDown_(self, _event):
        self._ctrl.select_page(self._key)

    def accessibilityPerformPress(self):
        self._ctrl.select_page(self._key)
        return True


# Keep created controllers (and their windows) alive — without a strong ref the
# NSWindow can be released, leaving a dangling self.window that crashes on show().
_ALIVE = []


class SettingsController(NSObject):
    # Created via SettingsController.alloc().initWithEngine_(engine)
    def initWithEngine_(self, engine):
        self = objc.super(SettingsController, self).init()
        if self is None:
            return None
        self.engine = engine
        self._build()
        _ALIVE.append(self)
        return self

    def _build(self):
        style = (NSWindowStyleMaskTitled | NSWindowStyleMaskClosable
                 | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskFullSizeContentView)
        win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, _W, _H), style, NSBackingStoreBuffered, False)
        win.setReleasedWhenClosed_(False)      # we keep the controller; don't free on close
        win.setDelegate_(self)                 # close on click-away (windowDidResignKey_)
        win.setTitle_("Clippy Settings")
        win.setTitleVisibility_(1)             # hidden: the sidebar carries the name
        win.setTitlebarAppearsTransparent_(True)
        win.setMovableByWindowBackground_(True)
        win.center()
        root = ui.Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, _W, _H))
        root.setWantsLayer_(True)
        win.setContentView_(root)
        root.addSubview_(ui.Wash.alloc().initWithFrame_(root.bounds()))
        self.window = win

        side = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, _SIDE, _H))
        side.setMaterial_(7)                   # NSVisualEffectMaterialSidebar
        root.addSubview_(side)
        nav = ui.Flipped.alloc().initWithFrame_(NSMakeRect(0, 0, _SIDE, _H))
        side.addSubview_(nav)
        root.addSubview_(ui.box(NSMakeRect(_SIDE, 0, 1, _H), fill=lambda: ui.color("border")))

        y = 46.0                               # below the window's buttons
        icon = self._app_icon_image()
        if icon is not None:
            iv = NSImageView.alloc().initWithFrame_(NSMakeRect(18, y, 22, 22))
            iv.setImage_(icon)
            iv.setImageScaling_(NSImageScaleProportionallyUpOrDown)
            nav.addSubview_(iv)
        name = ui.text("Clippy", 15, NSColor.labelColor(), ui.SEMIBOLD)
        name.setFrameOrigin_((47, y + (22 - name.frame().size.height) / 2))
        nav.addSubview_(name)
        y += 38
        self._nav = {}
        for i, (key, title, symbol) in enumerate(_PAGES):
            row = NavRow.alloc().initWithFrame_(NSMakeRect(10, y, _SIDE - 20, 32))
            row.set_up(title, symbol, self, key)
            nav.addSubview_(row)
            self._nav[key] = row
            y += 36

        self._scroll = NSScrollView.alloc().initWithFrame_(
            NSMakeRect(_SIDE + 1, 0, _W - _SIDE - 1, _H))
        self._scroll.setDrawsBackground_(False)
        self._scroll.setHasVerticalScroller_(True)
        self._scroll.setAutohidesScrollers_(True)
        self._scroll.setAutomaticallyAdjustsContentInsets_(False)
        root.addSubview_(self._scroll)

        self._update_res = None        # last UpdateResult (set by checkUpdates_)
        self._peers_sig = None
        self._pages = {"general": self._general_page(), "history": self._history_page(),
                       "sync": self._sync_page(), "about": self._about_page()}
        self.select_page("general")
        self.refreshPeers()

    def select_page(self, key):
        for k, row in self._nav.items():
            row.set_active(k == key)
        self._scroll.setDocumentView_(self._pages[key].view)

    def _general_page(self):
        p = _Page("General")
        p.heading("Appearance")
        cur = settings.get("theme_mode")
        keys = [k for k, _l in _THEMES]
        self.theme_choice = _popup([label for _k, label in _THEMES],
                                   keys.index(cur) if cur in keys else 0,
                                   self, b"themeChanged:")
        p.card([_row("Theme", "Follow your Mac, or always use dark or light.",
                     self.theme_choice)])
        p.heading("Startup")
        self.login_cb = _switch(bool(settings.get("start_at_login")), self, b"toggleLogin:")
        p.card([_row("Open at login", None, self.login_cb)])

        p.heading("Sound")
        self.sound_cb = _switch(bool(settings.get("sound_on_copy")), self, b"toggleSound:")
        self._sound_ids = [sid for sid, _ in sound.SOUND_CHOICES]
        cur = settings.get("sound_choice")
        if cur not in self._sound_ids:
            cur = sound.DEFAULT_SOUND
        self.sound_choice = _popup(
            [label for _sid, label in sound.SOUND_CHOICES],
            self._sound_ids.index(cur) if cur in self._sound_ids else None,
            self, b"soundChoiceChanged:")
        play = _button("Play", self, b"previewSound:")
        p.card([_row("Sound on copy", "Play a short sound whenever you copy.", self.sound_cb),
                _row("Copy sound", None, self.sound_choice, play)])
        p.fit()
        return p

    def _history_page(self):
        p = _Page("History")
        self._ret_keys = [k for k, _l, _s in config.RETENTION_OPTIONS]
        cur = settings.get("retention")
        self.ret_choice = _popup(
            [label for _k, label, _s in config.RETENTION_OPTIONS],
            self._ret_keys.index(cur) if cur in self._ret_keys else None,
            self, b"retentionChanged:")
        self.clear_status = _desc("Pinned clips and clips in tabs are kept.")
        p.y += 6
        p.card([_row("Keep history for", "Older clips are removed. Pinned ones stay.",
                     self.ret_choice),
                _row("Clear history", self.clear_status,
                     _button("Clear…", self, b"clearHistory:"))])

        p.heading("Passwords")
        self.secret_cb = _switch(bool(settings.get("skip_secret_copies")), self,
                                 b"toggleSecret:")
        p.card([_row("Skip copies marked as secret",
                     "Password managers mark what they copy. Not kept, not synced.",
                     self.secret_cb)])

        p.heading("Excluded apps")
        self._excluded = exclusions.load()
        rows = []
        for i, it in enumerate(self._excluded):
            modes = [m for m, _l in exclusions.MODES]
            mode = _popup([label for _m, label in exclusions.MODES], modes.index(it["mode"]),
                          self, b"excludedModeChanged:")
            remove = _button("Remove", self, b"removeExcluded:", small=True)
            mode.setTag_(i)
            remove.setTag_(i)
            rows.append(_row(it["name"], None, mode, remove))
        rows.append(_row("Exclude an app", "Its copies are not saved, or never leave this Mac.",
                         _button("Add app…", self, b"addExcluded:")))
        p.card(rows)
        p.fit()
        return p

    def rebuildHistory_(self, _arg):
        shown = self._scroll.documentView() is self._pages["history"].view
        self._pages["history"] = self._history_page()
        if shown:
            self.select_page("history")

    def _rebuild_soon(self):
        # after the click is over: the button that was clicked goes away
        self.performSelector_withObject_afterDelay_(b"rebuildHistory:", None, 0.0)

    def toggleSecret_(self, sender):
        settings.set_value("skip_secret_copies", bool(sender.state()))

    def excludedModeChanged_(self, sender):
        it = self._excluded[int(sender.tag())]
        exclusions.set_rule(it["id"], it["name"],
                            exclusions.MODES[int(sender.indexOfSelectedItem())][0])
        self._rebuild_soon()

    def removeExcluded_(self, sender):
        it = self._excluded[int(sender.tag())]
        exclusions.set_rule(it["id"], it["name"], None)
        self._rebuild_soon()

    def _apps_to_exclude(self):
        """(bundle id, name) of the open apps and of those that clips came from."""
        from AppKit import NSBundle, NSFileManager, NSWorkspace
        from . import mac_source
        ws = NSWorkspace.sharedWorkspace()
        found = {}
        for a in ws.runningApplications():
            if a.activationPolicy() == 0 and a.bundleIdentifier():      # has a Dock icon
                found[str(a.bundleIdentifier())] = str(a.localizedName())
        for bid in mac_source.apps():
            url = None if bid in found else ws.URLForApplicationWithBundleIdentifier_(bid)
            if url is not None:
                name = str(NSFileManager.defaultManager().displayNameAtPath_(url.path()))
                found[bid] = name[:-4] if name.endswith(".app") else name
        skip = {it["id"].lower() for it in exclusions.load()}
        skip.add(str(NSBundle.mainBundle().bundleIdentifier() or "").lower())
        return sorted(((b, n) for b, n in found.items() if b.lower() not in skip),
                      key=lambda x: x[1].lower())

    def addExcluded_(self, sender):
        from AppKit import NSMenu, NSMenuItem
        menu = NSMenu.alloc().init()
        for bid, name in self._apps_to_exclude():
            it = menu.addItemWithTitle_action_keyEquivalent_(name, b"excludePicked:", "")
            it.setTarget_(self)
            it.setRepresentedObject_(bid)
        menu.addItem_(NSMenuItem.separatorItem())
        it = menu.addItemWithTitle_action_keyEquivalent_("Choose another app…",
                                                         b"excludeChoose:", "")
        it.setTarget_(self)
        menu.popUpMenuPositioningItem_atLocation_inView_(
            None, (0, sender.bounds().size.height + 4), sender)

    def excludePicked_(self, sender):
        exclusions.set_rule(str(sender.representedObject()), str(sender.title()), "ignore")
        self._rebuild_soon()

    def excludeChoose_(self, _sender):
        from AppKit import NSBundle, NSOpenPanel
        from Foundation import NSURL
        panel = NSOpenPanel.openPanel()
        panel.setDirectoryURL_(NSURL.fileURLWithPath_("/Applications"))
        panel.setAllowedFileTypes_(["app"])
        panel.setPrompt_("Exclude")
        if panel.runModal() != 1:
            return
        path = str(panel.URL().path())
        bundle = NSBundle.bundleWithPath_(path)
        bid = bundle.bundleIdentifier() if bundle is not None else None
        if bid:
            exclusions.set_rule(str(bid), path.rsplit("/", 1)[-1].removesuffix(".app"), "ignore")
            self._rebuild_soon()

    def _sync_page(self):
        p = _Page("Device sync")
        p.heading("Pair a device", _help_marker(
            "Not needed between two Apple devices on the same Apple ID — macOS "
            "Universal Clipboard (Continuity) already shares the clipboard.\n\n"
            "Device sync is handy when the devices use different Apple IDs "
            "(e.g. a work and a personal Mac), or between an Apple device and a "
            "Linux PC — Clippy runs on both.", 0, 0))
        self.code_field = NSTextField.alloc().initWithFrame_(NSMakeRect(0, 0, 120, 24))
        self.code_field.setPlaceholderString_("Code")
        self.pair_status = _desc("Show a code here, or enter the other device's code.")
        p.card([_row("Pairing code", self.pair_status, _button("Show code", self, b"showCode:")),
                _row("Code from the other device", None, self.code_field,
                     _button("Pair", self, b"pairNow:"))])
        p.heading("Your devices")
        self._peers_y = p.y
        self.peers_box = None
        p.fit()
        return p

    def _about_page(self):
        p = _Page("About")
        self.update_btn = _button("Check for updates", self, b"checkUpdates:")
        self.update_status = _desc(f"Version {updates.current_version()}")
        self.auto_cb = _switch(bool(settings.get("auto_check_updates")), self, b"toggleAuto:")
        self.stats_cb = _switch(bool(settings.get("usage_stats")), self, b"toggleStats:")
        p.y += 6
        p.card([_row("Clippy", self.update_status, self.update_btn),
                _row("Check for updates automatically", None, self.auto_cb)])
        p.heading("Privacy")
        p.card([_row("Share anonymous usage stats",
                     "Which features people use. Never what you copy.", self.stats_cb)])
        p.fit()
        return p

    def _app_icon_image(self):
        """The Clippy logo: bundled PNG if present, else the app's own icon."""
        try:
            p = config.BUNDLED_ICON
            if p.exists():
                img = NSImage.alloc().initByReferencingFile_(str(p))
                if img is not None and img.isValid():
                    return img
        except Exception:
            pass
        try:
            return NSImage.imageNamed_("NSApplicationIcon")
        except Exception:
            return None

    def show(self):
        try:
            NSApp().activateIgnoringOtherApps_(True)
        except Exception:
            pass
        self.window.makeKeyAndOrderFront_(None)
        self.window.orderFrontRegardless()
        # The controller is created once and reused, so the peer list built at
        # construction went stale — a device paired afterwards still showed "No
        # paired devices yet" here even though the menubar knew. Refresh on every
        # open, and tick while visible so a pairing that completes with this
        # window open appears, and the reachability bulbs stay live.
        self.refreshPeers()
        self._startPeerTimer()

    def _startPeerTimer(self):
        if getattr(self, "_peer_timer", None) is not None:
            return
        try:
            self._peer_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                2.0, self, b"tickPeers:", None, True)
        except Exception:
            self._peer_timer = None

    def _stopPeerTimer(self):
        t = getattr(self, "_peer_timer", None)
        if t is not None:
            try:
                t.invalidate()
            except Exception:
                pass
            self._peer_timer = None

    def tickPeers_(self, _timer):
        if not self.window.isVisible():
            self._stopPeerTimer()
            return
        self.refreshPeers()

    def windowDidResignKey_(self, note):
        # Close when the user clicks AWAY from our app. An in-app NSAlert
        # (Clear history, etc.) also resigns key, so only dismiss when the
        # whole app is no longer active — otherwise our own confirms would
        # close Settings out from under the dialog.
        try:
            if not NSApp().isActive():
                self.window.orderOut_(None)
                self._stopPeerTimer()
        except Exception:
            pass

    # -- main-thread helpers (camelCase: PyObjC turns underscores into colons) --
    def setUpdateStatus_(self, text):
        self.update_status.setStringValue_(text)

    def setPairStatus_(self, text):
        self.pair_status.setStringValue_(text)

    def refreshPeers(self):
        try:
            status = self.engine.status() if self.engine else {}
        except Exception:
            status = {}
        peers = status.get("peers", [])
        stale = status.get("stale", [])
        # Rebuilt only when something changed, so a button isn't replaced under
        # the pointer by the 2 s refresh.
        sig = ([(str(p["id"]), p["name"], bool(p.get("online"))) for p in peers],
               [(str(s["id"]), s["name"]) for s in stale])
        if sig == self._peers_sig:
            return
        self._peers_sig = sig
        if self.peers_box is not None:
            self.peers_box.removeFromSuperview()

        def small(title, action, pid):
            b = _button(title, self, action, small=True)
            b.setIdentifier_(str(pid))
            return b

        rows = []
        for p in peers:
            on = bool(p.get("online"))
            state = _desc("● Online" if on else "● Offline")
            if on:
                state.setTextColor_(NSColor.systemGreenColor())
            rename = small("Rename", b"renameClicked:", p["id"])
            own = p.get("device_name")
            rename.setToolTip_((f"It calls itself “{own}”. " if own and own != p["name"] else "")
                               + "Give it a name only this Mac sees.")
            rows.append(_row(p["name"], state, rename,
                             small("Unpair", b"unpairClicked:", p["id"])))
        for s in stale:
            state = _desc("⚠ Pair it again to keep syncing")
            state.setTextColor_(NSColor.systemOrangeColor())
            rows.append(_row(s["name"], state,
                             small("Remove", b"removeStaleClicked:", s["id"])))
        if not rows:
            rows = [_row("No paired devices yet", "Show a code here, and enter it on the "
                         "other device.")]
        page = self._pages["sync"]
        page.y = self._peers_y
        self.peers_box = page.card(rows)
        page.fit()

    def removeStaleClicked_(self, sender):
        if not self.engine:
            return
        pid = str(sender.identifier() or "")
        if pid:
            try:
                self.engine.forget_stale(pid)
            except Exception:
                pass
            self.refreshPeers()

    def renameClicked_(self, sender):
        from AppKit import NSAlert, NSTextField
        if not self.engine:
            return
        pid = str(sender.identifier() or "")
        peer = None
        try:
            peer = next((p for p in self.engine.status().get("peers", [])
                         if str(p["id"]) == pid), None)
        except Exception:
            pass
        if peer is None:
            return
        own = peer.get("device_name") or peer["name"]
        alert = NSAlert.alloc().init()
        alert.setMessageText_("Rename this device")
        alert.setInformativeText_(
            f"It calls itself “{own}”. The name you choose shows only on this "
            "Mac. Leave it empty to use the device's own name again.")
        field = NSTextField.alloc().initWithFrame_(NSMakeRect(0, 0, 260, 24))
        field.setPlaceholderString_(own)
        if peer["name"] != own:
            field.setStringValue_(peer["name"])
        alert.setAccessoryView_(field)
        alert.addButtonWithTitle_("Save")      # 1000, Return
        alert.addButtonWithTitle_("Cancel")
        alert.window().setInitialFirstResponder_(field)
        if alert.runModal() == 1000:
            try:
                self.engine.rename_peer(pid, str(field.stringValue() or ""))
            except Exception:
                pass
            self.refreshPeers()

    def unpairClicked_(self, sender):
        from AppKit import NSAlert, NSImage, NSMakeSize
        if not self.engine:
            return
        pid = str(sender.identifier() or "")
        if not pid:
            return
        name = pid
        try:
            for p in self.engine.status().get("peers", []):
                if str(p["id"]) == pid:
                    name = p["name"]
        except Exception:
            pass
        alert = NSAlert.alloc().init()
        alert.setMessageText_(f"Unpair “{name}”?")
        alert.setInformativeText_(
            "This Mac will stop syncing clipboard items with it. You can pair "
            "again anytime with a new code.")
        ic = _alert_icon("minus.circle", NSColor.systemRedColor())
        if ic is not None:
            alert.setIcon_(ic)
        up = alert.addButtonWithTitle_("Unpair")
        cancel = alert.addButtonWithTitle_("Cancel")
        try:
            up.setKeyEquivalent_("")
            up.setHasDestructiveAction_(True)
            cancel.setKeyEquivalent_("\r")
        except Exception:
            pass
        if alert.runModal() == 1000:
            try:
                self.engine.unpair(pid)
            except Exception:
                pass
            self.refreshPeers()

    # -- actions --------------------------------------------------------
    def checkUpdates_(self, sender):
        self.select_page("about")
        self.update_status.setStringValue_("Checking…")

        def work():
            try:
                self._update_res = updates.check()
            except Exception:
                self._update_res = None
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"applyUpdate", None, False)

        threading.Thread(target=work, daemon=True).start()

    def applyUpdate(self):
        """Reflect the check result: if an update exists, turn the button into a
        one-click 'Download <ver>' (no auto-installer on macOS — the .dmg can't
        self-replace a running app; we fetch it and open it for the user)."""
        res = self._update_res
        if res is None:
            self.update_status.setStringValue_("Couldn't check (offline?)")
            return
        if res.update_available:
            self.update_status.setStringValue_(f"Update available: {res.latest}")
            self.update_btn.setTitle_(f"Download {res.latest}")
            self.update_btn.setAction_(b"installUpdate:")
        else:
            self.update_status.setStringValue_(f"Up to date ({updates.current_version()})")
            self.update_btn.setTitle_("Check for updates")
            self.update_btn.setAction_(b"checkUpdates:")

    def installUpdate_(self, sender):
        res = self._update_res
        if res is None:
            self.checkUpdates_(sender)
            return
        if not getattr(res, "dmg_url", None):
            # The release is published but its .dmg asset isn't up yet — the
            # build workflow may still be running. Re-query GitHub on every
            # click instead of bouncing the user to a browser (which used to
            # stick: once we'd opened the page, the cached result kept opening
            # it on every subsequent click until relaunch). The .dmg usually
            # appears a minute or two after the release is tagged.
            self.update_status.setStringValue_("Installer not ready yet — checking again…")
            self.update_btn.setEnabled_(False)

            def recheck():
                try:
                    self._update_res = updates.check()
                except Exception:
                    self._update_res = None
                self.performSelectorOnMainThread_withObject_waitUntilDone_(
                    b"dmgRecheck", None, False)

            threading.Thread(target=recheck, daemon=True).start()
            return
        self._begin_dmg_download(res)

    def dmgRecheck(self):
        """Result of the retry triggered when the .dmg wasn't published yet."""
        self.update_btn.setEnabled_(True)
        res = self._update_res
        if res is not None and res.update_available and getattr(res, "dmg_url", None):
            self._begin_dmg_download(res)          # asset landed — proceed
        elif res is not None and res.update_available:
            self.update_status.setStringValue_(
                "Installer isn't published yet — click Download to retry")
        else:
            self.applyUpdate()                     # offline / no longer applicable

    def _begin_dmg_download(self, res):
        # snake_case on purpose: PyObjC turns a camelCase name behind a single
        # leading underscore into a no-argument selector, which would make this
        # whole module fail to import (see scripts/mac_selector_test.py).
        self.update_status.setStringValue_("Downloading update…")
        self.update_btn.setEnabled_(False)

        def work():
            try:
                self._dmg_path = updates.download_dmg(res.dmg_url)
            except Exception:
                self._dmg_path = None
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"dmgReady", None, False)

        threading.Thread(target=work, daemon=True).start()

    def dmgReady(self):
        path = getattr(self, "_dmg_path", None)
        if not path:
            # A genuine download failure (network/disk). Don't bounce to a
            # browser — leave the button as a retry so a second click tries
            # the download again.
            self.update_btn.setEnabled_(True)
            self.update_status.setStringValue_("Download failed — click Download to retry")
            return
        # Stage + spawn the swap/relaunch helper on a thread (hdiutil/ditto are
        # slow); then quit so the helper can replace the running bundle.
        self.update_status.setStringValue_("Installing update…")

        def work():
            try:
                from . import mac_update
                self._install_ok, _ = mac_update.install(path)
            except Exception:
                self._install_ok = False
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"installFinished", None, False)

        threading.Thread(target=work, daemon=True).start()

    def installFinished(self):
        if getattr(self, "_install_ok", False):
            self.update_status.setStringValue_("Updating — Clippy will relaunch…")
            from AppKit import NSApp
            NSApp().performSelector_withObject_afterDelay_(b"terminate:", None, 1.2)
            return
        # Couldn't self-update (e.g. running from source) — open the .dmg so the
        # user can install it manually.
        self.update_btn.setEnabled_(True)
        self.update_status.setStringValue_("Opening installer — drag Clippy to Applications.")
        import subprocess
        try:
            subprocess.Popen(["/usr/bin/open", self._dmg_path])
        except Exception:
            self._open_url(self._update_res.url)

    def _open_url(self, url):
        try:
            from AppKit import NSWorkspace
            from Foundation import NSURL
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))
        except Exception:
            pass

    def toggleAuto_(self, sender):
        settings.set_value("auto_check_updates", bool(self.auto_cb.state()))

    def toggleStats_(self, sender):
        from AppKit import NSAlert
        from . import telemetry
        if self.stats_cb.state():
            telemetry.set_enabled(True)
            return
        alert = NSAlert.alloc().init()
        alert.setMessageText_(telemetry.OFF_TITLE)
        alert.setInformativeText_(telemetry.OFF_MESSAGE)
        ic = _alert_icon("chart.bar.xaxis", NSColor.systemBlueColor())
        if ic is not None:
            alert.setIcon_(ic)
        alert.addButtonWithTitle_(telemetry.OFF_KEEP)       # 1000, Return
        alert.addButtonWithTitle_(telemetry.OFF_TURN_OFF)   # 1001
        alert.addButtonWithTitle_(telemetry.OFF_FEEDBACK)   # 1002
        resp = alert.runModal()
        if resp not in (1001, 1002):
            self.stats_cb.setState_(1)     # kept: tick the box again
            return
        telemetry.set_enabled(False)
        if resp == 1002:
            self._open_url(telemetry.FEEDBACK_URL)

    def showCode_(self, sender):
        if not self.engine:
            return
        code = self.engine.enter_pairing()
        self.pair_status.setStringValue_(
            f"Pairing code: {code} — enter it on the other device (2 min).")

    def pairNow_(self, sender):
        if not self.engine:
            return
        code = str(self.code_field.stringValue()).strip()
        if not code:
            return
        self.pair_status.setStringValue_("Pairing…")

        def work():
            res = self.engine.join_pairing(code)
            msg = (f"Paired with {res.get('name', 'device')}." if res.get("ok")
                   else f"Pairing failed: {res.get('error', 'unknown')}")
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"setPairStatus:", msg, False)
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                b"refreshPeers", None, False)

        threading.Thread(target=work, daemon=True).start()

    def toggleLogin_(self, sender):
        from .mac_app import set_login_item
        on = bool(self.login_cb.state())
        settings.set_value("start_at_login", on)
        set_login_item(on)

    def themeChanged_(self, sender):
        settings.set_value("theme_mode", _THEMES[int(sender.indexOfSelectedItem())][0])
        ui.apply_theme()

    def toggleSound_(self, sender):
        settings.set_value("sound_on_copy", bool(self.sound_cb.state()))

    def _selected_sound(self):
        i = self.sound_choice.indexOfSelectedItem()
        return self._sound_ids[i] if 0 <= i < len(self._sound_ids) else None

    def soundChoiceChanged_(self, sender):
        sid = self._selected_sound()
        if sid:
            settings.set_value("sound_choice", sid)

    def previewSound_(self, sender):
        sound.play(self._selected_sound())

    def retentionChanged_(self, sender):
        i = self.ret_choice.indexOfSelectedItem()
        if 0 <= i < len(self._ret_keys):
            settings.set_value("retention", self._ret_keys[i])
            try:
                from . import storage
                storage.apply_retention()
            except Exception:
                pass

    def clearHistory_(self, sender):
        from AppKit import NSAlert, NSImage, NSMakeSize
        from . import storage
        n = 0
        try:
            n = storage.count(pinned=False)
        except Exception:
            pass
        alert = NSAlert.alloc().init()
        alert.setMessageText_("Clear clipboard history?")
        alert.setInformativeText_(
            (f"This removes {n} unpinned clip{'s' if n != 1 else ''}. "
             if n else "")
            + "Pinned clips and clips in tabs are kept. This can’t be undone.")
        ic = _alert_icon("trash", NSColor.systemRedColor())   # not the Python icon
        if ic is not None:
            alert.setIcon_(ic)
        clear_btn = alert.addButtonWithTitle_("Clear")
        cancel_btn = alert.addButtonWithTitle_("Cancel")
        # Make Cancel the safe default (Return), and style Clear as destructive
        # so the data-wiping action isn't the highlighted blue button.
        try:
            clear_btn.setKeyEquivalent_("")
            clear_btn.setHasDestructiveAction_(True)
            cancel_btn.setKeyEquivalent_("\r")
        except Exception:
            pass
        if alert.runModal() == 1000:          # 1000 == first button (Clear)
            storage.clear(include_pinned=False)
            self.clear_status.setStringValue_("History cleared.")
