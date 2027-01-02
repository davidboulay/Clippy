"""Filesystem paths and tunable constants.

Persistent state lives under the XDG data dir; the IPC socket under the
runtime dir (cleaned up on logout). User-adjustable preferences live in
``settings.py``; this module holds only fixed paths and limits.
"""
from __future__ import annotations

import os
from pathlib import Path


def _xdg(env: str, default: Path) -> Path:
    val = os.environ.get(env)
    return Path(val) if val else default


HOME = Path.home()
DATA_DIR = _xdg("XDG_DATA_HOME", HOME / ".local" / "share") / "clippy"
CONFIG_DIR = _xdg("XDG_CONFIG_HOME", HOME / ".config") / "clippy"
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))

DB_PATH = DATA_DIR / "history.db"
IMAGE_DIR = DATA_DIR / "images"
FILE_DIR = DATA_DIR / "files"           # stored non-image file payloads
RECV_DIR = DATA_DIR / "received"        # files received from peers (clipboard refs them)
THUMB_DIR = DATA_DIR / "thumbs"         # cached preview thumbnails (e.g. video frames)
# Two kinds of staging, kept apart on purpose. PASTE_DIR holds a recovered file
# under its *original* name so a file-drop paste isn't named after its content
# hash; that copy is a genuine user clip and capture must see it. FLAVOR_DIR
# holds the throwaway image written when a clip is also offered as a file, whose
# uri-list bounces straight back through wl-paste --watch; capture must ignore
# only that. Sharing one directory made the ignore rule swallow both.
PASTE_DIR = DATA_DIR / "paste"
FLAVOR_DIR = PASTE_DIR / ".image-flavor"
SOCKET_PATH = RUNTIME_DIR / "clippy.sock"
LOCK_PATH = RUNTIME_DIR / "clippy.lock"   # daemon single-instance lock
SETTINGS_PATH = CONFIG_DIR / "settings.json"

# --- LAN clipboard sync (see clippy/sync.py) ---
SYNC_PORT = 47823                       # TCP port peers connect to
SYNC_SERVICE = "_clippy._tcp.local."    # mDNS service type
KEY_PATH = DATA_DIR / "identity.key"    # long-term X25519 private key (0600)
PEERS_PATH = DATA_DIR / "peers.json"    # trusted paired peers (0600)
PEER_NAMES_PATH = DATA_DIR / "peer-names.json"  # local nicknames for peers (never sent)
DEVICE_ID_PATH = DATA_DIR / "device-id" # stable per-device UUID
SYNC_CHUNK = 1024 * 1024                # streamed media chunk size (1 MiB)
SYNC_MAX_DEFAULT = 512 * 1024 * 1024    # default media size cap (512 MiB)
SYNC_MAX_CEILING = 2 * 1024 * 1024 * 1024  # hard ceiling the user can raise to (2 GiB)
PROGRESS_MIN_DEFAULT = 5 * 1024 * 1024  # show a transfer progress bar above this

# --- iPhone bridge (see clippy/iphone.py) ---
IPHONE_PORT = 47824                     # plain-HTTP endpoint an iOS Shortcut calls
IPHONE_SERVICE = "_clippy-iphone._tcp.local."
IPHONES_PATH = DATA_DIR / "iphones.json"   # linked iPhones and their keys (0600)
SOUND_PATH = DATA_DIR / "copy.wav"
# Icon copied into a private theme dir so the tray can reference it by name.
ICON_THEME_DIR = DATA_DIR / "icons"
ICON_PATH = ICON_THEME_DIR / "clippy.png"

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
# Icon ships inside the package so it resolves under any install layout
# (source tree, .deb, Flatpak, AppImage).
BUNDLED_ICON = PACKAGE_ROOT / "icons" / "clippy.png"
if not BUNDLED_ICON.exists() and os.environ.get("RESOURCEPATH"):
    # The packaged Mac app runs this module from a zip, which has no icon files;
    # py2app puts a copy in the app's Resources folder (setup_py2app.py).
    BUNDLED_ICON = Path(os.environ["RESOURCEPATH"]) / "clippy.png"
# macOS menubar template icon (black + alpha; macOS tints it for light/dark).
MAC_MENUBAR_ICON = PACKAGE_ROOT / "icons" / "clippy-menubar.png"

# Hard safety cap regardless of the time-based retention setting.
MAX_HISTORY = 1000

# How many tiles to build into the panel at once. The strip is a horizontal
# row nobody scrolls hundreds of items through, and each tile (especially an
# image one) costs real time to construct, so we cap the rendered set to keep
# opening instant as history grows. Search still queries the whole history.
DISPLAY_LIMIT = 60

# Largest image (bytes) we will store. Bigger payloads are skipped.
# An image clip is read into memory whole (there's no streaming read for
# clipboard bytes), so this is really a memory guard rather than a policy: set
# high enough that real copies — multi-megapixel screenshots, layered exports —
# still land in history, low enough that a runaway offer can't exhaust RAM.
MAX_IMAGE_BYTES = 256 * 1024 * 1024  # 256 MiB

# Panel geometry (logical pixels).
PANEL_HEIGHT = 320
TILE_WIDTH = 230
TILE_HEIGHT = 250
# Fixed height of a tile's content area (text/image). Content beyond this is
# clipped so every tile is exactly the same height.
TILE_CONTENT_HEIGHT = TILE_HEIGHT - 78  # ~172px

# Preferred clipboard MIME types, in priority order. PNG leads because it is
# lossless and universally understood by paste targets; the rest are listed so a
# source that offers only one of them is matched exactly (an unlisted image/*
# type still captures via the wildcard fallback in the backend's picker).
IMAGE_TYPES = ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif",
               "image/bmp", "image/tiff", "image/avif", "image/heif")
TEXT_TYPES = (
    "text/plain;charset=utf-8",
    "text/plain",
    "UTF8_STRING",
    "STRING",
)
HTML_TYPES = ("text/html", "text/html;charset=utf-8")

# History retention options: key -> (label, seconds or None for forever).
RETENTION_OPTIONS = [
    ("1d", "1 day", 86_400),
    ("1w", "1 week", 604_800),
    ("1m", "1 month", 2_592_000),
    ("1y", "1 year", 31_536_000),
    ("forever", "Forever", None),
]


def retention_seconds(key: str):
    for k, _label, secs in RETENTION_OPTIONS:
        if k == key:
            return secs
    return None


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    FILE_DIR.mkdir(parents=True, exist_ok=True)
    RECV_DIR.mkdir(parents=True, exist_ok=True)
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    ICON_THEME_DIR.mkdir(parents=True, exist_ok=True)
