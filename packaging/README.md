# Packaging Clippy

Clippy is a Python 3 + GTK 3 app that links (via GObject-introspection) to
system libraries: PyGObject, GTK 3, `gtk-layer-shell`, Ayatana AppIndicator,
and the `wl-clipboard` CLI. That shapes how each format works.

| Format | Fit | Build | Notes |
|--------|-----|-------|-------|
| **.deb** | ✅ best on Ubuntu/Pop!_OS/Debian | `make deb` | Built & verified. Deps resolved by apt. |
| **Arch** | ✅ best on Arch/Omarchy/Manjaro | `make arch` | `PKGBUILD` builds from the local tree. Built & verified on Omarchy 4. |
| **Flatpak** | ❌ broken on COSMIC | `make flatpak` | The sandbox's Wayland security-context makes COSMIC withhold layer-shell + data-control, so the panel and clipboard watching don't work. See [`FLATHUB.md`](../FLATHUB.md). |
| **AppImage** | ⚠️ experimental | `make appimage` | GI/GTK bundling is fragile; prefer .deb. |
| **source** | ✅ any wlroots/COSMIC distro | `./scripts/install.sh` | Installs deps + a `~/.local/bin` launcher. |

All build outputs land in `dist/`.

## .deb  (recommended for your system)

```bash
make deb            # -> dist/clippy_<version>_all.deb
sudo apt install ./dist/clippy_<version>_all.deb
```

- Architecture `all` (pure Python; the GI/GTK deps come from apt).
- Installs the package to `/usr/lib/python3/dist-packages/clippy`, a launcher at
  `/usr/bin/clippy`, the hicolor icons, and `clippy.desktop`.
- `Depends:` python3, python3-gi, gir1.2-gtk-3.0, gir1.2-gtklayershell-0.1,
  libgtk-layer-shell0, gir1.2-ayatanaappindicator3-0.1,
  libayatana-appindicator3-1, wl-clipboard, qrencode (QR code for linking an iPhone), libheif-examples (iPhone HEIC screenshots → PNG). `Recommends:` pipewire-bin |
  pulseaudio-utils (copy sound).
- No network or sudo needed to *build* it.

After install: launch **Clippy** from the app list, then open Settings to bind a
shortcut. The daemon autostarts after first launch (toggle in Settings).

## Flatpak

```bash
make flatpak        # builds & installs to the user scope
flatpak run io.github.davidboulay.Clippy daemon &
flatpak run io.github.davidboulay.Clippy settings
```

Requires `flatpak` + Flathub access (the script installs `org.flatpak.Builder`
if `flatpak-builder` is missing, and pulls `org.gnome.Platform//47`).

Caveats specific to a sandboxed clipboard manager:
- **Tray icon** is disabled unless you uncomment the Ayatana AppIndicator module
  in `io.github.davidboulay.Clippy.yaml` (panel + shortcut still work without it).
- **COSMIC shortcut / autostart**: the manifest grants
  `--filesystem=xdg-config/cosmic` and `xdg-config/autostart` so Clippy can
  register them; remove those finish-args for a tighter sandbox and set the key
  manually (command: `flatpak run io.github.davidboulay.Clippy toggle`).
- **Sound** may be unavailable (no `pw-play`/`paplay` in the GNOME runtime).

## AppImage (experimental)

```bash
make appimage       # -> dist/Clippy-<version>-<arch>.AppImage
```

Run it on a host that already has Clippy's runtime deps installed; the script
bundles Python, the gi bindings, the GTK3/layer-shell/AppIndicator typelibs and
wl-clipboard into an AppDir and runs `linuxdeploy` + the GTK plugin. Bundling
GObject-introspection apps is finicky — if it misbehaves, use the .deb or
Flatpak. Downloads `linuxdeploy`/`appimagetool` from GitHub.

## Arch (PKGBUILD)

```bash
make arch           # or: cd packaging/arch && makepkg -f
sudo pacman -U packaging/arch/clippy-*.pkg.tar.zst
```

- `arch=('any')` (pure Python; the GI/GTK deps come from pacman).
- `Depends:` python, python-gobject, gtk3, gtk-layer-shell,
  libayatana-appindicator, wl-clipboard, qrencode, libheif. Everything else — LAN sync
  (`python-pynacl`, `python-zeroconf`, `python-spake2`), sounds, thumbnails,
  the XWayland fallback — is an `optdepend`, so a minimal install stays minimal.
- **The package tree goes to `/usr/lib/clippy`, not site-packages**, and
  `/usr/bin/clippy` puts it on `PYTHONPATH`. Installing into
  `/usr/lib/python3.X/site-packages` would bake the current Python minor version
  into the package, and Arch's next Python bump would break the app until a
  rebuild — `arch=('any')` promises that won't happen.
- **The icon is installed as SVG + the 512px master, never rasterised at build
  time.** gdk-pixbuf's loaders run inside a `bwrap` sandbox on current Arch,
  which cannot start under `fakeroot`; scaling in `package()` fails with
  `Loader process exited early`.
- `clippy.install` prints the post-install steps and, on upgrade, reminds you to
  restart the daemon (it deliberately does *not* kill it — that would stop
  clipboard capture mid-session).

## Bumping the version

Edit `__version__` in `clippy/__init__.py`; the deb/appimage scripts read it,
and update `pkgver` in `packaging/arch/PKGBUILD` and the `<release>` in
`packaging/flatpak/io.github.davidboulay.Clippy.metainfo.xml`.

## Adding a subpackage under `clippy/`

Three places enumerate them and all three must be updated together, or the new
modules are simply missing at runtime on that format:

- `pyproject.toml` → `[tool.setuptools] packages`
- `packaging/deb/build-deb.sh` → the `for sub in …` copy loop
- nothing for arch/appimage/flatpak — those copy `clippy/` wholesale.
