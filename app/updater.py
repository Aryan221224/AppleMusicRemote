"""Checks GitHub for a newer release of Apple Music Remote and installs it (used by the control panel).

Safety: only https downloads from GitHub, the download is checked against its published SHA-256, every file must sit
inside the project's own folders, python files must compile, a backup of what is replaced is kept, and the person's
own files (data\\) are never touched. Needs nothing but the Python standard library.
"""
import hashlib
import io
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import version as ver

API_URL = "https://api.github.com/repos/%s/releases/latest" % ver.REPO
ALLOWED_HOSTS = ("api.github.com", "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com",
                 "codeload.github.com")
MAX_DOWNLOAD = 60 * 1024 * 1024
MAX_UNPACKED = 150 * 1024 * 1024
# what an update may write, relative to the project folder
ALLOWED_TOP = ("app/", "extension/")
ALLOWED_FILES = ("README.txt", "LICENSE", "Apple Music Remote.exe")
ALLOWED_EXT = (".py", ".png", ".ico", ".js", ".json", ".txt", ".md", ".exe", ".html")
NEVER = ("extension/config.json",)
REQUIRED = ("app/panel.py", "app/apple_music_remote.py", "app/version.py")


class UpdateError(Exception):
    """A problem to show the user."""


def parse_version(text):
    m = re.match(r"^\s*v?(\d+(?:\.\d+){0,3})", str(text or ""))
    return tuple(int(p) for p in m.group(1).split(".")) if m else None


def newer(latest, current):
    a, b = parse_version(latest), parse_version(current)
    if a is None or b is None:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def allowed_url(url):
    p = urllib.parse.urlparse(url)
    return p.scheme == "https" and (p.hostname or "").lower() in ALLOWED_HOSTS


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl):
            raise UpdateError("Refused a download from an unexpected address.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_get(url, limit=MAX_DOWNLOAD, timeout=25):
    if not allowed_url(url):
        raise UpdateError("Refused a download from an unexpected address.")
    opener = urllib.request.build_opener(_Redirect)
    req = urllib.request.Request(url, headers={"User-Agent": "AppleMusicRemote/" + ver.VERSION,
                                               "Accept": "application/vnd.github+json, application/octet-stream"})
    try:
        with opener.open(req, timeout=timeout) as r:
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        raise UpdateError("GitHub answered with error %d." % e.code if e.code != 404 else "No release was found on GitHub yet.")
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError("Could not reach GitHub (%s). Check your internet connection." % getattr(e, "reason", e))
    if len(data) > limit:
        raise UpdateError("The download is larger than expected, so it was refused.")
    return data


def latest_release():
    """The newest published release: {version, tag, notes, page, asset, sha}."""
    try:
        j = json.loads(http_get(API_URL, limit=2_000_000).decode("utf-8"))
    except ValueError:
        raise UpdateError("GitHub sent something unexpected.")
    tag = str(j.get("tag_name") or "")
    if parse_version(tag) is None:
        raise UpdateError("The latest release has no version number.")
    asset = sha = ""
    for a in j.get("assets") or []:
        name = str(a.get("name") or "")
        url = str(a.get("browser_download_url") or "")
        if name.lower().endswith(".zip") and not asset:
            asset = url
        if name.lower().endswith(".sha256"):
            sha = url
    return {"version": ".".join(str(p) for p in parse_version(tag)), "tag": tag, "notes": str(j.get("body") or "")[:1500],
            "page": str(j.get("html_url") or ver.RELEASES_URL), "asset": asset, "sha": sha}


def check(current=None):
    current = current or ver.VERSION
    rel = latest_release()
    return {"current": current, "latest": rel["version"], "available": newer(rel["version"], current) and bool(rel["asset"]),
            "notes": rel["notes"], "page": rel["page"], "release": rel, "checked": int(time.time())}


# --------------------------------------------------------------------------- installing
def _clean_name(name):
    n = name.replace("\\", "/")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n) or ".." in n.split("/"):
        raise UpdateError("The update contains an unsafe path, so it was refused.")
    return n


