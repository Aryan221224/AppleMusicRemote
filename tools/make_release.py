"""Builds the release zip the installed apps update from.

    python tools/make_release.py --exe "path/to/Apple Music Remote.exe"

Writes dist/AppleMusicRemote-vX.Y.Z.zip and dist/AppleMusicRemote-vX.Y.Z.zip.sha256 (the version comes from
app/version.py). Attach both files to a GitHub release tagged vX.Y.Z. The installed panel downloads the zip, checks it
against the .sha256 file and installs it.
"""
import argparse
import hashlib
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", help="the built Apple Music Remote.exe (see launcher/)")
    args = ap.parse_args()
    version = re.search(r'VERSION\s*=\s*"([^"]+)"', (ROOT / "app" / "version.py").read_text()).group(1)
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    out = dist / ("AppleMusicRemote-v%s.zip" % version)
    top = "AppleMusicRemote/"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for folder in ("app", "extension"):
            for p in sorted((ROOT / folder).rglob("*")):
                if p.is_file() and "__pycache__" not in p.parts and p.name != "config.json":
                    z.write(p, top + p.relative_to(ROOT).as_posix())
        for name in ("README.txt", "LICENSE"):
            z.write(ROOT / name, top + name)
        if args.exe:
            z.write(args.exe, top + "Apple Music Remote.exe")
        else:
            print("Note: no --exe given, so this update does not replace the launcher program.")
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    (dist / (out.name + ".sha256")).write_text("%s  %s\n" % (digest, out.name))
    print(out, digest)


if __name__ == "__main__":
    main()
