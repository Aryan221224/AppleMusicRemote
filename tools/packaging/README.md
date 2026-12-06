# Packaging drafts

Draft manifests for installing Apple Music Remote with a package manager. **They have not been tested yet.** Test before submitting.

## Scoop

`scoop/apple-music-remote.json` is for your own bucket (a GitHub repo named `scoop-bucket` with a `bucket/` folder), which anyone can add with
`scoop bucket add aryan https://github.com/Aryan221224/scoop-bucket`, then `scoop install apple-music-remote`.
Check it on a clean machine: install, launch from the Start menu shortcut, and confirm `data/` is kept after `scoop update`.
The app has its own updater; when installed through Scoop prefer `scoop update` so the two do not fight.

## winget

`winget/manifests/` follows the community repository layout (version, installer and locale files). To submit:

1. Publish the release and confirm the zip's SHA-256 matches `InstallerSha256` (uppercase in the manifest).
2. Run `winget validate --manifest tools\packaging\winget\manifests`, then `winget install --manifest tools\packaging\winget\manifests` to test locally (you may need `winget settings --enable LocalManifestFiles`).
3. Because the launcher exe needs the `app` folder next to it, check that a zip with a nested *portable* exe still finds its files when run through winget's link. If it does not, use another approach (for example an installer) before submitting.
4. Submit with `wingetcreate` or a pull request to microsoft/winget-pkgs.

Update the version and hash in these files for every release.
