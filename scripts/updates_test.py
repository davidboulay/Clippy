#!/usr/bin/env python3
"""Self-test: 'Update now' picks the right release file and installer.

A .deb install updates through apt, an AUR/pacman install through the Arch
package on the release; everything else (source, Flatpak) only gets a hint.
No network, no real installs: urlopen, shutil.which and subprocess.run are
replaced with fakes.
"""
import io
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from clippy import updates  # noqa: E402

failures = 0


def ok(cond, label):
    global failures
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        failures += 1


REL = "https://github.com/davidboulay/clippy/releases/download/v99.0.0/"
RELEASE = {
    "tag_name": "v99.0.0",
    "html_url": "https://github.com/davidboulay/clippy/releases/tag/v99.0.0",
    "assets": [
        {"name": "clippy_99.0.0_all.deb", "browser_download_url": REL + "clippy_99.0.0_all.deb"},
        {"name": "clippy-99.0.0-1-any.pkg.tar.zst",
         "browser_download_url": REL + "clippy-99.0.0-1-any.pkg.tar.zst"},
        {"name": "Clippy-99.0.0.dmg", "browser_download_url": REL + "Clippy-99.0.0.dmg"},
    ],
}


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


updates.urllib.request.urlopen = lambda req, timeout=0: _Resp(json.dumps(RELEASE).encode())
tools = {"pkexec", "pacman", "apt-get", "paru"}
updates.shutil.which = lambda name: f"/usr/bin/{name}" if name in tools else None

print("1. the release lists every file")
r = updates.check()
ok(r.update_available and r.latest == "99.0.0", "newer version found")
ok(r.deb_url.endswith(".deb"), ".deb found")
ok(r.pkg_url.endswith(".pkg.tar.zst"), "Arch package found")
ok(r.dmg_url.endswith(".dmg"), ".dmg found")

print("2. each install gets its own file")
for source, want in (("deb", r.deb_url), ("pacman", r.pkg_url),
                     ("source", None), ("flatpak", None)):
    updates._INSTALL_SOURCE = source
    ok(updates.install_url(r) == want, f"{source}: {want and os.path.basename(want)}")

updates._INSTALL_SOURCE = "pacman"
tools.discard("pkexec")
ok(updates.install_url(r) is None, "no pkexec: no Update now")
tools.add("pkexec")
no_pkg = SimpleNamespace(deb_url=r.deb_url, pkg_url=None)
ok(updates.install_url(no_pkg) is None, "release without an Arch package: no Update now")

print("3. hints when Clippy can't update itself")
hint = updates.manual_update_hint()
ok(".pkg.tar.zst" in hint and "pacman -U" in hint, "pacman: the release's Arch package")
ok("pacman -Syu" not in hint, "never the pacman -Syu that can't find it")
updates._INSTALL_SOURCE = "source"
ok("git pull" in updates.manual_update_hint(), "source checkout: git pull")

print("4. the right installer runs")
calls = []


def fake_run(cmd, **kw):
    calls.append(cmd)
    return SimpleNamespace(returncode=0, stdout="", stderr="")


updates.subprocess.run = fake_run
tmp = os.path.join(os.environ.get("TMPDIR", "/tmp"), "clippy-update-test")
os.makedirs(tmp, exist_ok=True)
pkg = os.path.join(tmp, "x.pkg.tar.zst")
deb = os.path.join(tmp, "x.deb")
for p in (pkg, deb):
    open(p, "wb").close()
ok(updates.install_update(pkg) == (True, "installed"), "Arch package installs")
ok(calls[-1] == ["pkexec", "pacman", "-U", "--noconfirm", pkg], "via pkexec pacman -U")
ok(updates.install_update(deb) == (True, "installed"), ".deb installs")
ok(calls[-1][:3] == ["pkexec", "apt-get", "install"], "via pkexec apt-get")
ok(updates.install_update(os.path.join(tmp, "x.zip"))[0] is False, "anything else is refused")

updates.subprocess.run = lambda cmd, **kw: SimpleNamespace(returncode=126, stdout="", stderr="")
ok(updates.install_pkg(pkg) == (False, "Authentication cancelled"), "cancelled password dialog")
for p in (pkg, deb):
    os.remove(p)
ok(updates.install_pkg(pkg)[1] == "downloaded file is missing", "missing download")

try:
    updates.download_update("https://example.invalid/clippy.zip")
    ok(False, "download refuses other files")
except ValueError:
    ok(True, "download refuses other files")

print("FAILED" if failures else "all passed")
sys.exit(1 if failures else 0)
