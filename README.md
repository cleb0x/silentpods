# SilentPods

Type on a Windows PC by **silently mouthing phrases** while wearing an AirPod.

The AirPods motion sensor feels your jaw move. The **SilentPods iPhone app** reads that sensor and sends it over
Wi-Fi to **SilentPods for Windows**, which recognises the word and types it into whatever window you're using.

```
AirPods ──Bluetooth──► iPhone app ──Wi-Fi──► Windows program ──► types the word
```

> **This is an experiment.** It recognises a small set of phrases that you train yourself. It is not free
> dictation. The recognizer is a port of [Spiro-12/silent-speech](https://github.com/Spiro-12/silent-speech)'s
> model, which reaches about 97% on a new session for its author. Your result depends on how you record: follow
> the training tips below and watch the score in the Train tab.

## What you need

- An iPhone (iOS 15 or newer) and AirPods with head tracking: **AirPods Pro (any), AirPods 3 / 4, or AirPods Max**
- A Windows 10/11 PC on the **same Wi-Fi** as the iPhone
- A free Apple ID (the one on your iPhone works)
- A USB cable for the iPhone (only to install the app)

---

## Step 1: Put the app on your iPhone (about 10 minutes, once)

Apps from outside the App Store are installed with **Sideloadly**, a free Windows tool.

1. **Install iTunes and iCloud from Apple's website**, not the Microsoft Store versions. If you have the Microsoft
   Store versions, uninstall them first. Sideloadly needs these to talk to the iPhone.
   Sideloadly's FAQ has the right download links: https://sideloadly.io/faq
2. **Install Sideloadly** from https://sideloadly.io
3. **Download the app file:**
   **[SilentPods.ipa](https://github.com/cleb0x/silentpods/releases/download/latest/SilentPods.ipa)** (from this repo's Releases page).
4. Plug the iPhone into the PC with the cable. On the iPhone, tap **Trust** and enter your passcode.
5. Open Sideloadly. Drag **SilentPods.ipa** onto it, type your **Apple ID** email, click **Start**, and enter
   your Apple ID password when Sideloadly asks. It goes straight to Apple to sign the app.
6. On the iPhone:
   - **Settings › General › VPN & Device Management** › tap your Apple ID › **Trust**.
   - iOS 16 or newer: **Settings › Privacy & Security › Developer Mode** › turn on, restart, confirm.
     (The Developer Mode switch only appears after step 5.)
7. Open **SilentPods** on the iPhone. Tap **Allow** for *Motion & Fitness* and for *Local Network*.

**With a free Apple ID the app stops opening after 7 days.** Repeat step 5 (plug in, drag, Start) to renew it
for another 7 days; your training stays on the PC. A paid Apple Developer account ($99/year) makes it last a year.

## Step 2: Start SilentPods on the PC

1. Install Python from https://www.python.org/downloads/ if you don't have it (tick **Add python.exe to PATH**).
2. Download this repo (green **Code** button › **Download ZIP**) and unzip it.
3. Open the `pc` folder and double-click **`Start SilentPods.bat`**. The first start takes about a minute.
4. If Windows Firewall asks, click **Allow**.

## Step 3: Connect, train, use

1. **Connect.** Put **one** AirPod in and open the iPhone app. It finds the PC by itself and both show a green
   tick. If not, point the iPhone **Camera** at the QR code on the PC and tap the banner.
2. **Train.** In the PC's **2. Train** tab, SilentPods prompts you (on the PC and on the iPhone) with a phrase
   or with *(mouth closed)*. Hold **Space** or the big iPhone button, mouth it with no sound, and let go. A session
   is 15 takes of every phrase (about 10 minutes). The **How well it knows your phrases** score updates after
   every take.
3. **Use.** In **3. Use**, click into any app, hold **Right Ctrl** (or the iPhone button), mouth a phrase and let
   go. SilentPods types it when it is sure enough (the *How sure before typing* bar). Each phrase can type its
   own text instead, for example mouth *new line* and it presses Enter (`{enter}`).

### How to record so it works

These come from [Spiro-12/silent-speech's calibration guide](https://github.com/Spiro-12/silent-speech/blob/main/docs/calibration.md):

- **Wear one AirPod, always in the same ear.** A model learns one ear; the other ear scores far lower.
- **Keep your head still**, resting against a chair if you can. A nod is much bigger than a mouthed word.
- **Mouth clearly and a bit bigger than normal**, no sound, the same speed and size every time.
- **Press a moment before you start and let go a moment after.** SilentPods also keeps 0.3 s on each side.
- **Use phrases, not single words.** The AirPods feel your jaw's rhythm, not your lips. Phrases with different
  numbers of syllables (*yes please*, *no thank you*, *play my music*) are much easier to tell apart than
  *yes / no / stop*.
- **(mouth closed)**: mouth closed and still, no nods or swallows. It teaches SilentPods what "nothing" looks like.
- **15 takes per phrase, and more sessions.** Between sessions take the AirPod out and put it back, then press
  **Start next session**. More sessions on different days help the most.

## Troubleshooting

| Problem | Fix |
|---|---|
| iPhone says *PC: not connected* | Same Wi-Fi on both? On the PC, set this Wi-Fi to **Private** (Settings › Network & internet). Allow SilentPods (Python) in Windows Firewall. Or scan the QR code. |
| *AirPods: not detected* | AirPods must be connected to the iPhone and in your ears. Only head-tracking models work. Check Settings › Privacy & Security › Motion & Fitness › SilentPods. |
| App won't open after a week | The free 7-day signature ran out. Repeat Step 1, item 5. |
| It keeps saying *not sure* | Same ear as when you trained? More takes, another session, mouth bigger, head still. Lower the *How sure* bar a little. |
| Words are typed into the wrong place | SilentPods types into the window that has focus when you let go of the key. |
| Nothing is typed into some apps | Apps running as administrator ignore typing from normal programs. |

## How it works

- **iPhone app** (`ios/`, Swift): reads `CMHeadphoneMotionManager` (user acceleration, rotation rate, attitude)
  and sends each reading as a small JSON UDP packet to the PC, which it finds with Bonjour (`_silentpods._udp`).
- **Windows program** (`pc/`, Python + numpy + Tkinter): a port of Spiro-12/silent-speech's DTW + kNN model.
  Each take is mirrored to the left-AirPod frame if it came from the right AirPod, put on a 50 Hz grid, high-passed
  at 1 Hz, stretched to 96 points and normalised on its own. A new take is compared with every recorded take by
  dynamic time warping; the 3 closest vote, and the confidence includes pretend "unknown" and "stillness"
  competitors so random movement isn't typed. On Spiro's published recordings this port gives the same results as
  the original (96.6–100% on a new session from the same ear). Settings and takes live in `%APPDATA%\SilentPods`.
- **Build** (`.github/workflows/build-iphone-app.yml`): GitHub's macOS runners build the unsigned `SilentPods.ipa`
  and attach it to the `latest` release. Sideloadly signs it with your Apple ID.

Test the PC side without a phone: `python tools/fake_phone.py --demo` (in `pc/`), or run `python tools/selftest.py`.

## Credits

- [Spiro-12/silent-speech](https://github.com/Spiro-12/silent-speech) (MIT): the recognizer (preprocessing, DTW +
  kNN, confidence) and the training method are ported from it.
- [joeblau/subvox](https://github.com/joeblau/subvox) (MIT): the original AirPods silent-speech prototype for Mac.
- [takanakahiko/Kishimen](https://github.com/takanakahiko/Kishimen): showed streaming AirPods motion from an
  iPhone over UDP.

MIT licence, see [LICENSE](LICENSE).
