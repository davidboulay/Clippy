"""Check GitHub Releases for a newer Clippy version.

GTK-free: uses only the stdlib (urllib) so it can run on a background thread or
be imported anywhere. Network failures are reported, never raised.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import List, Optional, Tuple

from . import APP_NAME, __version__, config

REPO = "davidboulay/clippy"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"

_NOTIFY_ACTIONS = None   # cache: does the local notify-send support -A/--action?


@dataclass
class UpdateResult:
    latest: Optional[str]          # e.g. "0.2.4" (no leading 'v'); None on error
    url: str                       # release page to open
    update_available: bool
    error: Optional[str] = None    # human-readable reason the check failed
    deb_url: Optional[str] = None  # direct .deb download, if the release has one
    dmg_url: Optional[str] = None  # direct .dmg download (macOS), if present
    pkg_url: Optional[str] = None  # direct Arch package (.pkg.tar.zst), if present


def _parse(version: str) -> Tuple[int, ...]:
    """Lenient numeric version tuple: 'v0.2.10-rc' -> (0, 2, 10)."""
    out = []
    for part in version.strip().lstrip("vV").split("."):
        digits = ""
        for ch in part:
            if ch.isdigit():
                digits += ch
            else:
                break
        out.append(int(digits) if digits else 0)
    return tuple(out) or (0,)


def current_version() -> str:
    return __version__


def check(timeout: float = 8.0) -> UpdateResult:
    """Query GitHub for the latest release and compare to the running version."""
    req = urllib.request.Request(
        LATEST_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Clippy/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        return UpdateResult(None, RELEASES_PAGE, False, error=f"GitHub returned {exc.code}")
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return UpdateResult(None, RELEASES_PAGE, False, error="No network connection")
    except (ValueError, json.JSONDecodeError):
        return UpdateResult(None, RELEASES_PAGE, False, error="Unexpected response")

    tag = (data.get("tag_name") or "").strip()
    if not tag:
        return UpdateResult(None, RELEASES_PAGE, False, error="No releases found")
    latest = tag.lstrip("vV")
    url = data.get("html_url") or RELEASES_PAGE
    available = _parse(latest) > _parse(__version__)
    assets = data.get("assets") or []
    deb_url = next(
        (a.get("browser_download_url") for a in assets
         if str(a.get("name", "")).endswith(".deb")),
        None,
    )
    dmg_url = next(
        (a.get("browser_download_url") for a in assets
         if str(a.get("name", "")).endswith(".dmg")),
        None,
    )
    pkg_url = next(
        (a.get("browser_download_url") for a in assets
         if str(a.get("name", "")).endswith(".pkg.tar.zst")),
        None,
    )
    return UpdateResult(latest, url, available, deb_url=deb_url, dmg_url=dmg_url,
                        pkg_url=pkg_url)


def auto_check(min_interval: float = 24 * 3600) -> Optional[UpdateResult]:
    """Gated check for the background auto-updater, shared by Linux and macOS.

    Returns the UpdateResult when a check actually ran (so the caller can look
    at ``update_available``), or None when auto-checking is disabled, not yet
    due, or the network call failed. The timestamp is recorded only on a
    successful check, so a transient failure retries on the next tick instead
    of burning the whole interval. Safe to call on a background thread.
    """
    import time as _time

    from . import settings
    if not settings.get("auto_check_updates"):
        return None
    last = settings.get("last_update_check") or 0
    if _time.time() - last < min_interval:
        return None
    result = check()
    if result.error:
        return None
    settings.set_value("last_update_check", _time.time())
    return result


# ---- how this copy of Clippy was installed ------------------------------
# Only the .deb can be upgraded from inside the app: apt takes a single file
# and resolves the rest. A pacman/AUR install must go through the user's own
# package manager (installing a downloaded .deb over it would corrupt both
# databases), and a Flatpak or source checkout updates by its own route.
_INSTALL_SOURCE = None

# Shown when Clippy can't install the update itself. pacman's is in
# manual_update_hint: no repository carries Clippy, so `pacman -Syu` can't
# find it, and the hint points at the release's Arch package instead.
_UPDATE_HINTS = {
    "flatpak": "Update with:  flatpak update io.github.davidboulay.Clippy",
    "source": "Update with:  git pull && ./scripts/install.sh",
}


def install_source() -> str:
    """How this copy was installed: 'deb', 'pacman', 'flatpak' or 'source'.

    Cached — it cannot change while the process runs. Never raises.
    """
    global _INSTALL_SOURCE
    if _INSTALL_SOURCE is not None:
        return _INSTALL_SOURCE
    _INSTALL_SOURCE = _detect_install_source()
    return _INSTALL_SOURCE


def _owned_by(tool: List[str]) -> bool:
    try:
        proc = subprocess.run(tool, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _detect_install_source() -> str:
    if os.environ.get("FLATPAK_ID"):
        return "flatpak"
    module = str(config.PACKAGE_ROOT / "__init__.py")
    if shutil.which("pacman") and _owned_by(["pacman", "-Qo", module]):
        return "pacman"
    if shutil.which("dpkg") and _owned_by(["dpkg", "-S", module]):
        return "deb"
    return "source"


def self_install_supported() -> bool:
    """Whether 'Update now' can install the new version itself: a .deb through
    apt, or an Arch package through pacman, both behind a PolicyKit dialog."""
    return install_source() in ("deb", "pacman") and shutil.which("pkexec") is not None


def install_url(result) -> Optional[str]:
    """The release file 'Update now' installs on this machine, or None when
    there is nothing it can install (a source checkout, a Flatpak, a release
    without the matching file, or no pkexec)."""
    if not self_install_supported():
        return None
    if install_source() == "deb":
        return getattr(result, "deb_url", None)
    return getattr(result, "pkg_url", None)


def manual_update_hint() -> str:
    """What to tell the user to run, when we can't do it for them."""
    if install_source() == "pacman":
        return ("Download the Arch package (.pkg.tar.zst) from the release page, "
                "then:  sudo pacman -U <file>")
    return _UPDATE_HINTS.get(install_source(), "")


