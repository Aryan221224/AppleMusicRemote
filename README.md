# Apple Music Remote

Control Apple Music on your **Windows PC** from your **phone or tablet**, over your home Wi-Fi, without anything
coming to the front while you game. Search, albums, artists, playlists, a queue, now playing with artwork and PC volume.
The phone page is a normal web page, built and tested for Chrome on Android phones and tablets, and can be added to the
home screen as an app.

> Not affiliated with or endorsed by Apple. "Apple Music" is a trademark of Apple Inc. You need your own Apple Music subscription.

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
into `.github/workflows/`.

## Licence

MIT. Includes [qrcodegen](https://www.nayuki.io/page/qr-code-generator-library) by Project Nayuki (MIT).
