"""Tests for checking GitHub for a newer version and installing it safely (app/updater.py + the panel's Updates card)."""
import hashlib, io, json, shutil, sys, tempfile, threading, unittest, zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import os as _os; sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import test_panel as P

GOOD_PY = "x = 1\n"


def make_zip(version="9.9.9", extra=None, drop=(), wrap=None):
    files = {"app/panel.py": GOOD_PY, "app/apple_music_remote.py": GOOD_PY, "app/version.py": 'VERSION = "%s"\n' % version,
             "app/assets/icon.png": b"\x89PNG", "extension/background.js": "//new", "README.txt": "new readme",
             "data/config.json": "{\"pin\": \"evil\"}", "extension/config.json": "{\"token\": \"evil\"}"}
    files.update(extra or {})
    for d in drop:
        files.pop(d, None)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, c in files.items():
            z.writestr((wrap + "/" if wrap else "") + n, c)
    return buf.getvalue()


class Github(BaseHTTPRequestHandler):
    release = {}
    files = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/release":
            body = json.dumps(self.release).encode()
        elif self.path in self.files:
            body = self.files[self.path]
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


class Base(P.Base):
    def setUp(self):
        super().setUp()
        import importlib
        self.up = self.panel.updater
        self.srv = HTTPServer(("127.0.0.1", 0), Github)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown); self.addCleanup(self.srv.server_close)
        self.url = "http://127.0.0.1:%d" % self.srv.server_port
        self._saved = (self.up.API_URL, self.up.allowed_url)
        self.up.API_URL = self.url + "/release"
        self.up.allowed_url = lambda u: u.startswith("http://127.0.0.1")
        self.addCleanup(lambda: (setattr(self.up, "API_URL", self._saved[0]), setattr(self.up, "allowed_url", self._saved[1])))
        self.publish("9.9.9")

    def publish(self, version, zipdata=None, sha=True, tag=None):
        zipdata = zipdata if zipdata is not None else make_zip(version)
        Github.files = {"/a.zip": zipdata, "/a.zip.sha256": (hashlib.sha256(zipdata).hexdigest() + "  a.zip\n").encode()}
        assets = [{"name": "AppleMusicRemote.zip", "browser_download_url": self.url + "/a.zip"}]
        if sha:
            assets.append({"name": "AppleMusicRemote.zip.sha256", "browser_download_url": self.url + "/a.zip.sha256"})
        Github.release = {"tag_name": tag or "v" + version, "html_url": "https://github.com/x/y/releases/tag/v" + version,
                          "body": "Notes line one\nline two", "assets": assets}


class Versions(unittest.TestCase):
    def test_comparison(self):
        import updater
        self.assertTrue(updater.newer("1.4.0", "1.3.0")); self.assertTrue(updater.newer("v1.3.1", "1.3"))
        self.assertTrue(updater.newer("2.0", "1.9.9"))
        self.assertFalse(updater.newer("1.3.0", "1.3.0")); self.assertFalse(updater.newer("1.2.9", "1.3.0"))
        self.assertFalse(updater.newer("nightly", "1.3.0"))

    def test_only_github_over_https_is_allowed(self):
        import updater
        self.assertTrue(updater.allowed_url("https://api.github.com/repos/a/b/releases/latest"))
        self.assertTrue(updater.allowed_url("https://objects.githubusercontent.com/x"))
        for bad in ("http://github.com/x", "https://evil.example/github.com", "https://github.com.evil.example/x", "file:///c:/x"):
            self.assertFalse(updater.allowed_url(bad), bad)


