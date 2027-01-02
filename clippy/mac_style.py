"""Clippy's look on the Mac: brand colors and a few small AppKit views.

The colors come from ``brand.py``, which the Linux app uses too. The accent is
the one picked in System Settings, as Linux follows the desktop's accent.
macOS only (PyObjC/AppKit).
"""
from __future__ import annotations

import re

import objc
import Quartz  # noqa: F401 — tells PyObjC what a CGColor is
from AppKit import (
    NSButton,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSFontWeightMedium,
    NSFontWeightRegular,
    NSFontWeightSemibold,
    NSForegroundColorAttributeName,
    NSImage,
    NSImageScaleProportionallyUpOrDown,
    NSImageView,
    NSTextField,
    NSView,
)
from Foundation import NSAttributedString, NSMakeRect

from . import brand

REGULAR, MEDIUM, SEMIBOLD = (NSFontWeightRegular, NSFontWeightMedium,
                             NSFontWeightSemibold)


def is_dark() -> bool:
    try:
        from AppKit import NSApp
        best = NSApp.effectiveAppearance().bestMatchFromAppearancesWithNames_(
            ["NSAppearanceNameAqua", "NSAppearanceNameDarkAqua"])
        return str(best) == "NSAppearanceNameDarkAqua"
    except Exception:
        return False


def apply_theme() -> None:
    """Put the theme setting into effect for every window: follow macOS, or
    always dark or light."""
    from AppKit import NSAppearance, NSApplication
    from . import settings
    name = {"dark": "NSAppearanceNameDarkAqua",
            "light": "NSAppearanceNameAqua"}.get(settings.get("theme_mode"))
    NSApplication.sharedApplication().setAppearance_(
        NSAppearance.appearanceNamed_(name) if name else None)


def parse(css: str):
    """'#rrggbb' or 'rgba(r, g, b, a)' -> NSColor."""
    if css.startswith("#"):
        r, g, b = (int(css[i:i + 2], 16) for i in (1, 3, 5))
        a = 1.0
    else:
        r, g, b, a = (float(n) for n in re.findall(r"[\d.]+", css))
    return NSColor.colorWithSRGBRed_green_blue_alpha_(
        r / 255.0, g / 255.0, b / 255.0, a)


def color(name: str, alpha=None):
    """A brand color for the appearance in use now. Views that outlive a
    dark/light switch pass a function instead of the result (see Box)."""
    if name == "accent":
        c = NSColor.controlAccentColor()
    elif name == "accent_soft":
        c = NSColor.controlAccentColor().colorWithAlphaComponent_(
            0.20 if is_dark() else 0.14)
    else:
        c = parse((brand.DARK if is_dark() else brand.LIGHT)[name])
    return c if alpha is None else c.colorWithAlphaComponent_(alpha)


def badge_colors(key: str):
    fg, (r, g, b, a) = brand.BADGES.get(key, brand.BADGES["file"])
    fg = parse(fg)
    if is_dark():       # the same hue, lifted so small text reads on a dark card
        fg = fg.blendedColorWithFraction_ofColor_(0.28, NSColor.whiteColor()) or fg
    return fg, parse(f"rgba({r}, {g}, {b}, {a})")


def font(size, weight=REGULAR):
    return NSFont.systemFontOfSize_weight_(size, weight)


class Flipped(NSView):
    """A view laid out from the top down."""

    def isFlipped(self):                 # noqa: N802
        return True


class Box(NSView):
    """A rounded, filled and outlined rectangle. ``fill`` and ``edge`` are
    functions returning an NSColor; AppKit calls updateLayer again when the
    appearance changes, so they pick the right palette by themselves."""

    def initWithFrame_(self, frame):
        self = objc.super(Box, self).initWithFrame_(frame)
        if self is not None:
            self._fill = self._edge = None
            self._radius = 0.0
            self._corners = None
            self.setWantsLayer_(True)
        return self

    def isFlipped(self):                 # noqa: N802
        return True

    def wantsUpdateLayer(self):          # noqa: N802
        return True

    def updateLayer(self):               # noqa: N802
        lay = self.layer()
        lay.setCornerRadius_(self._radius)
        lay.setCornerCurve_("continuous")
        if self._corners is not None:
            lay.setMaskedCorners_(self._corners)
        lay.setBackgroundColor_(self._fill().CGColor() if self._fill else None)
        lay.setBorderWidth_(1.0 if self._edge else 0.0)
        if self._edge:
            lay.setBorderColor_(self._edge().CGColor())


class Wash(NSView):
    """The brand tint behind a window's content."""

    def initWithFrame_(self, frame):
        self = objc.super(Wash, self).initWithFrame_(frame)
        if self is not None:
            self._alpha = 1.0
            self.setAutoresizingMask_(2 | 16)      # width and height
        return self

    def drawRect_(self, _rect):
        from AppKit import NSGradient
        a, b = (parse(c).colorWithAlphaComponent_(self._alpha)
                for c in (brand.WASH_DARK if is_dark() else brand.WASH_LIGHT))
        NSGradient.alloc().initWithStartingColor_endingColor_(a, b).drawInRect_angle_(
            self.bounds(), 20.0)


def box(rect, fill=None, edge=None, radius=0.0, corners=None):
    b = Box.alloc().initWithFrame_(rect)
    b._fill, b._edge, b._radius, b._corners = fill, edge, radius, corners
    b.setNeedsDisplay_(True)
    return b


def text(string, size, col, weight=REGULAR):
    """A one-line label, sized to its text."""
    lbl = NSTextField.labelWithString_(string or "")
    lbl.setFont_(font(size, weight))
    lbl.setTextColor_(col)
    lbl.setLineBreakMode_(4)             # truncate the tail
    lbl.sizeToFit()
    return lbl


def symbol(name, px, col, weight=MEDIUM):
    """An SF Symbol in a px by px view."""
    iv = NSImageView.alloc().initWithFrame_(NSMakeRect(0, 0, px, px))
    img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
    if img is not None:
        try:
            from AppKit import NSImageSymbolConfiguration
            img = img.imageWithSymbolConfiguration_(
                NSImageSymbolConfiguration.configurationWithPointSize_weight_(
                    px, weight)) or img
        except Exception:
            pass
        img.setTemplate_(True)
        iv.setImage_(img)
        iv.setImageScaling_(NSImageScaleProportionallyUpOrDown)
        iv.setContentTintColor_(col)
    return iv


def flat_button(title, size, col, weight=REGULAR, target=None, action=None):
    """A borderless text button, sized to its title."""
    b = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 20, 20))
    b.setBordered_(False)
    b.setAttributedTitle_(NSAttributedString.alloc().initWithString_attributes_(
        title, {NSForegroundColorAttributeName: col,
                NSFontAttributeName: font(size, weight)}))
    b.setTarget_(target)
    b.setAction_(action)
    b.sizeToFit()
    return b


def paint(view, fill=None, edge=None, radius=8.0):
    """Fill and outline a button's own layer (colors fixed until rebuilt)."""
    view.setWantsLayer_(True)
    lay = view.layer()
    lay.setCornerRadius_(radius)
    lay.setCornerCurve_("continuous")
    lay.setBackgroundColor_(fill.CGColor() if fill is not None else None)
    lay.setBorderWidth_(1.0 if edge is not None else 0.0)
    if edge is not None:
        lay.setBorderColor_(edge.CGColor())
