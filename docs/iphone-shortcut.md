# The Clippy shortcuts: build steps

Status: tested on a real iPhone (French iOS), 2026-12-09. **Most people
don't build these**: Settings → iOS sync shows a QR code for each shared
shortcut (iCloud links, in `clippy/iphone.py`). This page is how they are
built, to change or rebuild them, plus the tethering tutorial (section 5),
which is not shared.

**Install (most people):** scan the codes in Settings → iOS sync, or open
these links on the iPhone, in this order:

1. [Clippy Sign](https://www.icloud.com/shortcuts/1af75bc68f714776a6ea4179c26bdef0)
2. [Clippy Link](https://www.icloud.com/shortcuts/3f1679f92c804594b1b0b771822c2f5a)
3. [Send to Clippy](https://www.icloud.com/shortcuts/7a878040d94a4beb9ee0f0097eb2ceb3)
4. [Get from Clippy](https://www.icloud.com/shortcuts/66db57c393334196bdff513af975294f)
5. [Automatic send with the Clip app](https://www.icloud.com/shortcuts/de5033307a28489f920e59d4be116851)
   (its trigger is Clip from TestFlight; with Clip from AltStore, pick Clip
   again in the trigger)

Keep their names: they call each other by name. Then run **Clippy Link** and
scan the code Clippy shows.

**Building them (to change or rebuild them):** four shortcuts. **Each numbered section below (1–4) is a separate shortcut:**
in the Shortcuts app, tap **+**, give it the section's name, and add that
section's actions. Section 5 is not a shortcut: it hooks them to Back Tap and
the Clip app. One helper does the signing, so the other three stay short:

| Shortcut | Job | Run by |
|---|---|---|
| **Clippy Sign** | Reads the saved link, signs one request | the three others (never by hand) |
| **Clippy Link** | Scans the QR code, saves it, says "Linked ✓" | you, once per computer |
| **Send to Clippy** | Sends the iPhone clipboard to the computer | Back Tap, or the Clip automation |
| **Get from Clippy** | Puts the computer's latest clip on the iPhone | Back Tap |

> **Type, don't paste.** Text pasted into a Shortcuts field from a web page or
> a document keeps its formatting, and Shortcuts then fails with *"couldn't
> convert from RTF to URL"* (seen on the first build, and with Velocity before
> it). Type URLs, paths, keys and header names on the keyboard.

Conventions below:

- **Bold** = an action's name, as found in the Shortcuts search field.
- `[Name]` = a variable or magic variable you insert (tap the field, then
  *Select Variable* or the variable bar).
- Rename a magic variable by tapping it, then *Rename*. Names here are only to
  keep the steps readable; the shortcut works without renaming.

The protocol these follow is in `docs/iphone-bridge.md` §3.3–3.4.

---

## 1. Clippy Sign (the helper)

Input: the text `METHOD` + `path` glued together, e.g. `GET/iphone/v1/hello`.
Output: a dictionary with `base` (e.g. `http://clippy-a1b2c3.local:47824`) and
`auth` (the `X-Clippy-Auth` value).

In the shortcut's details (ⓘ): turn **Show in Share Sheet** off. It needs
no input type beyond Text.

1. **Get File from Folder**: Folder = *Shortcuts*, Path = `clippy-link.json`,
   *Error If Not Found* on.
2. **Get Dictionary from Input**: input = the file. Rename result → `Link`.
3. **Get Dictionary Value**: *Value* for key `base` in `[Link]` → rename `Base`.
   It is the whole address as text, e.g. `http://clippy-a1b2c3.local:47824`.
   Don't build it from `host` and `port`: Shortcuts formats the number for your
   region, and in French 47824 becomes "47 824", a URL that can't connect.
4. **Get Dictionary Value**: key `id` in `[Link]` → `Id`.
5. **Get Dictionary Value**: key `key` in `[Link]` → `Key`.
6. **Get Contents of URL**: URL = `[Base]/iphone/v1/time`, Method GET.
   Rename result → `Time`. (Clippy's own clock: the phone's clock and time zone
   never matter.)
7. **Random Number**: Minimum `100000`, Maximum `999999999` → `Nonce`.
8. **Text**: `[Key][Time][Nonce][Shortcut Input]` (no spaces, nothing
   between them).
9. **Generate Hash**: Type *SHA256*, input = the Text above → `Sig`.
10. **Text**: `[Id].[Time].[Nonce].[Sig]` (dots between) → `Auth`.
11. **Dictionary**: add two Text items: `base` = `[Base]`, `auth` = `[Auth]`.
12. **Stop and Output**: the Dictionary.

## 2. Clippy Link (run once)

The code in *Settings → iOS sync* holds a `shortcuts://run-shortcut?name=Clippy%20Link&input=text&text=…`
address. Scanned with the iPhone's **Camera**, it opens Shortcuts and runs
Clippy Link with the link details as input. Scanned from inside Clippy Link, the
shortcut gets the same address. So the first steps accept both:

1. **If** `[Shortcut Input]` *has any value*
   - **Text**: `[Shortcut Input]`
   **Otherwise**
   - **Scan QR or Barcode**
   **End If**
2. **Get Text from Input**: input = `[If Result]`. Required: without it the
   next steps save the *picture* of the code (a PNG; seen on the first build)
   and every value read from it is empty.
3. **Replace Text**: find `^.*?[?&]text=`, replace with nothing, in `[Text]`
   (from step 2, not the Text inside the If). *Regular Expression* on.
   It removes the address and keeps the link details. Plain link details
   (an older code) pass through unchanged.
4. **URL Encode**, set to **Decode**: `[Updated Text]`.
5. **Set Name**: Name of `[URL Encoded Text]` to `clippy-link.json`.
6. **Save File**: `[Renamed Item]`, *Ask Where to Save* off, Destination
   *Shortcuts*, Subpath **empty**, *Overwrite If File Exists* on. Without
   *Overwrite*, iOS saves `clippy-link 2.json` and the helper keeps reading the
   old file.
7. **Run Shortcut**: *Clippy Sign*, input = **Text** `GET/iphone/v1/hello`
   (add a Text action with that, before this one, and pass it as input).
8. **Get Dictionary Value**: key `base` in `[Shortcut Result]` → `Base`.
9. **Get Dictionary Value**: key `auth` in `[Shortcut Result]` → `Auth`.
10. **Get Contents of URL**: URL `[Base]/iphone/v1/hello`, Method GET,
   Headers: `X-Clippy-Auth` = `[Auth]`.
11. **Show Result**: `[Contents of URL]`. Expect: *Linked to <computer> ✓*. The
   computer's Settings tab turns green at the same moment.

## 3. Send to Clippy

1. **Get Clipboard**.
2. **Get Type**: input = `[Clipboard]` (French: *Obtenir le type*).
3. **If** `[Type]` *contains* `Image`:
   1. **Get Images from Input**: input = `[Clipboard]`.
   2. **Set Variable** `Body` to `[Images]`.
4. **Otherwise**:
   1. **Get Text from Input**: input = `[Clipboard]` (plain text: a rich-text
      copy would otherwise arrive as RTF source).
   2. **Set Variable** `Body` to `[Text]`.
5. **End If**

Check the clipboard's **type**, not its content: Shortcuts converts anything
it is asked for. *Get Images* on text returns a picture of the text laid out as
a page (a copied command arrived as a 2400 × 3150 PNG), and *Get Text* on a
photo returns its name ("Clipboard 9 déc. 2026 à 00.02"). *Get Type* says
`Image` for a photo, also on a French iPhone.

**Set every input by hand.** A new action takes the output of the action just
above it. Here *Get Images* would take `[Type]` and send a picture of the word
"Image". All three actions in steps 2–4 take `[Clipboard]`.

6. **Text**: `POST/iphone/v1/clip` → **Run Shortcut** *Clippy Sign* with it.
7. **Get Dictionary Value** `base`, then `auth`, from `[Shortcut Result]`.
8. **Get Contents of URL**: URL `[Base]/iphone/v1/clip`, Method POST,
   Headers `X-Clippy-Auth` = `[Auth]`, Request Body **File** = `[Body]`.
9. **If** `[Contents of URL]` *does not begin with* `Already`:
   1. **Show Notification**: `[Contents of URL]` (e.g. *Sent to <computer> ✓*).
10. **End If**

Files (a PDF in Files, a zip) are not handled by this version: they go in
with **Get Clipboard** as a file only if you copied a file. Text and images
first; files once these work.

## 4. Get from Clippy

1. **Text**: `GET/iphone/v1/clip` → **Run Shortcut** *Clippy Sign* with it.
2. **Get Dictionary Value** `base`, then `auth`, from `[Shortcut Result]`.
3. **Get Contents of URL**: URL `[Base]/iphone/v1/clip`, Method GET, Headers
   `X-Clippy-Auth` = `[Auth]`.
4. **If** `[Contents of URL]` *begins with* `Clippy:`:
   1. **Show Notification**: `[Contents of URL]` (an error sentence from
      Clippy; don't put it on the clipboard).
   2. **Stop This Shortcut**.
5. **End If**
6. **Get Type**: input = `[Contents of URL]`.
7. **If** `[Type]` *contains* `Image`:
   1. **Get Images from Input**: input = `[Contents of URL]`.
   2. **Copy to Clipboard**: `[Images]`.
8. **Otherwise**:
   1. **Get Text from Input**: input = `[Contents of URL]`.
   2. **Copy to Clipboard**: `[Text]`.
9. **End If**
10. **Show Notification**: `Copied from Clippy ✓`.

Don't copy `[Contents of URL]` directly: Shortcuts keeps it as a *file* (named
`clip`, after the URL), and an app pastes a file as its name. Seen on the
first build: the phone pasted "clip", and the Clip automation sent that word
back to the computer. Set every input by hand.

## 5. Triggers

**Back Tap (part of the setup, not optional):** Settings → Accessibility →
Touch → Back Tap: *Double Tap* = Send to Clippy, *Triple Tap* = Get from
Clippy. Without a trigger, each send or get means opening the Shortcuts app,
so Clippy's setup shows this as its last step. On an iPad, or an iPhone
without Back Tap: Control Center (*+ → Add a Control → Shortcuts*), the Action
button, or a Home Screen widget.

**Automatic send with the Clip app** (replaces the Velocity automation; keep
Velocity's for a week, then delete it):

Shortcuts → Automation → **+** → *Notification* → App = Clip, Title contains
`Clipboard Changed` → *Run Immediately*, *Notify* off. Actions:

1. **Get Network Details**: *Wi-Fi* → *Network Name*.
2. **If** `[Network Details]` *has any value* (the phone is on a Wi-Fi):
   1. **Run Shortcut**: Send to Clippy.
3. **End If**

It sends on every Wi-Fi: home, office, a friend's. On mobile data it does
nothing, quietly, unless the computer is near (below). Limits:

- On a Wi-Fi without the computer (a café), or at home with the computer off,
  each copy shows a "couldn't connect" error. Shortcuts has no "ignore
  errors" for *Get Contents of URL*, so a condition is the only way to skip
  quietly. The Bluetooth automations below give that condition; or use *is
  any of* with a list of your networks instead of *has any value* (this one
  doesn't help when the computer is off).
- Some office and hotel networks keep devices from seeing each other; nothing
  gets through there.

**When the iPhone shares its connection with the computer** (Personal
Hotspot, by Wi-Fi or USB), the phone is not on a Wi-Fi, and Shortcuts can't
read whether the hotspot is on: its own address stays the mobile-data one
(e.g. `192.0.0.2`). The computer's **Bluetooth** connection is the signal: two
small automations keep a file up to date, and the Clip shortcut reads it.

This part is a tutorial only. The two automations are not among the shared
shortcuts, because their trigger names your own computer.

On recent iOS an automation is a shortcut whose first block is the trigger;
turn **Confirm Before Run** off (the old "Run Immediately").

1. **Laptop connected**: trigger *Bluetooth: When <computer> is Connected*.
   Actions: **Text** `on` → **Set Name** `clippy-near-laptop.txt` → **Save File**
   (*Shortcuts*, subpath empty, *Overwrite* on).
2. **Laptop disconnected**: the same with *Disconnected* and the text `off`
   (writing "off" avoids the confirmation iOS asks before deleting a file).
3. In the Clip shortcut, the check becomes:

   ```
   Get File from Folder: clippy-near-laptop.txt  (folder untouched; Error If Not Found: off)
   Get Text from Input: File
   Get Network Details (Wi-Fi → Network Name)
   If Network Details has any value
       If Text is not "off"
           Run Shortcut: Send to Clippy
       End If
   End If
   If All are true: Text is "on", Network Details does not have any value
       Run Shortcut: Send to Clippy
   End If
   ```

   The second **If** has two conditions: tap **+** in the block to add one.
   A deleted *Otherwise* can't be added back, so two blocks side by side are
   easier to build and to repair than one block with an *Otherwise*.

   A new *Get File from Folder* has *Error If Not Found* **on**: turn it off,
   or every copy fails for people without this tutorial. With no file, *Text*
   is empty and *is not "off"* is true (checked on iOS, 2026-12-20).

The two checks differ on purpose. On a Wi-Fi, the shortcut sends unless the
file says `off`: without this tutorial there is no file, and it sends as
before. With the two automations, `off` means the computer is off, asleep or
away, and the shortcut stays quiet instead of showing "couldn't connect" on
every copy. On mobile data it sends only when the file says `on`.

The file follows the Bluetooth connection, not the computer itself: with
Bluetooth turned off on the computer, automatic sending stops, also on Wi-Fi.

**The connection has to exist.** Pairing alone doesn't make one: measured on
Linux (2026-12-20), with nothing asking for the phone there is no classic
Bluetooth link, only a Low Energy one that drops and returns every 10-20 s.

- **Linux:** *Settings → iOS sync → Skip sending when this computer is
  off → Set up…*. The card *On this computer* pairs the iPhone
  (if it isn't paired yet) and has the switch **Keep connected**: Clippy then
  opens a small channel to the iPhone and opens it again whenever the iPhone
  comes back (`clippy/btlink.py`; `clippy iphone bluetooth status|on|off`).
  Nothing is read from the iPhone and no sound is routed to the computer.
- **Mac:** not built, by decision: the Mac app stays simple. The automations
  work there when something else keeps the Bluetooth connection.

One case still shows errors: the computer is near and connected by Bluetooth,
but on its own Wi-Fi while the phone is on mobile data. Rare. Back Tap works
everywhere, without any condition.

"Get from Clippy" doesn't make a loop: Clippy answers *Already on <computer>*
for what it just gave the phone, and Send to Clippy stays silent on that
answer.

**Automatic receive from Clippy** (computer → iPhone; name the automation so). iOS has no trigger for "the
computer copied something", so Clippy sends a notification instead: on every
copy here it posts *New clip on <computer>* (title `Clippy`) to an ntfy topic.
Only that sentence goes through ntfy; the clip still comes over the LAN.
Clippy sends nothing for a clip a password manager marked as sensitive, nothing
for a clip that came from the iPhone or that the iPhone just fetched, and nothing
for a clip from an app excluded with *Save, but don't sync*. Pings are at least
10 seconds apart: one ping announces every copy made since the last one.
The free ntfy.sh service allows **250 notifications a day** per internet
address, shared by every device at home: about **250 copies a day** reach the
iPhone this way. Copies less than 10 seconds apart share one notification, so
a quick series counts once. When ntfy.sh refuses (*Too many notifications
today*), Clippy stops sending for an hour; the clips still wait for the app,
so pulling down in the ntfy app shows them. A **Send test** that gets through
ends the pause.

1. On the computer: *Settings → iOS sync → Every copy here arrives on the iPhone*.
   By default **this computer is the ntfy server**: nothing else to install
   (`clippy iphone push builtin`; `clippy iphone push status` shows the
   server and topic). Clippy answers the ntfy app on the bridge port, and
   wakes it through ntfy.sh with an empty request to
   `https://ntfy.sh/<sha256 of "server/topic">` (as any self-hosted ntfy
   does): ntfy.sh never sees the text. Or use a server of your own:
   `clippy iphone push set https://ntfy.example.com/<topic> --token -`.
   `clippy iphone push test` sends a test.
2. On the iPhone: install **ntfy**, tap **+**, type the topic, turn on *Use
   another server* and type the server (`http://clippy-xxxxxx.local:47824`
   for the built-in one; no login). An own server needs
   `upstream-base-url: "https://ntfy.sh"` or iOS gets the notification late.
3. Shortcuts → Automation → **+** → *Notification* → App = ntfy, Title
   contains `Clippy` → *Run Immediately* → **Run Shortcut** *Get from Clippy*.

With the built-in server, away from the computer's network the ntfy app can't
fetch the message, so nothing shows and nothing runs. With a server reachable
from anywhere, the notification arrives and Get from Clippy fails with
"couldn't connect": add the `clippy-near-laptop.txt` check above.

## 6. When something fails

The phone shows one sentence from Clippy; the computer shows the same problem
in *Settings → iOS sync* (the iPhone's row) and in `clippy iphone list`.

| The phone says | Meaning | Fix |
|---|---|---|
| *Shortcuts can't find Clippy Link* (after scanning with the Camera) | the shortcuts aren't installed yet, or Clippy Link was renamed | install the shortcuts (step 1 of Add iPhone or iPad…) and keep their names |
| *clippy-link.json doesn't exist* | Clippy Link hasn't saved the file yet | Run Clippy Link; check Files → iCloud Drive → Shortcuts |
| *wrong key for <computer>* | `[Key]`, `[Time]`, `[Nonce]` or the method/path text differ from what Clippy expects | Check step 8 of Clippy Sign: no spaces; Shortcut Input is exactly e.g. `POST/iphone/v1/clip` |
| *this shortcut isn't linked* | the header is missing or malformed | Check the header name `X-Clippy-Auth` and the dots in step 10 |
| *this iPhone was removed* | it was removed in Settings | Add it again, run Clippy Link |
| *only devices on your local network* | the phone isn't on the LAN | Join the Wi-Fi or hotspot |
| *couldn't convert from RTF to URL* | a URL part was pasted with its formatting, or `base` is empty | type the URL part by hand; check `clippy-link.json` is ~300 bytes of text, not a PNG (Clippy Link step 2) |
| `auth` has two dots side by side (`id..nonce`) | the time is empty because `base` is empty | Clippy Sign step 3: retype the key `base` (lowercase, no space); its input is `[Link]` |
| copied text arrives as a picture of a page | Send to Clippy asks for images first | Branch on **Get Type** (section 3) |
| a picture of the word "Image" arrives | *Get Images* takes `[Type]`, not `[Clipboard]` | Set its input to `[Clipboard]` by hand |
| Get from Clippy pastes `clip` or a file name | the result was copied as a file | Branch on **Get Type** before *Copy to Clipboard* (section 4) |
| a photo arrives as text (its name) | the branch checks text instead of the type | Branch on **Get Type** (section 3) |
| *Could not connect to the server* right away | wrong address | Safari on the phone: open `<base>/iphone/v1/time`; it must show a number. A space in the port (`47 824`) means the address was built from the number |
| Nothing, then a timeout | firewall, or the name doesn't resolve | Settings → iOS sync shows the firewall card if blocked; else use `ip_base` instead of `base` in Clippy Sign step 3 |
| *too large* | over the size limit (Sync tab) | — |

## Lessons from the first build (2026-12-08/09)

- Each numbered section is its own shortcut.
- Never build a URL from a number in Shortcuts: it is formatted for the
  region ("47 824").
- **Save File** with the raw scan result saves the QR code's picture. Use
  **Get Text from Input** first.
- Text pasted into Shortcuts fields keeps its formatting and breaks URLs.
- Shortcuts converts anything it is asked for: branch on **Get Type**, never on
  what *Get Images* or *Get Text* return.
- A new action takes the output of the action above it: set inputs by hand.
- *Get Contents of URL* returns a file; copied as is, it pastes as its name.
  Turn it into an image or text first. Clippy r7 sends an image copied as a
  file (a .jpg from the file manager) as an image.
- iPhone photos are stored sideways with an EXIF "rotate" tag; Clippy r6 turns
  them upright on arrival.
- iOS keeps edited and cropped screenshots as HEIC, which many Linux apps
  (the Claude app among them) can't paste. Clippy r8 converts HEIC on arrival:
  PNG for a screenshot, JPEG for a camera photo (needs libheif).
- Shortcuts can't tell "sharing my connection" from "on mobile data": the
  hotspot state isn't readable and the phone's address doesn't change. A
  Bluetooth trigger on the computer stands in for it.
- **Save File** doesn't create a missing folder, so a `Clippy/` subfolder would
  have to be made by hand on every iPhone. The files sit at the top of the
  Shortcuts folder instead, which always exists: `clippy-link.json`,
  `clippy-near-laptop.txt`.
- A folder picked in *Get File from Folder* is stored as a reference to *your*
  iCloud folder (with an account ID) and breaks on other phones. Leave the
  folder field as the action created it (the Shortcuts folder) and type a path.
