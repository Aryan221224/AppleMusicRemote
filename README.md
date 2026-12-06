# Apple Music Remote

[![Release](https://img.shields.io/github/v/release/Aryan221224/AppleMusicRemote)](https://github.com/Aryan221224/AppleMusicRemote/releases/latest)
[![License: MIT](https://img.shields.io/github/license/Aryan221224/AppleMusicRemote)](LICENSE)
[![Downloads](https://img.shields.io/github/downloads/Aryan221224/AppleMusicRemote/total)](https://github.com/Aryan221224/AppleMusicRemote/releases)
![Platform: Windows 10/11](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-blue)

<p align="center">
  <img src="docs/social-preview.png" alt="Apple Music Remote: control Apple Music on your Windows PC from your phone or tablet" width="720">
</p>

Control Apple Music on your **Windows PC** from your **phone or tablet**, over your home Wi-Fi, without anything
coming to the front while you game. Search, albums, artists, playlists, a queue, now playing with artwork and PC volume.
The phone page is a normal web page, built and tested for Chrome on Android phones and tablets, and can be added to the
home screen as an app.

> Not affiliated with or endorsed by Apple. "Apple Music" is a trademark of Apple Inc. You need your own Apple Music subscription.

<!-- Demo GIF goes here: a 20-30 second recording of tapping Next on the phone while the PC changes track.
     Add it as docs/demo.gif and uncomment the next line.
![Apple Music Remote demo](docs/demo.gif)
-->

## How it works

<p align="center">
  <img src="docs/how-it-works.png" alt="Diagram: your phone talks over home Wi-Fi to Apple Music Remote on your Windows PC, which controls Apple Music" width="900">
</p>

## Screenshots

Phone layout, from Chrome on Android:

<p align="center">
  <img src="docs/screenshots/home.jpg" alt="Home screen with recently played and recommendations, and the mini player at the bottom" width="250">
  &nbsp;
  <img src="docs/screenshots/now-playing.jpg" alt="Now playing screen with artwork, play/pause, next/previous, PC volume, shuffle, repeat and Up Next" width="250">
  &nbsp;
  <img src="docs/screenshots/album.jpg" alt="Album page with Play, Shuffle, Add to Library and the track list" width="250">
</p>

Tablet and landscape layout:

<p align="center">
  <img src="docs/screenshots/now-playing-landscape.jpg" alt="Landscape now playing screen with artwork on the left and controls on the right" width="700">
</p>

The control panel on the PC (setup check, phone address and Apple Music controls):

<p align="center">
<img src="docs/screenshots/control-panel.png" alt="The control panel on the PC with setup check, phone address and Apple Music controls" width="700">
</p>
## What you get

* **Search and browse** songs, albums, artists and playlists from your phone, tablet or any Chrome on the same Wi-Fi.
* **Now playing** with artwork, queue, play/pause, next/previous and **PC volume**.
* **Quiet by design**: playback can run hidden in the background so a full-screen game keeps focus.
* **Notification controls** (optional): the song, artwork, previous / play / next in your phone's notification shade and lock screen. Turn it on under the PC tab.
* **Add to Home screen** and it behaves like an app. Phone and tablet layouts are built in.
* **One-click setup**: a control panel with a Setup check that fixes what is missing (browser, packages, firewall rule, helper extension).
* **PIN protected** and local-network only. It updates itself from this repository's releases, with a SHA-256 check and a backup.

## Good to know

* Windows 10 / 11 only, and you need your own Apple Music subscription. Phone and PC must be on the same network (guest Wi-Fi that isolates devices will not work).
* The release exe is not code-signed, so Windows SmartScreen or your antivirus may warn on first run. Choose **More info > Run anyway** only if you downloaded it from this repository's Releases page, and compare the zip with the `.sha256` file if you want to be sure.
* Browser mode streams at 256 kbps; PC app mode (Microsoft Store Apple Music app) is lossless and controls that app through Windows media keys and UI automation.
* Notification controls need Chrome on the phone to keep the page open in the background. Android only shows a web page's media notification while the page really plays sound, so the page keeps a silent loop going while your PC is playing; Android pauses other phone audio during that time. "Don't interrupt other phone audio" mutes the loop instead, but then the notification may not appear.
* It is an independent hobby project, tested on a small number of setups. If something breaks, please [open an issue](../../issues/new/choose).

## Install (Windows 10 / 11)

1. Download `AppleMusicRemote-vX.Y.Z.zip` from the [latest release](../../releases/latest) and extract it.
2. Double-click **Apple Music Remote.exe**. If Python is missing it offers to install it for you.
3. The control panel opens with a **Setup check**. Press the button next to anything that is not green. It can install
   Brave, the song-info package and the Windows Firewall rule, and set up the browser helper extension for you.
4. On your phone (same Wi-Fi) scan the QR code in the panel, type the PIN once, then Chrome menu > Add to Home screen.

The panel keeps itself up to date from this repository (Updates card). It looks for a new release twice a day and installs it when
you press **Update** (or automatically, if you switch that on). Your settings, playlists and PIN are kept.

## How it plays music

* **Browser mode** (default): Apple Music's web player runs in Brave, hidden from your game, and a small helper extension
  (`extension/`) starts songs in it. Sound is 256 kbps. The setup check can load the extension automatically in its own
  Brave profile; otherwise load the `extension` folder once at `brave://extensions`.
* **PC app mode**: uses the Apple Music app from the Microsoft Store (lossless) through Windows media keys and UI automation.

## Security

* The remote listens on your local network only and every request needs the PIN (too many wrong tries are blocked for a minute).
  Do not forward its port to the internet.
* The helper extension asks for the `debugger` permission so it can start playback in the music.apple.com tab without
  clicking; it only talks to `127.0.0.1` and `music.apple.com`.
* Updates are downloaded only over HTTPS from GitHub, checked against the release's SHA-256, restricted to this
  project's own folders, syntax-checked, and backed up in `data/update-backup` before installing.
* Searches use Apple's public iTunes Search API. No account data leaves your PC.

## Build and test from source

```
python app/panel.py                      # control panel (starts the remote)
python -m unittest discover tests        # about 350 tests, standard library only
cd launcher && GOOS=windows go build -ldflags "-H=windowsgui -s -w" -o "../Apple Music Remote.exe" .
python tools/make_release.py --exe "Apple Music Remote.exe"    # dist/ zip + .sha256 to attach to a release
```

Python 3.8+ and nothing else is needed to run it (`winrt-Windows.Media.Control` and `uiautomation` are optional pip packages the
setup check installs on request). The icon-embedding step for the exe uses [go-winres](https://github.com/tc-hib/go-winres)
with `launcher/winres/winres.json`.

To publish a version: raise `VERSION` in `app/version.py`, run the build above, create a GitHub release tagged `vX.Y.Z` and attach
the zip and its `.sha256` file. Installed copies pick it up on their next check.

To have GitHub do that for you, copy `tools/github-workflows/ci.yml` (runs the tests on every push) and
`tools/github-workflows/release.yml` (builds the exe and the zip and publishes the release whenever you push a tag such as `v1.3.1`)
into `.github/workflows/`, and the issue forms and pull request template from `tools/github-templates/` into `.github/` (see the README in that folder).

## Troubleshooting

* **The phone cannot open the page.** Check both devices are on the same Wi-Fi, run the panel's **Setup check** and fix the firewall item, and make sure the control panel is open on the PC. Public or guest Wi-Fi often blocks device-to-device traffic.
* **Songs do not start.** In browser mode, run the Setup check so the helper extension gets loaded, and make sure you are signed in to Apple Music in that Brave profile.
* **Windows warns about the exe.** See *Good to know* above.
* **Still stuck?** [Open an issue](../../issues/new/choose) with the Setup check results and your Windows version.

## Contributing

Bug reports, ideas and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md); the tests run with `python -m unittest discover tests`.
Security problems: see [SECURITY.md](SECURITY.md).

If it saves you a trip to your PC, a star on the repository helps other people find it.

## Licence

MIT. Includes [qrcodegen](https://www.nayuki.io/page/qr-code-generator-library) by Project Nayuki (MIT).
