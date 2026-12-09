# Install the Clip app on the iPhone

Clippy's automatic send (shortcut 5, *Automatic send with the Clip app*) needs
**Clip**, a clipboard manager for iOS. Clip notices each copy on the iPhone, and
shortcut 5 then sends it to Clippy.

You don't need Clip to use Clippy on the iPhone: the Back Tap shortcuts work
without it. Install Clip only if you want every copy sent without tapping.

There are two ways to get Clip. Use TestFlight unless you have a reason not to.

| | TestFlight | AltStore |
|---|---|---|
| Where | Anywhere | AltStore PAL: EU only. AltStore Classic: anywhere, with a computer |
| Cost | Free | Check altstore.io (it has changed over time) |
| Upkeep | Each beta build works for 90 days; install the next one from TestFlight | AltStore Classic: refresh from a computer every 7 days |
| Works with shortcut 5 as is | Yes | Yes, after you choose Clip again in its trigger |

## TestFlight

TestFlight is Apple's app for beta versions. This installs the **beta** of Clip.
The developer shares the TestFlight invitation on their Patreon, with each
beta: get it there, not from a copy elsewhere.

1. On the iPhone, install **TestFlight** from the App Store.
2. On the iPhone, open the developer's Patreon, <https://www.patreon.com/rileyshane>,
   and find the latest post about a Clip beta (for example *Clip 1.3b1*).
3. Open the TestFlight link in that post. Tap **Accept**, then **Install**.
4. Open **Clip** once. Allow its notifications when it asks.
5. In iPhone **Settings → Apps → Clip**, set **Paste from Other Apps** to **Allow**.
   Without this, iOS asks for permission each time Clip reads a copy.

If the page says *"This beta is full"*, use AltStore.

Each beta build stops working 90 days after it was published. TestFlight
shows the days left under the app's name. When a new build is ready,
TestFlight tells you: install it. If a build expires with no new one, Clip
stops opening until the next beta, or you move to AltStore.

## AltStore

AltStore is an app store outside Apple's App Store. It has two versions:

- **AltStore PAL**, in the European Union only. It installs like a normal app.
- **AltStore Classic**, anywhere. It needs a computer with AltServer, and the
  apps must be refreshed from that computer every 7 days.

1. Install AltStore with the official instructions on <https://altstore.io>
   for your version.
2. In AltStore, open **Browse**, find **Clip**, and tap **Free** or **Get**.
   The developer may ask you to sign in with Patreon first.
3. Open **Clip** once. Allow its notifications when it asks.
4. In iPhone **Settings → Apps → Clip**, set **Paste from Other Apps** to **Allow**.

**Then, in shortcut 5:** shortcut 5's trigger points at the TestFlight build
of Clip. With Clip from AltStore, open the automation, tap its trigger, and
choose **Clip** again.

## Next

Back in Clippy, **Settings → iPhone → Send every copy automatically → Set up…**,
click **Clip is installed**, and scan the code for shortcut 5.
