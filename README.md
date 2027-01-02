<div align="center">

<img src="docs/clippy.svg" alt="" width="104" height="104">

<h1>Clippy</h1>

**Clipboard history for Linux and macOS** — everything you've copied, one shortcut away,<br>
with end-to-end-encrypted sync between your computers, and sync to your iPhone or iPad.

[![Release](https://img.shields.io/github/v/release/davidboulay/Clippy?style=flat-square&color=E34FE1&labelColor=1c1c1e)](https://github.com/davidboulay/Clippy/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/davidboulay/Clippy/ci.yml?branch=main&style=flat-square&label=tests&labelColor=1c1c1e)](https://github.com/davidboulay/Clippy/actions/workflows/ci.yml)
[![Platforms](https://img.shields.io/badge/Linux%20%C2%B7%20macOS%20%C2%B7%20iOS%20sync-FC6F8C?style=flat-square&labelColor=1c1c1e&label=runs%20on)](#get-clippy)
[![License](https://img.shields.io/github/license/davidboulay/Clippy?style=flat-square&color=6b7280&labelColor=1c1c1e)](LICENSE)

[**Install**](#get-clippy) · [Features](#features) · [Shortcuts](#using-the-panel) · [Device sync](#cross-device-clipboard-sync) · [iOS sync](#ios-sync-iphone-and-ipad) · [Troubleshooting](#when-a-clip-wont-paste) · [Security](SECURITY.md) · [Project page](https://davidboulay.com/apps/clippy/)

</div>

<br>

Press a global shortcut and a strip of tiles slides up from the bottom of the
screen showing everything you've recently copied — text, images, and files.
Click a tile, or press <kbd>Enter</kbd>, to load it back onto the clipboard.

It stays out of your way: a **paperclip in the menubar or system tray**, never in
the dock. And because the same history engine runs on both platforms, an
**end-to-end-encrypted LAN sync** keeps your clipboard with you as you move
between machines — including between Linux and macOS.

**Linux ↔ iPhone and iPad, too.** Copy on the iPhone, paste on your Linux
desktop, and the other way round. No App Store app and no cloud: Apple's own
Shortcuts app talks to Clippy on your local network. Tap the back of the iPhone
to send or get a clip, or let every copy go across by itself. See
[iOS sync](#ios-sync-iphone-and-ipad).

<img src="docs/screenshot-panel.jpg" width="49%" alt="Clippy on KDE Plasma with a warm brown color scheme: the panel along the bottom of the screen, with tabs, a search field, type filters and tiles for text, images and a PDF"> <img src="docs/screenshot-panel-kde-2.jpg" width="49%" alt="The same Clippy panel on KDE Plasma after a change to a dark teal color scheme: the panel now uses the teal colors">

<sub>**Linux, KDE Plasma** — the same panel under two color schemes. Clippy takes its colors from your desktop (KDE Plasma, COSMIC, Hyprland/Omarchy) and changes with it. Tabs, search, type filters, and the keyboard hints along the bottom.</sub>

<img src="docs/overview-linux.jpg" width="49%" alt="Clippy on Linux with example clips: the panel in dark and light, and the settings pages General, Desktop sync, History and About"> <img src="docs/overview-macos.jpg" width="49%" alt="Clippy on macOS with example clips: the panel in dark and light, and the settings pages General, Device sync, History and About">

<sub>**Linux (left) and macOS (right)** — the panel in dark and light, and the settings. Click a picture to see it full size.</sub>

## Features

The same panel and history engine run on both platforms:

- **Bottom panel of tiles** for recent text, images, and files, summoned by a
  global shortcut and dismissed by clicking away or pressing <kbd>Esc</kbd>.
- **Previews** — images show inline; files and documents show a type tile, with
  thumbnails for images, videos, PDFs and docs.
- **Pin** items so they survive pruning and sort first; **search** by typing;
  **keyboard navigation** and quick-select.
- **Tabs** — *Recent*, *★ Pinned*, and your own **colored, named custom tabs**;
  pin a clip and choose which tab it lands in.
- **Type filter** — one click to show only text, images, videos, PDFs or files,
  with per-type colored badges. On macOS, a menu next to the filters also has
  audio, spreadsheets and archives.
- **Plain vs. rich paste** — strip formatting, or keep it when the source had it.
  Right-click a tile to copy as plain text.
- **Keeps the clipboard** (Linux) — closing the app you copied from no longer
  empties the clipboard: Clippy puts the clip back, the way Klipper does on
  Plasma, on any Wayland desktop. Clips a password manager marks as sensitive
  are never put back. Toggle in Settings.
- **Passwords and excluded apps** — copies a password manager marks as secret are
  not kept and not synced. You can also exclude any app: don't save its copies,
  or save them but never sync them (*Settings → History*).
- **History retention** — keep for *1 day / 1 week / 1 month / 1 year / forever*,
  with automatic pruning, plus a manual *Clear history*.
- **Live updates** — an open panel refreshes as new clips arrive, including ones
  pushed from a synced peer.
- **Follows the OS light/dark theme** automatically, or always stays dark or
  light: *Settings → General → Theme*.
- **Encrypted LAN sync** (opt-in) — share the clipboard across paired devices:
  text, images, and **any file**, with previews and a size cap you control.
- **iOS sync** (Linux, opt-in) — send text and images between your iPhone or
  iPad and Clippy with iOS Shortcuts: by Back Tap, or every copy automatically
  in both directions.
- **Settings in one window** — General, History, Desktop sync, iOS sync and
  About pages, with fixes (like a firewall that blocks sync) offered as a button.
  On macOS: General, History, Device sync and About.
- **Local-only storage** — SQLite + files under your data dir; nothing leaves
  your machine unless you pair devices for sync.
- **Diagnosable** — `clippy types` shows what the clipboard is actually offering
  and how Clippy would file it; `CLIPPY_DEBUG=1` traces every capture and
  restore. See [When a clip won't paste](#when-a-clip-wont-paste).

Each platform integrates natively:

- **Linux:** a system-tray paperclip, a full-screen click-away overlay, and a
  shortcut Clippy **binds for you** in your desktop's own config — COSMIC's
  custom shortcuts, Hyprland/Omarchy's `bindings.lua`, or KDE Plasma's global
  shortcuts. It follows that
  desktop's light/dark mode *and* its palette.
- **macOS:** a menubar paperclip, **QuickLook** thumbnails, and the **icon of the
  app each clip came from** on every tile (a Wayland security boundary makes that
  last one macOS-only — see [Limitations](#limitations)). It looks like the Linux
  app, with your Mac's accent color and native controls.

<img src="docs/screenshot-settings.png" width="660" alt="Clippy settings on Linux: a sidebar with General, History, Desktop sync, iOS sync and About, and grouped settings on the right">

<sub>**Settings** on Linux — one window, a page per topic.</sub>

## Get Clippy

### Linux

**Requires Wayland** — specifically a compositor offering `wlr-layer-shell` and
`ext-`/`wlr-data-control`. COSMIC, Hyprland and Sway all qualify; a plain GNOME
Wayland session does not. Developed on **Pop!_OS 24.04 + COSMIC** and
**Omarchy 4 (Arch + Hyprland)**.

Two independent things decide your setup, so they're covered separately below:
**your distro picks the package**, and **your desktop picks the integration** —
where the shortcut is written, which tray hosts the paperclip, which theme
Clippy follows. Arch with COSMIC and Debian with Hyprland are both fine.

#### Install — Debian / Ubuntu / Pop!_OS

**APT repository (recommended)** — add it once, then install and update with
`apt` like any system package:

```bash
curl -fsSL https://davidboulay.github.io/Clippy/clippy.gpg | sudo tee /usr/share/keyrings/clippy.gpg >/dev/null
echo "deb [signed-by=/usr/share/keyrings/clippy.gpg] https://davidboulay.github.io/Clippy ./" | sudo tee /etc/apt/sources.list.d/clippy.list
sudo apt update && sudo apt install clippy
```

New versions then arrive with `sudo apt upgrade`. The repo is GPG-signed and
served over GitHub Pages. Or grab the `.deb` directly from the
**[Releases page](https://github.com/davidboulay/clippy/releases/latest)**:

```bash
gh release download --repo davidboulay/clippy --pattern '*.deb'
sudo apt install ./clippy_*.deb
```

#### Install — Arch / Manjaro

Omarchy, EndeavourOS and the other Arch derivatives are covered here too — they
share `pacman`, and nothing in the package is derivative-specific.

Each [release](https://github.com/davidboulay/Clippy/releases/latest) has a
ready-made Arch package, `clippy-<version>-1-any.pkg.tar.zst`. Download it and
install it with `pacman`, which also installs the dependencies:

```bash
sudo pacman -U clippy-*-any.pkg.tar.zst
```

Or build it from the tree — `makepkg` does the work:

```bash
git clone https://github.com/davidboulay/Clippy.git && cd Clippy
make arch                                    # → packaging/arch/clippy-<ver>-any.pkg.tar.zst
sudo pacman -U packaging/arch/clippy-*.pkg.tar.zst
```

Everything Clippy needs is in the official repos — nothing from the AUR. The
package is `arch=('any')`: it installs to `/usr/lib/clippy` rather than
site-packages, so an Arch Python minor bump can't break it.

Optional features are `optdepends`, left out of a minimal install. For LAN sync:

```bash
sudo pacman -S python-pynacl python-zeroconf python-spake2
```

**Updating:** open **Settings → About → Check now**, then **Update now**. Clippy
downloads the release's Arch package, installs it with `pacman -U` behind the
system password dialog, and restarts. The update notification has the same
**Update now** button.

#### Other distributions

- **From source (any Wayland distro):** `git clone … && cd Clippy && ./scripts/install.sh`
  — detects `pacman`, `apt-get` or `dnf`, installs the dependencies, drops a
  `~/.local/bin/clippy` launcher + icon, enables autostart and starts the daemon.
- **AppImage** (experimental): `make appimage`, then run `dist/Clippy-*.AppImage`.
- **Flatpak / COSMIC Store:** ❌ not viable — COSMIC withholds the privileged
  `layer-shell` and `data-control` Wayland protocols from Flatpak-sandboxed apps,
  which Clippy requires. Details in [`FLATHUB.md`](FLATHUB.md).

#### Dependencies

Your package manager handles these; the list is here for source installs.

| | Arch | Debian / Ubuntu |
|---|---|---|
| **Required** | `python-gobject` `gtk3` `gtk-layer-shell` `libayatana-appindicator` `wl-clipboard` | `python3-gi` `gir1.2-gtk-3.0` `gir1.2-gtklayershell-0.1` `libgtk-layer-shell0` `gir1.2-ayatanaappindicator3-0.1` `libayatana-appindicator3-1` `wl-clipboard` |
| **LAN sync** | `python-pynacl` `python-zeroconf` `python-spake2` | `python3-nacl` `python3-zeroconf` `python3-spake2` |
| **Copy sound** | `pipewire` or `libpulse` | `pipewire-bin` or `pulseaudio-utils` |
| **Notifications** | `libnotify` | `libnotify-bin` |
| **Thumbnails** | `ffmpeg` (video), `poppler` (PDF) | `ffmpeg`, `poppler-utils` |
| **XWayland paste fallback** | `xclip`, `gtk4` | `xclip`, `libgtk-4-1` |

#### Desktop integration — shortcut, tray, theme

This part follows your **desktop**, not your distro. `clippy status` prints the
one it detected.

**Shortcut.** Open the tray icon → **Settings** (or the ⚙ in the panel), click
the shortcut button, and press your combo. Clippy writes the binding into
whichever config your desktop actually reads. The desktop is the one your
session names in `XDG_CURRENT_DESKTOP`; a left-over `~/.config/cosmic` or
`~/.config/hypr` only counts when that is unset:

| Desktop | Where the binding goes |
|---|---|
| **COSMIC** | `~/.config/cosmic/…/Shortcuts/v1/custom`, with a one-time backup of your existing shortcuts |
| **Omarchy** | a marked block in `~/.config/hypr/bindings.lua`, then `hyprctl reload` |
| **Hyprland** (plain) | `~/.config/hypr/clippy.conf`, sourced once from `hyprland.conf`, then `hyprctl reload` |
| **KDE Plasma** | Plasma's own global shortcuts (kglobalaccel, live, no file edits): the launch shortcut of Clippy's app entry, the same one System Settings → Shortcuts shows, so either side can change it |
| anything else | nothing is written — `clippy setup-shortcut` prints what to bind by hand |

To see the steps for your desktop from the terminal: `clippy setup-shortcut`.

> **On Omarchy, pick a free key.** <kbd>Super</kbd>+<kbd>V</kbd> is *Universal
> paste* and <kbd>Super</kbd>+<kbd>Ctrl</kbd>+<kbd>V</kbd> is Omarchy's own
> clipboard manager. <kbd>Super</kbd>+<kbd>Shift</kbd>+<kbd>V</kbd> is free by
> default. Check with `omarchy menu keybindings --print`; Clippy emits an
> `hl.unbind` above its own bind, so it overrides cleanly if you do reuse a key.

**Tray.** The paperclip needs an SNI host on your panel — COSMIC's **Status
Area** applet, or the `omarchy.tray` widget in `~/.config/omarchy/shell.json`
(it ships enabled). Without one the panel's ⚙ still opens Settings and the
shortcut still works.

**Theme.** Clippy follows the desktop's light/dark **and** its palette: COSMIC's
theme files, or the active Omarchy theme's `colors.toml`; anything else falls
back to the XDG portal for light/dark and Clippy's built-in palette. A running
Clippy restyles itself when you switch themes — no restart.

### macOS

A native menubar app; the panel opens on <kbd>⌘</kbd>+<kbd>⇧</kbd>+<kbd>V</kbd>
(no Accessibility permission needed — the hotkey uses Carbon `RegisterEventHotKey`).

Grab `Clippy-<ver>.dmg` from the
**[Releases page](https://github.com/davidboulay/clippy/releases/latest)** and
drag Clippy to *Applications*. Or build it yourself on a Mac:

```bash
git clone https://github.com/davidboulay/clippy.git && cd clippy
./packaging/macos/build-app.sh --dmg      # → dist/Clippy.app and dist/Clippy-<ver>.dmg
```

The build is **ad-hoc signed** (no Apple Developer ID), so the first launch needs
**right-click → Open** once (or `xattr -dr com.apple.quarantine /Applications/Clippy.app`).
See [`packaging/macos/README.md`](packaging/macos/README.md).

<img src="docs/screenshot-macos.jpg" width="100%" alt="A Mac desktop with the Clippy panel open along the bottom and example clips: text, a chart, a photo, a link, a PDF invoice and a video, each with the icon of the app it came from">

<sub>The panel on macOS, with example clips.</sub>

**Updating:** open **Settings → About → Check for updates**. When a newer release exists
the button becomes **Download \<version\>** — clicking it downloads the new
`.dmg`, swaps the app in place, and relaunches automatically (no manual
re-download or drag). A Linux `.deb` or Arch install updates the same way from *Settings → About →
Check now*: **Update now** installs the new package behind the system password
dialog and restarts Clippy. A source checkout shows the command to run instead.

## Using the panel

<img src="docs/screenshot-panel-strip.jpg" width="100%" alt="The Clippy panel with example clips: tabs on the left, the search field, type filters All, Text, Images, Videos, PDFs and Files, a counter reading 1–7 of 20, tiles for text, an image and a PDF, and a slim scrollbar under the tiles">

The counter at the top right shows which tiles are on screen out of the tiles in
the panel ("1–7 of 20"; on macOS, how many clips are shown out of your whole
history), and the filters next to the search field narrow the
panel to text, images, videos, PDFs or other files. Point at a tile to pin it
(☆) or delete it (×). Clippy asks before it deletes a clip: Return deletes,
Esc cancels.

<img src="docs/screenshot-delete.jpg" width="500" alt="A small pop-up above a tile asks Delete this clip? It will be removed from your history, with Cancel and Delete buttons">

| Action | Linux | macOS |
|---|---|---|
| Open / close the panel | your shortcut (see [above](#desktop-integration--shortcut-tray-theme)) | <kbd>⌘</kbd>+<kbd>⇧</kbd>+<kbd>V</kbd> |
| Search history | type | type |
| Move between tiles | <kbd>←</kbd>/<kbd>→</kbd>/<kbd>↑</kbd>/<kbd>↓</kbd> | <kbd>←</kbd>/<kbd>→</kbd> |
| Copy selected & close | <kbd>Enter</kbd> | <kbd>Enter</kbd> |
| Copy the Nth tile | <kbd>Ctrl</kbd>+<kbd>1…9</kbd> | <kbd>⌘</kbd>+<kbd>1…9</kbd> |
| Pin / unpin selected | <kbd>Ctrl</kbd>+<kbd>P</kbd> | <kbd>⌘</kbd>+<kbd>P</kbd> |
| Delete selected | <kbd>Delete</kbd> | <kbd>⌘</kbd>+<kbd>⌫</kbd> |
| Close | <kbd>Esc</kbd> / click away | <kbd>Esc</kbd> / click away |
| Copy as plain text | right-click tile | right-click tile |

Selecting a tile sets the clipboard — then paste with <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>V</kbd>
yourself (Clippy never injects keystrokes).

"Click away" works differently per compositor, and it shows. On cosmic-comp the
panel is a bottom strip that leaves the rest of the screen live: it closes when
your click moves the keyboard focus, and that click still lands where you aimed
it. On wlroots compositors (Hyprland/Omarchy) focus is no signal — it follows
the mouse and it follows window activation, so a panel that trusted it vanished
when the pointer merely crossed a window and stayed put when you clicked the
window that already had focus. There the panel covers the screen instead,
invisible except for the strip, and reads the click itself — so the click that
dismisses it is consumed, and the bar is not clickable while it is open.

## Cross-device clipboard sync

### Why it exists, and who it's for

Most clipboard sync is either locked to one ecosystem or routed through a cloud:

- **Apple Universal Clipboard** only works between Apple devices signed in to the
  **same Apple ID**, over Continuity.
- **Cloud clipboard managers** copy your clipboard — passwords, tokens, snippets —
  onto someone else's servers.

Clippy's sync is **local-first and end-to-end encrypted**: devices talk directly
to each other on your own network, with no cloud and no account. It's built for
the setups Universal Clipboard can't cover:

- A **Linux machine and a Mac** (or any mix) — copy on one, paste on the other.
- **Two Apple devices on different Apple IDs** — e.g. a work Mac and a personal
  Mac — where Continuity won't bridge them.
- Anyone who simply doesn't want clipboard contents leaving their LAN.

If all your devices are Apple and share one Apple ID, you may not need this —
Continuity already does it. Clippy's sync is for everyone else.

### How it works

- **What syncs:** text, images, and **any file** (video, PDF, …). Files arrive as
  the real file (right name + type); images and videos show a preview tile.
- **Discovery:** automatic via mDNS (zeroconf); falls back to a manual IP if your
  network blocks multicast.
- **Security:** each device has a long-term **X25519** identity key (stored
  `0600`). **Pairing runs SPAKE2** (a password-authenticated key exchange) keyed
  by a 6-digit code — neither side transmits the code or anything an
  eavesdropper could crack, and a wrong code cannot complete pairing, so a
  man-in-the-middle can't slip in a key. Every payload is encrypted +
  authenticated with **NaCl**. Only paired devices are accepted, and traffic
  never leaves the LAN. Trust is keyed to the stable identity key, so it
  survives a device's id changing.
- **Device status:** a green/grey bulb per paired device shows real reachability
  (an active check, with a "checked Ns ago" note), on both platforms.
- **Size cap:** default **512 MiB**, raise up to **2 GiB** (enforced on both
  ends). Transfers over ~5 MiB show a progress bar on the sender.

### Enable & pair

1. Turn on sync: **Linux** — *Settings → Desktop sync*, then restart Clippy; **macOS** —
   *Settings → Device sync*.
2. On one device: **Show pairing code** (Linux CLI: `clippy pair`).
3. On the other: **Enter code** (Linux CLI: `clippy pair <code>`, or
   `clippy pair <code> <ip>` if multicast is blocked).

That's it — the Linux *Desktop sync* page, the macOS *Device sync* pane and
`clippy peers` list paired devices, and either side can **unpair** later (which
clears the pairing on both).

**Rename** gives a paired device a nickname that only this computer sees. It is
never sent to the other device and stays across re-pairs. The device's own name
still shows in small text under the nickname, and clearing the nickname brings
the own name back.

<img src="docs/screenshot-sync-devices.png" width="600" alt="Clippy settings, Desktop sync page: sync on, a pairing code button, and two paired devices with Rename and Unpair buttons. The first is called Studio Mac, with its own name MacBook-Pro-14 under it">

**A firewall will break this in one direction only.** Delivery is sender-driven:
a peer opens a TCP connection to port **47823** on the receiving device for
every clip it copies. Outbound is what default policies allow, so a Linux box
with `ufw` on (Omarchy and Ubuntu ship it enabled) still delivers its own copies
and still shows every peer green — the liveness check is outbound too — while
everything the peer copies is dropped at the door. Clippy now says so itself:
`clippy status`, the Desktop sync settings page, the pairing code screen (pairing is
inbound on the code-showing device, so a firewall there blocks pairing too), the
line after pairing, the package's post-install note and the daemon's `sync.log`
all name the port and print the rule. A device that can't reach the other one
while pairing now says so, rather than "no device matched the code". It stops at saying it —
opening a port is yours to decide:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 47823 proto tcp comment 'Clippy LAN sync'
```

> **Updating from a pre-1.5.2 build?** The pairing protocol changed for the
> SPAKE2 security fix, so existing pairings are disabled and shown as *"re-pair
> required"* — re-pair once (both devices on 1.5.2) to resume syncing.

## iOS sync (iPhone and iPad)

Copy on your iPhone or iPad and paste on your Linux computer, or the other way
round. Text and images both work; iPhone photos arrive upright and as JPEG or
PNG, so every app can paste them.

There is no App Store app. Clippy gives you four shortcuts for Apple's
**Shortcuts** app, and they talk to Clippy on your local network. Nothing goes
through a cloud.

<img src="docs/screenshot-ios-sync.png" width="660" alt="Clippy settings, iOS sync page in four numbered steps: 1 link your iPhone or iPad, with two linked devices; 2 send and get with Back Tap; 3 optional, automatic from the iPhone to this computer, with sub-points A and B; 4 optional, automatic from this computer to the iPhone">

### Set it up

1. In Clippy: **Settings → iOS sync → Add iPhone or iPad…**
2. Install the four shortcuts, one by one: scan the code with the iPhone's
   Camera, tap **Add Shortcut**, then click **Next shortcut**. Keep their names.

   <img src="docs/screenshot-add-ios.png" width="480" alt="The Add iPhone or iPad window: a name field, the four shortcuts as a list, and the code of the selected one">

3. Scan the link code that Clippy shows next with the iPhone's **Camera** and
   tap **Open in Shortcuts**. The status turns from amber to green when the
   device is linked.

   <img src="docs/screenshot-ios-link.png" width="480" alt="The link step: an animated phone scanning a code, the link code, and an amber Waiting for the iPhone status">

4. Set up **Back Tap**. Without it, each send or get means opening the
   Shortcuts app. In iOS **Settings → Accessibility → Touch → Back Tap**, set
   **Double Tap** to *Send to Clippy* and **Triple Tap** to *Get from Clippy*.
   Clippy shows these steps after the link. On an iPad, or an iPhone without
   Back Tap, run the two shortcuts from Control Center, the Action button or a
   Home Screen widget.

### Send and get clips

Tap the back of the iPhone twice to send its clipboard to the computer, three
times to get the computer's latest clip. Three optional extras make it
automatic. Clippy shows the steps for each one on the iOS sync page.

- **Every iPhone copy arrives on the computer** (optional): this needs the free
  [Clip](https://altstore.io/) app on iOS 27 or later, from AltStore
  (recommended) or as a TestFlight beta. In Clippy, click **Set up…** on the
  iOS sync page. The illustrated
  [step-by-step guide](https://davidboulay.com/apps/clippy/install-clip/) shows
  every screen.
- **Skip sending when the computer is off** (optional, Linux): Clippy keeps
  a Bluetooth link to the iPhone, and two iPhone automations note whether the
  computer is near. The iPhone then stays quiet while the computer is off or
  asleep, and automatic sending also works on the iPhone's hotspot. Clippy
  pairs the iPhone and shows how to build the automations, with pictures; the
  same steps are in
  [docs/iphone-shortcut.md](docs/iphone-shortcut.md#5-triggers).
- **Every copy on the computer arrives on the iPhone** (optional): this needs
  the free **ntfy** app. Clippy sends it a small notification, *New clip on
  your computer*, and an iPhone automation then fetches the clip over your
  local network. The clip itself is never in the notification.

Once set up, both directions also work while the iPhone is locked. The setup
pages list the iPhone settings for that, and for keeping the iPhone silent.

**Updating from before 1.12.0?** Three shortcuts changed: *Send to Clippy*,
*Get from Clippy* and *Automatic send with the Clip app*. Install them again
from the notice at the top of the iOS sync page.

<img src="docs/screenshot-ios-auto.png" width="480" alt="Optional automatic sending: install the Clip app with AltStore (recommended) or TestFlight">

<img src="docs/screenshot-ios-bluetooth.png" width="480" alt="The two pages of Skip sending when this computer is off. Page 1, on the computer: a green Connected to iPhone status, a Keep connected switch and a Forget this iPhone button. Page 2, on the iPhone: the two Bluetooth automations side by side, Laptop connected with the text on and Laptop disconnected with the text off, each with a picture of its actions">

### Security and limits

- Each device gets its own key from the link code. Every request is signed
  with it, is valid for about 90 seconds, and is refused if it is replayed.
- Clippy accepts requests only from your local network, on TCP port
  **47824**. If a firewall blocks the port, the iOS sync page shows an
  **Allow on my network** button.
- **The clip contents are not encrypted** on the local network. Use iOS sync on
  networks you trust. The details are in
  [docs/iphone-bridge.md](docs/iphone-bridge.md).
- iOS sync runs on **Linux** for now. Tested on an iPhone; the iPad uses the
  same shortcuts.

## How it's built

Same portable core (history, clipboard I/O, sync) on both platforms; the panel
and OS integration use each platform's native mechanisms. macOS lets an app float
a window over everything and grab a global hotkey; Wayland — by design — does
not, so the Linux side uses the native Wayland protocols.

| Need | Linux (Wayland) | macOS |
|------|-----------------|-------|
| Panel pinned to the screen edge | **wlr-layer-shell** (`gtk-layer-shell`) | borderless **NSPanel** at pop-up-menu window level |
| Watch the clipboard | **`wl-paste --watch`** (`ext-data-control`) | **`NSPasteboard`** polling |
| Global hotkey | a **desktop shortcut** running `clippy toggle`, written by Clippy into COSMIC's or Hyprland's config, or registered with KDE Plasma's kglobalaccel | **Carbon `RegisterEventHotKey`** (⌘⇧V) |
| Menubar / tray presence | **StatusNotifierItem** (Ayatana AppIndicator) | **`NSStatusItem`** |
| UI toolkit | **GTK 3** (PyGObject) | **AppKit** (PyObjC) |
| Theme | the desktop's own palette — COSMIC's theme files, Omarchy's `colors.toml`, else the XDG portal | `NSAppearance` light/dark |
| Storage | **SQLite** + files under `~/.local/share/clippy` | same (shared core) |

On Linux, one binary plays several roles:

```
clippy daemon    # tray + overlay panel + IPC server + clipboard watcher
clippy toggle    # tiny client → tells the daemon to open/close (your shortcut runs this)
clippy settings  # open the settings window
clippy _store    # internal: wl-paste runs this on every clipboard change
```

The shortcut → `toggle` → Unix socket → daemon path is what lets a global key
open the panel without any forbidden hotkey grab. On macOS the menubar app hosts
the panel directly.

## Configuration & data

Your clipboard stays local under `~/.local/share/clippy` (Linux) / the app's
data dir (macOS):

- `history.db` — SQLite history (text + rich html inline)
- `images/`, `files/`, `received/`, `thumbs/` — copied images, file payloads,
  files received from peers, and cached previews
- `identity.key` (`0600`) + `peers.json` — sync identity key and trusted devices
- `peer-names.json` — names you gave paired devices (only this device sees them)
- `copy.wav` — synthesized copy sound

- `tabs.json`, `device-id`, `sync.log` — custom tabs, this device's stable id,
  and a log of sync deliveries
- `debug.log` — only written when diagnostics are switched on (see below)
- `usage.json` — panel-open and paste counts waiting for the next usage report

Preferences live in `settings.json` (Linux: `~/.config/clippy/`), edited via the
Settings window. Fixed limits/geometry are in `clippy/config.py`. On Linux,
`./scripts/uninstall.sh --purge` removes everything. Clippy keeps a one-time
backup the first time it edits COSMIC's shortcuts, and on Hyprland it confines
itself to a marked block, so removing the shortcut leaves the rest of your
config byte-identical.

## Anonymous usage stats

Clippy sends a small anonymous report once a day to Google Analytics, so we can
see which platforms, desktops and features people use. It is **on by default**
and you can turn it off at any time: **Settings → About → Privacy** on Linux,
**Share anonymous usage stats** in the macOS Settings window, or
`clippy stats off`. Setting `CLIPPY_NO_TELEMETRY=1` or `DO_NOT_TRACK=1` also
turns it off.

What a report contains:

- a random install id made only for these stats (not the sync device id);
- app version, platform, OS version, desktop and how Clippy was installed;
- which features are on (sync, sound, plain text, retention, theme) and how many
  paired devices, iPhones and custom tabs you have;
- how many clips are in history by type, and how many times the panel was
  opened and a clip pasted from it since the last report.

<img src="docs/screenshot-privacy.png" width="600" alt="Clippy settings, About page, version 1.12.0: the Privacy card with the Share anonymous usage stats switch turned on">

It never contains clipboard content, file names, device or host names, or
anything you type. Run `clippy stats show` to print the exact report. When you
turn stats off, Clippy deletes the install id and the pending counts, so turning
them on again later starts as a new install.

When you turn the switch off, Clippy first says what the stats are and why they
help, and offers to open GitHub for feedback instead:

<img src="docs/screenshot-stats-off.png" width="480" alt="The Turn off usage stats? dialog: the stats are anonymous and only about usage, with the buttons Turn off and give feedback, Turn off, and Keep sharing">

## When a clip won't paste

Clipboard problems on Wayland are timing- and compositor-dependent, so guessing
is expensive. Two things answer most questions:

```sh
clippy types      # what the clipboard is offering right now, and how Clippy
                  # would file it — plus who owns the X11 selection
```

```sh
CLIPPY_DEBUG=1 clippy daemon   # trace every capture, publish and release to
                               # ~/.local/share/clippy/debug.log
```

(`debug_log` in `settings.json` does the same thing permanently.) A bug report
with a few lines of that trace is worth far more than a description of the
symptom.

Two things are worth knowing before reading the output:

- **An empty X11 result is usually normal.** The compositor exports the
  selection to X11 only while an X11 window has keyboard focus, and gates reads
  the same way — so an unfocused probe (including `xclip` from a terminal) sees
  nothing even when the clipboard is perfectly healthy. It means "not exported
  yet", not "broken".
- **Some compositor bugs aren't Clippy's to fix.** cosmic-comp corrupts clips of
  256 KiB or more when proxying them from X11 to Wayland; Clippy works around it
  by writing the Wayland selection itself. See
  [`docs/cosmic-comp-clipboard-bug.md`](docs/cosmic-comp-clipboard-bug.md) for
  the analysis and a standalone reproducer.
- **Which compositor you're on changes the clipboard path.** cosmic-comp mirrors
  the regular selection into `data-control` but not back out, so there Clippy
  reaches native-Wayland apps by owning the *X11* selection and letting Xwayland
  re-expose it. Every other compositor bridges its own selections, so Clippy
  writes the Wayland selection with `wl-copy` and uses the X11 owner only for
  XWayland. `clippy status` prints the desktop it detected; getting this wrong
  is what made a clicked tile silently set nothing on Hyprland before 1.6.0.

## Limitations

- **No auto-paste.** Selecting a tile sets the clipboard; you press
  <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>V</kbd> yourself.
- **Plain/rich.** A restored rich clip is offered as `text/html` *and* as plain
  text simultaneously, so apps that only ask for plain targets paste correctly
  without you having to pick "Copy as plain text". Set `always_plain_text` in
  Settings if you'd rather formatting were never restored.
- **Linux** needs a compositor with `wlr-layer-shell` **and**
  `ext-/wlr-data-control` (COSMIC, Hyprland, Sway); a plain GNOME Wayland session
  lacks layer-shell. The panel appears on the active output.
- **Rich text pastes as plain text off cosmic-comp.** A restored clip has to
  offer `text/html` and plain text at once, and `wl-copy` carries one type per
  invocation — so on Hyprland and friends Clippy serves the plain flavor, which
  pastes everywhere. XWayland apps still get both. On COSMIC, where the
  multi-flavor X11 owner *is* the Wayland selection, formatting is preserved.
  Lifting this needs a Wayland-backend twin of the `x11clip` helper.
- **Source-app icons are macOS-only.** macOS records the frontmost app at copy
  time and shows its icon on each tile. Wayland deliberately denies apps any way
  to query the active/foreground window or its app id (a security boundary), and
  no desktop portal exposes it — so this can't be supported in a Wayland
  session. The Linux tiles show the clip's type badge instead.
- **macOS** builds are ad-hoc signed (no Developer ID), so Gatekeeper shows
  "unidentified developer" on first launch.

## Project layout

```
clippy/
  cli.py             subcommand dispatch (Linux)
  daemon.py          AppController: tray + panel + settings + IPC + retention
  panel.py           Linux overlay panel, tiles, context menu, plain/rich paste
  settings_window.py Linux settings UI + shortcut capture
  tray.py            AppIndicator tray icon
  mac_app.py         macOS menubar app + global hotkey
  mac_panel.py       macOS clipboard-history panel (tiles, tabs, filter, QuickLook)
  mac_settings.py    macOS settings window
  mac_source.py      macOS per-clip source-app map (Wayland has no equivalent)
  tabs.py            shared custom tabs store (tabs.json)  ·  mac_tabs.py alias
  clip_types.py      shared clip type classifier (label + key + icon)
  capture.py         read clipboard → storage (+ sound, retention)
  keeper.py          put the clip back when its source app closes (Linux)
  clipboard.py       backend dispatch (text/image/file read + write)
  backends/          per-OS clipboard: wayland.py (wl-*) + mac.py (NSPasteboard)
  desktops/          per-desktop shortcut + theme: cosmic.py · hyprland.py · generic.py
  x11clip.py         persistent X11/XWayland selection owner (multi-flavor)
  richtext.py        html → plain text, for clips carrying only markup
  debuglog.py        opt-in capture/publish/release trace (CLIPPY_DEBUG=1)
  notify.py          fire-and-forget desktop notifications
  updates.py         GitHub release check + in-app update  ·  mac_update.py
  sync.py            encrypted LAN sync engine (mDNS, pairing, streamed media)
  progress.py        sender transfer-progress window (large media)
  storage.py         SQLite history (+ html column, files, time retention)
  settings.py        JSON preferences
  telemetry.py       anonymous daily usage report (opt-out)
  theme.py           desktop light/dark + palette → generated GTK CSS
  sound.py           synthesize + play the copy sound
  setup.py           autostart, icons, app entry + shortcut dispatch
  ipc.py             Unix-socket control channel
  config.py          paths & limits
packaging/           deb · arch (PKGBUILD) · appimage · macos (py2app) builders
scripts/             install/uninstall + the test suite (scripts/README.md)
docs/                screenshots · cosmic-comp-clipboard-bug.md
```

## License

MIT