def _members(z):
    """(clean path, ZipInfo) for every file, with a single wrapping folder removed."""
    infos = [i for i in z.infolist() if not i.is_dir()]
    names = [_clean_name(i.filename) for i in infos]
    if names and all("/" in n for n in names):
        tops = {n.split("/", 1)[0] for n in names}
        if len(tops) == 1 and not (tops & {"app", "extension"}):
            names = [n.split("/", 1)[1] for n in names]
    return list(zip(names, infos))


def verify_and_list(data, sha_text, current_version=None):
    if sha_text:
        want = (sha_text.strip().split() or [""])[0].lower()
        if hashlib.sha256(data).hexdigest() != want:
            raise UpdateError("The download does not match its checksum, so it was refused.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise UpdateError("The download is not a valid update file.")
    items, total = [], 0
    for name, info in _members(z):
        if name in NEVER or not (name in ALLOWED_FILES or name.startswith(ALLOWED_TOP)):
            continue  # anything else in the zip (data\, .git, docs) is simply not installed
        if name.lower().endswith(".exe") and name != "Apple Music Remote.exe":
            raise UpdateError("The update contains an unexpected program (%s), so it was refused." % name)
        if name not in ALLOWED_FILES and not name.lower().endswith(ALLOWED_EXT):
            raise UpdateError("The update contains an unexpected file type (%s), so it was refused." % name)
        total += info.file_size
        if total > MAX_UNPACKED:
            raise UpdateError("The update unpacks to more than expected, so it was refused.")
        items.append((name, z.read(info)))
    have = {n for n, _ in items}
    for need in REQUIRED:
        if need not in have:
            raise UpdateError("The update is incomplete (%s is missing)." % need)
    for name, blob in items:
        if name.endswith(".py"):
            try:
                compile(blob, name, "exec")
            except (SyntaxError, ValueError) as e:
                raise UpdateError("%s in the update is broken (%s), so nothing was changed." % (name, e))
    m = re.search(rb'VERSION\s*=\s*"([^"]+)"', dict(items)["app/version.py"])
    return items, (m.group(1).decode() if m else "")


def backup(root, backup_dir, names):
    dest = Path(backup_dir)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    for n in names:
        src = Path(root) / n
        if src.is_file():
            t = dest / n
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, t)


def write_file(path, blob):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    tmp.write_bytes(blob)
    try:
        os.replace(tmp, path)
    except OSError:  # a running program cannot be overwritten on Windows, but it can be renamed out of the way
        old = path.with_name(path.name + ".old")
        try:
            if old.exists():
                old.unlink()
            os.replace(path, old)
            os.replace(tmp, path)
        except OSError as e:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise UpdateError("Could not replace %s (%s)." % (path.name, e))


def install(root, rel, backup_dir, say=lambda t: None):
    """Download, check and install a release into `root`. Returns the new version text."""
    if not rel.get("asset"):
        raise UpdateError("This release has no download file.")
    say("Downloading version %s…" % rel["version"])
    data = http_get(rel["asset"])
    sha = ""
    if rel.get("sha"):
        sha = http_get(rel["sha"], limit=10_000).decode("utf-8", "ignore")
    say("Checking the download…")
    items, got = verify_and_list(data, sha)
    if got and parse_version(got) != parse_version(rel["version"]):
        raise UpdateError("The download says it is version %s, not %s, so it was refused." % (got, rel["version"]))
    say("Keeping a backup of the current version…")
    backup(root, backup_dir, [n for n, _ in items])
    say("Installing…")
    done = []
    try:
        for name, blob in items:
            write_file(Path(root) / name, blob)
            done.append(name)
    except UpdateError:
        for n in done:  # put the old files back
            b = Path(backup_dir) / n
            if b.is_file():
                shutil.copy2(b, Path(root) / n)
        raise
    say("Installed %d files." % len(items))
    return got or rel["version"]