class Check(Base):
    def test_newer_release_is_offered(self):
        r = self.up.check("1.3.0")
        self.assertTrue(r["available"]); self.assertEqual(r["latest"], "9.9.9")

    def test_same_or_older_is_not(self):
        self.assertFalse(self.up.check("9.9.9")["available"])
        self.assertFalse(self.up.check("10.0.0")["available"])

    def test_release_without_a_download_is_not_offered(self):
        Github.release["assets"] = []
        self.assertFalse(self.up.check("1.0.0")["available"])

    def test_no_release_yet_or_no_internet_is_a_readable_error(self):
        self.up.API_URL = self.url + "/nothing"
        with self.assertRaises(self.up.UpdateError) as c:
            self.up.check()
        self.assertIn("No release", str(c.exception))
        self.up.API_URL = "http://127.0.0.1:1/x"
        with self.assertRaises(self.up.UpdateError):
            self.up.check()

    def test_panel_keeps_the_result_and_never_raises(self):
        st = self.mgr.check_updates()
        self.assertTrue(st["available"] and st["error"] == "")
        self.up.API_URL = "http://127.0.0.1:1/x"
        st = self.mgr.check_updates()
        self.assertTrue(st["error"])
        self.assertIn("update", self.mgr.state())
        self.assertEqual(self.mgr.state()["version"], self.panel.ver.VERSION)