def download_update(url: str, timeout: float = 300.0) -> str:
    """Download the file install_url() chose to a temp file; return its path."""
    for suffix in (".pkg.tar.zst", ".deb", ".dmg"):
        if url.endswith(suffix):
            return _download(url, suffix, timeout)
    raise ValueError("not an update file Clippy can install")


def install_update(path: str, timeout: float = 300.0) -> Tuple[bool, str]:
    """Install a downloaded update with the system's package manager, behind a
    PolicyKit password dialog. Returns (success, message). Never raises."""
    if path.endswith(".deb"):
        return install_deb(path, timeout)
    if path.endswith(".pkg.tar.zst"):
        return install_pkg(path, timeout)
    return False, "not an update file Clippy can install"


def download_deb(deb_url: str, timeout: float = 180.0) -> str:
    """Download a release .deb to a temp file and return its path."""
    return _download(deb_url, ".deb", timeout)


def download_dmg(dmg_url: str, timeout: float = 300.0) -> str:
    """Download a release .dmg (macOS) to a temp file and return its path."""
    return _download(dmg_url, ".dmg", timeout)


def _download(url: str, suffix: str, timeout: float) -> str:
    fd, path = tempfile.mkstemp(prefix="clippy-update-", suffix=suffix)
    os.close(fd)
    req = urllib.request.Request(url, headers={"User-Agent": f"Clippy/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(path, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    return path


def install_deb(path: str, timeout: float = 300.0) -> Tuple[bool, str]:
    """Install a .deb as root via PolicyKit (pkexec shows a password dialog).

    Returns (success, message). Never raises.
    """
    if shutil.which("pkexec") is None:
        return False, "pkexec (PolicyKit) is not available"
    if not os.path.isfile(path):
        return False, "downloaded file is missing"
    try:
        proc = subprocess.run(
            ["pkexec", "apt-get", "install", "-y", "--allow-downgrades", path],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if proc.returncode == 0:
        return True, "installed"
    if proc.returncode in (126, 127):
        return False, "Authentication cancelled"
    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
    return False, (detail[-1] if detail else f"apt-get exited {proc.returncode}")


def install_pkg(path: str, timeout: float = 300.0) -> Tuple[bool, str]:
    """Install an Arch package as root via PolicyKit (pkexec shows a password
    dialog). It has the same name as the AUR package, so pacman upgrades the
    AUR install in place. Returns (success, message). Never raises."""
    if shutil.which("pkexec") is None:
        return False, "pkexec (PolicyKit) is not available"
    if not os.path.isfile(path):
        return False, "downloaded file is missing"
    try:
        proc = subprocess.run(
            ["pkexec", "pacman", "-U", "--noconfirm", path],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if proc.returncode == 0:
        return True, "installed"
    if proc.returncode in (126, 127):
        return False, "Authentication cancelled"
    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
    return False, (detail[-1] if detail else f"pacman exited {proc.returncode}")


def _notify_has_actions() -> bool:
    """Whether the local notify-send supports action buttons (-A/--action).
    Cached — the answer doesn't change while the daemon runs."""
    global _NOTIFY_ACTIONS
    if _NOTIFY_ACTIONS is None:
        _NOTIFY_ACTIONS = False
        try:
            help_txt = subprocess.run(
                ["notify-send", "--help"], capture_output=True, text=True, timeout=5,
            ).stdout or ""
            _NOTIFY_ACTIONS = "--action" in help_txt
        except (OSError, subprocess.SubprocessError):
            pass
    return _NOTIFY_ACTIONS


def _open_url(url: str) -> None:
    if shutil.which("xdg-open") is None:
        return
    try:
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def _notify_icon() -> str:
    return str(config.ICON_PATH if config.ICON_PATH.exists() else "clippy")


def notify(result, on_update=None) -> None:
    """Best-effort desktop notification that an update is available.

    When notify-send supports action buttons, show 'Update now' (only if the
    release ships a .deb and ``on_update`` is given) and 'Release notes':
    clicking Update now calls ``on_update(result)`` on the calling thread;
    Release notes opens the release page. Otherwise fall back to a plain,
    informational notification pointing at Settings. Runs quietly if
    notify-send is absent. ``result`` is an UpdateResult.
    """
    if shutil.which("notify-send") is None:
        return
    latest, url = result.latest, result.url
    title = f"{APP_NAME} {latest} is available"
    body = f"You have {__version__}."
    can_update = (
        bool(install_url(result))
        and on_update is not None
    )

    if _notify_has_actions():
        cmd = ["notify-send", "--app-name", APP_NAME, "--icon", _notify_icon()]
        if can_update:
            cmd += ["--action", "update=Update now"]
        cmd += ["--action", "open=Release notes", title, body]
        try:
            # -A implies --wait: notify-send blocks until the user clicks an
            # action or the notification is dismissed, then prints its name.
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError):
            return
        key = (proc.stdout or "").strip()
        if key == "update" and can_update:
            try:
                on_update(result)
            except Exception:
                pass
        elif key == "open":
            _open_url(url)
        return

    # No action support: a plain, informational notification.
    try:
        subprocess.Popen(
            ["notify-send", "--app-name", APP_NAME, "--icon", _notify_icon(), title,
              f"{body} {manual_update_hint() or f'Visit {url}'}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass
