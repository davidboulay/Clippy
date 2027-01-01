# iPhone bridge — design

Status: **in development**, 2026-12-08. Built: the engine (`clippy/iphone.py`),
the daemon wiring, `clippy iphone add | list | link | remove`, the self-test
(`scripts/iphone_bridge_test.py`). Not built yet: the settings UI, the shortcut,
the firewall scope for hotspots. Research notes: Nextcloud collective "Clippy".

Goal: copy on an iPhone and paste on a Clippy machine (Linux or macOS), and the
other way round, with a setup that takes **one screen and no typing**, and that
keeps working when the laptop docks, undocks or changes network.

## 1. What we learned from setting up Velocity Bridge

On 2026-12-06/07 we set up [Velocity Bridge](https://github.com/Trex099/Velocity-Bridge)
(iOS Shortcuts → HTTP server on the laptop) on a CachyOS XPS. It works, but it
took a long debugging session. Every problem below came from the setup or the
network, never from the core idea (iOS Shortcut + a small HTTP endpoint).

| # | What went wrong | Root cause | What the user saw |
|---|---|---|---|
| 1 | App would not start | The AppImage bundled an old `libwayland-client`; WebKit aborted (`EGL_BAD_PARAMETER`) | Nothing, the app just exited |
| 2 | Shortcut failed at once | The URL was pasted as rich text into the shortcut | "Couldn't convert from RTF to URL" |
| 3 | Firewall dropped the phone | ufw default DROP; the port was never opened | The shortcut hung, then timed out |
| 4 | URL kept changing | Avahi renamed the host 218 times in one boot (`host-61.local` … `host-219.local`): wired and Wi-Fi on the same LAN made it hear its own announcement | The URL shown in the app was different every time |
| 5 | URL changed per network | Home `192.168.1.x`, iPhone hotspot `172.20.10.x` | Works at home, fails on the hotspot |
| 6 | Phone tried IPv6 | `.local` resolved to IPv6 first; the server listened on IPv4 only | The shortcut hung |
| 7 | "TLS error" | The URL was typed `https://`; the server is plain HTTP | A misleading TLS error |
| 8 | "Authentication failed" | The token in the shortcut was wrong (copied with formatting / stale) | Nothing on the phone; only the laptop log said so |
| 9 | No way to tell where it broke | No feedback from the server, no status on the laptop | Each fix needed a terminal and the journal |

Seven of the nine are **typing or addressing** problems. If the user never
types a URL or a token, and the address never changes, they disappear.

## 2. Constraints on the iPhone side

- **Shortcuts is the only way in** without an App Store app: it can run on a tap,
  Back Tap, the share sheet, a widget or a Control Center button, and it can
  call HTTP endpoints. No background sync.
- Shortcuts **cannot browse Bonjour** services, but it **does resolve `.local`
  names**.
- Shortcuts has **no error handling** (no try/catch): if "Get Contents of URL"
  fails, the shortcut stops. So it needs **one** address that always works,
  not a list to try.
- It accepts **plain `http://`** to a LAN name or IP. `https://` needs a
  certificate the phone trusts, which a LAN device can't get easily.
- It has **SHA-256** ("Generate Hash"), dates and text, but **no HMAC and no
  encryption**. Clippy's NaCl sync protocol is out of reach for a shortcut.
- A shortcut **can scan a QR code** and **save a file** in iCloud Drive's
  `Shortcuts` folder. That's how it can be configured without typing.
- A shortcut can be distributed as an **iCloud link** (`icloud.com/shortcuts/…`),
  which opens straight into "Add Shortcut".

## 3. Proposal: "Add iPhone" in Clippy

### 3.1 The user's view (the whole setup)

Built so far (*Settings → iPhone* tab): name field + **Add iPhone** → step text,
the QR code (rendered with `qrencode`, now a package dependency; **Copy link
text** as a fallback), "Waiting for the iPhone…" that turns into "linked ✓"
when the first request arrives, the firewall card, and one row per iPhone
(bulb, last action, last problem, **Show code**, **Remove**). Step 1 (the
published shortcut) doesn't exist yet.

*Settings → Sync → **Add iPhone*** opens one screen with three steps. Each step
turns green by itself as it completes.

1. **Get the shortcut.** A QR code: scan it with the iPhone camera → *Add
   Shortcut*. One shortcut, **Clippy**, with two actions inside: *Send to
   Clippy* and *Get from Clippy*.
2. **Link this iPhone.** Run the shortcut once. It asks to scan a code; point it
   at the second QR on the screen. That QR carries everything (address, key,
   machine name). The shortcut saves it and says "Linked to XPS ✓". Clippy
   shows "iPhone linked ✓" at the same moment, because the first request has
   arrived.
3. **Make it one tap.** Optional tips with pictures: Back Tap (double tap =
   send, triple tap = get), share sheet, widget.

If the firewall blocks the port, step 2 shows the existing **firewall card**
(*Allow on my network*) inline, before the user ever gets a timeout.

No URL, no token, no `http` vs `https`, nothing to paste.

### 3.2 A stable address Clippy owns

Clippy already runs mDNS (python-zeroconf) for peer discovery. Its service
record currently uses the service name as the host. Instead, publish a host
name that **Clippy owns**: `clippy-<6 chars of the device id>.local`, e.g.
`clippy-7f3a2c.local` (`ServiceInfo(server=…)`).

- **Unique by construction**, so it never collides with the OS host name or
  another machine, and it does not depend on Avahi's host name. Problem 4
  (renames) can't happen to it.
- **No root**, nothing to install. Works the same on macOS.
- **Updated on every network change**: on Linux the kernel reports it and
  `readvertise()` runs within a second (`clippy/netwatch.py`), with a
  60-second timer as a safety net. So it follows dock, undock, hotspot and
  Wi-Fi: problem 5 goes away.
- Publish the **IPv4 address only** and make the bridge listen **dual-stack**
  (`::` with `IPV6_V6ONLY=0`). Either way, problem 6 goes away.

The QR config contains this name, plus the current IP as a fallback the shortcut
uses only if it receives "name not found". (Shortcuts can't catch errors, so the
fallback is a separate "Repair" action in the shortcut, not an automatic retry.)

### 3.3 The endpoint

A small HTTP server inside the daemon, **off until an iPhone is added**, on its
own port **47824** (next to the sync port 47823), plain HTTP.

| Request | Does |
|---|---|
| `GET /iphone/v1/hello` | Link check; returns the machine name. Marks the iPhone "linked". |
| `POST /iphone/v1/clip` | Body = text, image or file (Shortcuts sends the type). Stored in history and put on the clipboard, like a clip from a synced peer. |
| `GET /iphone/v1/clip` | Returns the latest clip (text or image, or a file). |

Every response is short, human text the shortcut shows as a banner: "Sent to
XPS ✓", "Clippy: this iPhone was removed, link it again", "Clippy: too large
(cap 512 MiB)". Problem 9 goes away on the phone side.

### 3.4 Authentication

Each iPhone gets its own random 32-byte key at step 2, stored like a peer
(named, listed in Settings, **removable**). The key travels once, inside the QR
on the screen, never over the network.

Requests don't send the key. They send `X-Clippy-Auth: <iphone-id>.<unix
time>.<nonce>.<sha256(key ‖ time ‖ nonce ‖ METHOD ‖ path)>`, which a shortcut
can compute with "Generate Hash" (lowercase hex). The nonce is 1–64 letters or
digits that change per request ("Random Number"): without it, two requests in
the same second share a signature and the second is refused as a replay (the
self-test caught this). The time is UTC unix seconds. Clippy accepts a time
within ±90 s and refuses a repeated signature. A captured header is useless
after 90 s and can't be used for another request or method.

The body is not covered by the signature: hashing an image in Shortcuts may not
hash the exact bytes it uploads, and a mismatch would be impossible to debug
from the phone. An attacker on the LAN who can intercept *and* block the
original request could swap its body. That is within the plaintext limit below.

> **Honest limit:** the clip contents travel **unencrypted** on the local
> network (Shortcuts can't encrypt). That's weaker than Clippy's peer sync,
> which is end-to-end encrypted. The bridge is opt-in, LAN only (requests from
> outside private ranges are refused), and the Settings card says so in one
> line.

### 3.5 Status on the computer

The iPhone row in *Settings → Sync* shows a bulb plus the **last contact and the
last problem**, in words: "Last send 2 min ago ✓", or "Refused 18:48: wrong key
(link again)", or "Refused: clock off by 4 min". `clippy status` prints the same
thing. Problem 8 would have been visible in one glance instead of in a log.

A received clip shows the usual "From <iPhone name>" notification.

### 3.6 Firewall

Built (`firewall.iphone_block()`). The bridge port gets the same treatment as
47823, with a wider scope, because an iPhone hotspot is `172.20.10.0/28`, not
the home /24: the fix allows the RFC1918 ranges (`10/8`, `172.16/12`,
`192.168/16`) to 47824 only, as **one** root command (`sh -c "ufw allow … &&
…"`), so the user types the password once. Clippy still never opens a port
without a click.

The fix lives in the UI, not in a terminal: the *Settings → iPhone* tab shows a
firewall card with two buttons (`FirewallCard` in `settings_window.py`, also
used by the Sync tab now):

- **Allow on my network**: runs the rule through pkexec (one password prompt).
  Success is judged by re-reading the rules, not by the exit code.
- **Copy command**: the fallback when pkexec fails (no polkit agent, prompt
  dismissed, unusual setup). The same command goes on the clipboard to paste
  into a terminal; the card then re-reads the rules every 3 s for 10 min and
  disappears by itself once the port is open.

Known gap: the check asks "does any rule allow 47824", not "from which
sources". A rule limited to the home /24 hides the card while the hotspot
stays blocked.

### 3.7 Shortcut distribution

Version 1: David builds the **Clippy** shortcut once on his iPhone and shares it
as an iCloud link; Clippy shows that link as step 1's QR. A new shortcut version
means a new link in a Clippy release.

Later, if needed: build the `.shortcut` file in the repo and sign it on macOS
(`shortcuts sign`), so the shortcut is reviewable in git and served by Clippy
itself.

### 3.8 Automatic send with Clip (optional)

The Clip app (TestFlight; github.com/rileytestut/Clip) posts a "Clipboard
Changed" notification on every copy, without reading the clipboard. A personal
automation *When I receive a notification from Clip* runs the shortcut, and
Shortcuts reads the clipboard ("Always Allow"). That makes iPhone → Clippy
automatic. What the bridge does for it:

- **Echo**: a clip equal to what `GET /clip` handed out in the last 10 minutes,
  or to the newest history entry, is answered "Already on <machine> ✓" and
  dropped. Without this, "Get from Clippy" → Clip fires → the shortcut sends it
  back → Clippy syncs it again.
- The shortcut should check the Wi-Fi name first (Shortcuts can't catch
  errors; away from home every copy would fail).
- Send text as plain text: run "Get Text from Input" on the clipboard first,
  or a rich-text copy arrives as RTF/HTML source.
- Send images and files as the raw file (Request Body: File), not base64 JSON.
  Clippy detects images from their bytes when the type label is missing.

Clip is a dependency we don't control (a beta; builds expire after 90 days).
The one-tap shortcut keeps working without it.

## 4. Velocity vs. the proposal

| Step | Velocity Bridge (as lived) | Clippy iPhone bridge |
|---|---|---|
| Install on the computer | Separate app; AppImage needed a launcher fix | Already installed |
| Open the firewall | Terminal + sudo, found by reading the kernel log | *Allow on my network* button in the setup screen |
| Get the shortcuts | 2 QR codes | 1 QR code, 1 shortcut |
| Configure the shortcut | Type URL + paste token, as plain text, `http` not `https` | Scan a QR once |
| Address | Host name renamed by Avahi, IP differs per network | `clippy-xxxxxx.local`, owned by Clippy, follows every network |
| Wired + Wi-Fi on the same LAN | Needed a NetworkManager rule | No effect on Clippy's name |
| IPv6 | Needed an Avahi change + firewall reject | Dual-stack listener |
| When something fails | "TLS error" / hang on the phone; journal on the laptop | A sentence on the phone, and the reason in Settings |
| Starts at login | No (separate app) | Yes (Clippy daemon) |
| Removing a phone | Regenerate the shared token | Remove that iPhone in Settings |

## 5. Build plan

1. **Engine** (`clippy/iphone.py`, shared by Linux and macOS): dual-stack HTTP
   server on 47824, auth check, replay cache, store + inject through the same
   path as `SyncEngine.on_receive` / `_store_and_inject_media`, iPhone list in
   the data dir, last-contact status.
2. **mDNS**: `server=clippy-<id>.local.` on the existing service record, IPv4
   only, refreshed by `readvertise()`.
3. **Linux UI**: *Add iPhone* dialog in `settings_window.py` (QR codes, live
   steps, firewall card), iPhone rows in the Sync tab. CLI: `clippy iphone add |
   list | remove`.
4. **macOS UI**: the same in `mac_settings.py`.
5. **Shortcut**: build, test from home Wi-Fi, docked, and the iPhone hotspot;
   share the iCloud link.
6. **Tests**: auth (good, bad key, stale time, replay), size cap, refusal of
   public source addresses, mDNS name format; a scripted end-to-end test with
   `curl` playing the shortcut.
7. **Docs**: README section "iPhone", SECURITY.md (plaintext limit), release
   notes.

Velocity Bridge stays installed until the Clippy bridge has worked for a week
in daily use.

## 6. Decisions

Taken on 2026-12-08 (the recommended options; change them before the shortcut
ships if needed):

1. **Port 47824** for the bridge, separate from sync.
2. **One shortcut with two actions** (Send / Get).
3. **Replay-safe hashed header** (with a nonce, see 3.4).
4. **Engine for both platforms, Linux first.** The engine runs in the Linux
   daemon and the headless macOS daemon. The macOS menu-bar app
   (`mac_app.py`) doesn't start it yet.

5. **What the app offers (2026-12-09).** Settings → iPhone shows five iCloud
   links: Clippy Sign, Clippy Link, Send to Clippy, Get from Clippy and
   *Automatic send with the Clip app*. The two Bluetooth automations for
   tethering (*Laptop connected / disconnected*) are a tutorial only, not a
   download: their trigger names one specific computer, so a shared link can't
   carry them. The tutorial is section 5 of `docs/iphone-shortcut.md`.

Not taken: **Tailscale / use away from home** (2026-12-08). It would need the
tailnet name in the link, accepting `100.64.0.0/10`, a firewall rule for
`tailscale0` and a network switch in the shortcut: too specific to one setup
for a public project. The bridge stays LAN-only.

Not taken: our own iOS app (Clip-like, AltStore). Only if automatic
Clippy → iPhone becomes important or Clip disappears; see the collective.
