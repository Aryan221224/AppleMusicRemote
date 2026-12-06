# Contributing to Apple Music Remote

Thanks for helping. This is a small, student-built project, so keep changes focused and easy to review.

## Ways to help

* **Report a bug** with the issue form (include your Windows version, which mode you use, and the Setup check results).
* **Test on your setup** (different phones, tablets, Wi-Fi routers, Windows versions) and tell us what worked.
* **Improve the docs** or translate the README.
* **Fix an issue** labelled `good first issue`.

## Development setup

You need Python 3.8+ (no other packages for the app itself).

```
git clone https://github.com/Aryan221224/AppleMusicRemote.git
cd AppleMusicRemote
python app/panel.py                      # control panel, starts the remote
python -m unittest discover tests        # run the whole test suite
```

The Windows launcher (`launcher/`) is Go; see the README for the build command.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Make one logical change. Add or update tests in `tests/` when behaviour changes.
3. Run `python -m unittest discover tests` and make sure it passes.
4. Describe what you changed and why, and how you tested it (device, Windows version).
5. Do not commit personal data, PINs, cookies, or files from the `data/` folder.

## Code style

Standard library only for the app; keep new dependencies optional. Prefer small functions with clear names and short comments for anything non-obvious.

## Conduct

Be kind and assume good intent. Harassment or personal attacks are not welcome.

## Licence

By contributing you agree that your contributions are licensed under the MIT licence of this project.
