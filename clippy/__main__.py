# Name the program before GTK starts: on Wayland the window's app id comes
# from it, and the desktop finds the icon through clippy.desktop. Without
# this the app id is "python3" and the title bar shows Python's icon.
try:
    from gi.repository import GLib as _GLib
    _GLib.set_prgname("clippy")
    _GLib.set_application_name("Clippy")
except Exception:
    pass

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