class Install(Base):
    def run_install(self, **kw):
        rel = self.up.latest_release()
        lines = []
        v = self.up.install(str(self.root), rel, str(self.root / "data" / "update-backup"), lines.append)
        return v, lines

    def test_installs_new_files_and_keeps_the_users_data(self):
        (self.root / "data").mkdir(exist_ok=True)
        (self.root / "data" / "config.json").write_text('{"pin": "mine"}')
        (self.root / "extension" / "config.json").write_text('{"token": "mine"}')
        old = (self.root / "extension" / "manifest.json").read_text(encoding="utf-8")
        v, lines = self.run_install()
        self.assertEqual(v, "9.9.9")
        self.assertEqual((self.root / "app" / "version.py").read_text(encoding="utf-8"), 'VERSION = "9.9.9"\n')
        self.assertEqual((self.root / "extension" / "background.js").read_text(encoding="utf-8"), "//new")
        self.assertEqual((self.root / "README.txt").read_text(encoding="utf-8"), "new readme")
        self.assertEqual(json.loads((self.root / "data" / "config.json").read_text(encoding="utf-8"))["pin"], "mine")
        self.assertEqual(json.loads((self.root / "extension" / "config.json").read_text(encoding="utf-8"))["token"], "mine")
        self.assertEqual((self.root / "extension" / "manifest.json").read_text(encoding="utf-8"), old)     # not in the zip: left alone
        self.assertTrue((self.root / "data" / "update-backup" / "app" / "panel.py").exists())   # backup of what was replaced
        self.assertTrue(any("Installed" in l for l in lines))

    def test_the_real_release_layout_installs(self):
        """What tools/make_release.py produces: one wrapping folder, exe, README.txt and an extensionless LICENSE."""
        extra = {"LICENSE": "MIT", "Apple Music Remote.exe": b"MZnew", "launcher/main.go": "ignored", "tests/t.py": "ignored"}
        self.publish("9.9.9", make_zip(extra=extra, wrap="AppleMusicRemote"))
        self.assertEqual(self.run_install()[0], "9.9.9")
        self.assertEqual((self.root / "LICENSE").read_text(encoding="utf-8"), "MIT")
        self.assertEqual((self.root / "Apple Music Remote.exe").read_bytes(), b"MZnew")
        self.assertFalse((self.root / "launcher").exists())
        self.assertFalse((self.root / "tests").exists())

    def test_a_wrapping_folder_is_fine(self):
        self.publish("9.9.9", make_zip(wrap="AppleMusicRemote-main"))
        self.assertEqual(self.run_install()[0], "9.9.9")

    def refused(self, zipdata, text, sha=True, tag=None):
        self.publish("9.9.9", zipdata, sha=sha, tag=tag)
        before = (self.root / "app" / "panel.py").read_text(encoding="utf-8")
        with self.assertRaises(self.up.UpdateError) as c:
            self.run_install()
        self.assertIn(text, str(c.exception))
        self.assertEqual((self.root / "app" / "panel.py").read_text(encoding="utf-8"), before)     # nothing changed

    def test_refuses_a_download_that_does_not_match_its_checksum(self):
        self.publish("9.9.9")
        Github.files["/a.zip"] = make_zip(extra={"app/panel.py": "x = 2\n"})
        with self.assertRaises(self.up.UpdateError) as c:
            self.run_install()
        self.assertIn("checksum", str(c.exception))

    def test_refuses_unsafe_paths_and_programs(self):
        self.refused(make_zip(extra={"../evil.py": "x"}), "unsafe path")
        self.refused(make_zip(extra={"app/../../evil.py": "x"}), "unsafe path")
        self.refused(make_zip(extra={"C:/evil.py": "x"}), "unsafe path")
        self.refused(make_zip(extra={"app/evil.exe": "MZ"}), "unexpected program")
        self.refused(make_zip(extra={"app/evil.dll": "MZ"}), "unexpected file type")

    def test_refuses_broken_incomplete_or_mislabelled_updates(self):
        self.refused(make_zip(extra={"app/panel.py": "def (:\n"}), "broken")
        self.refused(make_zip(drop=("app/version.py",)), "incomplete")
        self.refused(make_zip(version="9.9.8"), "not 9.9.9")
        self.refused(b"not a zip", "not a valid update")

    def test_a_failed_write_puts_the_old_files_back(self):
        calls = []
        real = self.up.write_file
        def flaky(path, blob):
            calls.append(path.name)
            if len(calls) == 3:
                raise self.up.UpdateError("disk full")
            real(path, blob)
        self.up.write_file = flaky
        self.addCleanup(lambda: setattr(self.up, "write_file", real))
        before = {p.name: p.read_text(encoding="utf-8") for p in (self.root / "app").glob("*.py")}
        with self.assertRaises(self.up.UpdateError):
            self.run_install()
        after = {p.name: p.read_text(encoding="utf-8") for p in (self.root / "app").glob("*.py")}
        self.assertEqual(before, after)

    def test_a_running_exe_is_renamed_out_of_the_way(self):
        exe = self.root / "Apple Music Remote.exe"
        exe.write_bytes(b"old")
        import os
        real = os.replace
        state = {"n": 0}
        def replace(a, b):
            if str(b).endswith(".exe") and state["n"] == 0:
                state["n"] += 1
                raise PermissionError("in use")
            return real(a, b)
        self.up.os.replace = replace
        self.addCleanup(lambda: setattr(self.up.os, "replace", real))
        self.up.write_file(exe, b"new")
        self.assertEqual(exe.read_bytes(), b"new")
        self.assertEqual((self.root / "Apple Music Remote.exe.old").read_bytes(), b"old")

    def test_panel_installs_then_restarts(self):
        self.mgr.relaunch = lambda: self.restarted.append(1)
        self.restarted = []
        self.mgr.check_updates()
        job = self.mgr.install_update()
        import time
        for _ in range(100):
            if not job.running: break
            time.sleep(0.05)
        self.assertEqual(job.code, 0, job.lines)
        self.assertEqual(self.restarted, [1])
        self.assertEqual((self.root / "app" / "version.py").read_text(encoding="utf-8"), 'VERSION = "9.9.9"\n')

    def test_panel_says_nothing_changed_when_the_update_is_refused(self):
        self.publish("9.9.9", make_zip(extra={"app/panel.py": "def (:\n"}))
        self.mgr.relaunch = lambda: self.fail("must not restart")
        self.mgr.check_updates()
        job = self.mgr.install_update()
        import time
        for _ in range(100):
            if not job.running: break
            time.sleep(0.05)
        self.assertEqual(job.code, 1)
        self.assertTrue(any("Nothing was changed" in l for l in job.lines))


class Routes(P.Web):
    def test_routes_need_the_token_and_links_are_fixed(self):
        for path in ("/api/update/check", "/api/update/install", "/api/open-url"):
            self.assertEqual(self.call(path, {}, token=False)[0], 401)
        self.assertEqual(self.call("/api/open-url", {"which": "http://evil.example"})[0], 400)
        code, r = self.call("/api/open-url", {"which": "repo"})
        self.assertEqual(code, 200)
        self.assertTrue(r["opened"].startswith("https://github.com/"))

    def test_page_has_the_updates_card(self):
        body = self.call("/", token=False)[1]
        self.assertIn(b'id="upd"', body)
        self.assertIn(b"Open repository", body)


if __name__ == "__main__":
    unittest.main()
