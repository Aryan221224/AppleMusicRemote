"""Tests for the control panel (app/panel.py) and the new folder layout. Runs a real copy of the app in a temp folder."""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "app"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_root():
    """A fresh copy of the project: <root>/app/*.py plus an extension folder."""
    root = Path(tempfile.mkdtemp())
    shutil.copytree(SRC, root / "app", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "extension").mkdir()
    (root / "extension" / "manifest.json").write_text("{}")
    return root


def load_panel(root):
    for n in ("apple_music_remote", "panel_under_test"):
        sys.modules.pop(n, None)
    sys.path.insert(0, str(root / "app"))
    spec = importlib.util.spec_from_file_location("panel_under_test", root / "app" / "panel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.panel = load_panel(self.root)
        self.amr = self.panel.amr
        self.port = free_port()
        self.amr.save_config_values({"pin": "123456", "port": self.port, "start_remote_with_panel": False})
        self.mgr = self.panel.Manager(free_port())
        self.addCleanup(self.cleanup)

    def cleanup(self):
        try:
            self.mgr.stop_remote()
        except Exception:
            pass
        shutil.rmtree(self.root, ignore_errors=True)


class Layout(Base):
    def test_paths_follow_the_folder_layout(self):
        self.assertEqual(self.amr.ROOT_DIR, self.root)
        self.assertEqual(self.amr.DATA_DIR, self.root / "data")
        self.assertEqual(self.amr.EXT_DIR, self.root / "extension")
        self.assertEqual(self.amr.CONFIG_PATH, self.root / "data" / "config.json")

    def test_old_files_move_into_data_once(self):
        a = self.amr
        shutil.rmtree(a.DATA_DIR)
        (self.root / "config.json").write_text('{"pin": "777777"}')
        (self.root / "history.json").write_text('{"picks": []}')
        a.migrate_data()
        self.assertFalse((self.root / "config.json").exists())
        self.assertEqual(json.loads((a.DATA_DIR / "config.json").read_text())["pin"], "777777")
        # an existing file in data/ is never overwritten
        (self.root / "config.json").write_text('{"pin": "000000"}')
        a.migrate_data()
        self.assertEqual(json.loads((a.DATA_DIR / "config.json").read_text())["pin"], "777777")
        self.assertTrue((self.root / "config.json").exists())

    def test_new_options_default_and_coerce(self):
        cfg = self.mgr.config()
        self.assertFalse(cfg["open_on_start"])
        self.assertFalse(cfg["start_remote_with_panel"])  # set false in setUp
        self.amr.save_config_values({"open_on_start": 1, "start_remote_with_panel": 0})
        cfg = self.mgr.config()
        self.assertIs(cfg["open_on_start"], True)
        self.assertIs(cfg["start_remote_with_panel"], False)

    def test_panel_window_is_never_taken_for_apple_music(self):
        t = self.panel.PANEL_TITLE
        self.assertFalse(self.amr.is_music_web_window(t, "Chrome_WidgetWin_1"))
        self.assertFalse(self.amr.is_app_window(t, "Chrome_WidgetWin_1"))
        self.assertFalse(self.amr.title_is_app(t))


class Config(Base):
    def test_validation(self):
        bad = [{"pin": "12"}, {"pin": "a b c d"}, {"port": "abc"}, {"port": 80}, {"port": 70000},
               {"country": "usa"}, {"country": "1x"}, {"open": "evil"}, {"nope": 1}]
        for b in bad:
            with self.assertRaises(self.panel.PanelError, msg=str(b)):
                self.mgr.set_config(b)
        self.assertEqual(self.mgr.config()["pin"], "123456")

    def test_panel_port_is_refused(self):
        with self.assertRaises(self.panel.PanelError):
            self.mgr.set_config({"port": self.mgr.port})

    def test_saves_and_reports_changes(self):
        changed = self.mgr.set_config({"pin": "abcd1234", "port": "9100", "country": "GB", "open": "https",
                                       "restore_focus": False, "auto_advance": 0, "open_on_start": True})
        self.assertEqual(set(changed), {"pin", "port", "country", "open", "restore_focus", "auto_advance", "open_on_start"})
        cfg = self.mgr.config()
        self.assertEqual((cfg["pin"], cfg["port"], cfg["country"], cfg["open"]), ("abcd1234", 9100, "gb", "https"))
        self.assertFalse(cfg["restore_focus"])
        self.assertEqual(self.mgr.set_config({"pin": "abcd1234"}), {})  # nothing changed

    def test_keeps_other_settings_in_the_file(self):
        self.amr.save_config_values({"uia_method": "invoke", "after_open": ["play"]})
        self.mgr.set_config({"country": "us"})
        saved = json.loads(self.amr.CONFIG_PATH.read_text())
        self.assertEqual(saved["uia_method"], "invoke")
        self.assertEqual(saved["after_open"], ["play"])

    def test_new_pin(self):
        pin = self.mgr.new_pin()
        self.assertTrue(pin.isdigit() and len(pin) == 6)
        self.assertEqual(self.mgr.config()["pin"], pin)


class Processes(Base):
    def test_start_stop_and_state(self):
        m = self.mgr
        self.assertFalse(m.state()["remote"]["running"])
        self.assertEqual(m.start_remote(), "started")
        st = m.state()
        self.assertTrue(st["remote"]["running"] and st["remote"]["own"])
        self.assertEqual(st["remote"]["port"], self.port)
        self.assertEqual(m.start_remote(), "already")
        self.assertIn("running", self.amr.LOG_PATH.read_text().lower())
        self.assertTrue(m.stop_remote())
        for _ in range(20):
            if not m.remote_up():
                break
            time.sleep(0.1)
        self.assertFalse(m.state()["remote"]["running"])

    def test_player_state_and_proxy_when_running(self):
        m = self.mgr
        self.assertIsNone(m.player_state())
        with self.assertRaises(self.panel.PanelError):
            m.remote_api("/api/open", {})
        m.start_remote()
        ps = m.player_state()
        self.assertIn(ps["mode"], ("browser", "pc"))
        self.assertIn("browser_open", ps)
        r = m.remote_api("/api/mode", {"mode": "pc"})
        self.assertEqual(r["mode"], "pc")
        self.assertEqual(m.player_state()["mode"], "pc")

    def test_restart_needed_banner(self):
        m = self.mgr
        m.start_remote()
        self.assertFalse(m.state()["remote"]["restart_needed"])
        m.set_config({"country": "gb"})
        self.assertTrue(m.state()["remote"]["restart_needed"])
        m.restart_remote()
        self.assertFalse(m.state()["remote"]["restart_needed"])
        self.assertTrue(m.state()["remote"]["running"])

    def test_panel_keeps_working_after_pin_and_port_are_saved(self):
        m = self.mgr
        m.start_remote()
        m.set_config({"pin": "999999", "port": free_port()})
        st = m.state()
        self.assertTrue(st["remote"]["running"])
        self.assertEqual((st["remote"]["port"], st["remote"]["pin"]), (self.port, "123456"))  # what is running
        self.assertEqual(st["config"]["pin"], "999999")                                       # what is saved
        self.assertTrue(st["remote"]["restart_needed"])
        self.assertIsNotNone(st["player"])
        m.restart_remote()
        st = m.state()
        self.assertTrue(st["remote"]["running"] and not st["remote"]["restart_needed"])
        self.assertEqual(st["remote"]["pin"], "999999")

    def test_replaces_a_copy_started_elsewhere(self):
        script = str(self.root / "app" / "apple_music_remote.py")
        old = subprocess.Popen([sys.executable, "-u", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: old.poll() is None and old.kill())
        for _ in range(40):
            if self.mgr.remote_up():
                break
            time.sleep(0.1)
        self.assertTrue(self.mgr.remote_up())
        self.assertFalse(self.mgr.state()["remote"]["own"])
        self.assertEqual(self.mgr.start_remote(), "started")
        old.wait(5)
        self.assertIsNotNone(old.poll())
        self.assertTrue(self.mgr.state()["remote"]["own"])

    def test_refuses_to_kill_other_programs_on_the_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", self.port))
        s.listen(1)
        self.addCleanup(s.close)
        with self.assertRaises(self.panel.PanelError) as cm:
            self.mgr.start_remote()
        self.assertIn("another program", str(cm.exception))

    def test_remote_pids_finds_only_remote_copies(self):
        p = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)", "apple_music_remote.py"])
        q = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)", "something_else.py"])
        self.addCleanup(lambda: (p.kill(), q.kill()))
        time.sleep(0.3)
        pids = self.panel.remote_pids()
        self.assertIn(p.pid, pids)
        self.assertNotIn(q.pid, pids)
        self.assertNotIn(os.getpid(), pids)
        self.assertTrue(self.panel.kill_pid(p.pid))
        p.wait(5)

    def test_close_everything(self):
        self.mgr.start_remote()
        res = self.mgr.close_everything()
        self.assertTrue(res["remote_stopped"])
        for _ in range(20):
            if not self.mgr.remote_up():
                break
            time.sleep(0.1)
        self.assertFalse(self.mgr.remote_up())

    def test_failed_start_reports_instead_of_hanging(self):
        (self.root / "app" / "apple_music_remote.py").write_text("raise SystemExit(3)\n")
        t = time.time()
        with self.assertRaises(self.panel.PanelError):
            self.mgr.start_remote()
        self.assertLess(time.time() - t, 8)
        self.assertEqual(self.mgr.state()["remote"]["busy"], "")


class Startup(Base):
    def test_command_prefers_the_exe(self):
        t, a, d = self.panel.startup_command()
        self.assertIn("panel.py", a)
        self.assertTrue(a.endswith("--background"))
        (self.root / "Apple Music Remote.exe").write_bytes(b"x")
        t, a, d = self.panel.startup_command()
        self.assertEqual(Path(t).name, "Apple Music Remote.exe")
        self.assertEqual(a, "--background")
        self.assertEqual(d, str(self.root))

    def test_link_lives_in_the_startup_folder_and_can_be_removed(self):
        old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = str(self.root / "roaming")
        self.addCleanup(lambda: os.environ.__setitem__("APPDATA", old) if old else os.environ.pop("APPDATA", None))
        link = self.panel.startup_link()
        self.assertTrue(str(link).endswith("Startup/Apple Music Remote.lnk") or str(link).endswith("Startup\\Apple Music Remote.lnk"))
        self.assertFalse(self.panel.startup_enabled())
        link.parent.mkdir(parents=True)
        link.write_bytes(b"x")
        self.assertTrue(self.panel.startup_enabled())
        self.panel.set_startup(False)
        self.assertFalse(self.panel.startup_enabled())
        self.panel.set_startup(False)  # removing twice is fine

    @unittest.skipIf(sys.platform == "win32", "needs a machine without Windows")
    def test_creating_without_windows_is_a_clear_error(self):
        old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = str(self.root / "roaming")
        self.addCleanup(lambda: os.environ.__setitem__("APPDATA", old) if old else os.environ.pop("APPDATA", None))
        with self.assertRaises(self.panel.PanelError):
            self.panel.set_startup(True)  # no PowerShell here


class Web(Base):
    def setUp(self):
        super().setUp()
        self.panel.Handler.mgr = self.mgr
        self.mgr.write_token()
        self.srv = self.panel.Server(("127.0.0.1", self.mgr.port), self.panel.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = "http://127.0.0.1:%d" % self.mgr.port

    def call(self, path, body=None, token=True, headers=None):
        h = {"Content-Type": "application/json"}
        if token is True:
            h["X-Panel"] = self.mgr.token
        elif token:
            h["X-Panel"] = token
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode() or "{}") if "json" in r.headers.get("Content-Type", "") else r.read()
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw

    def test_page_needs_no_token_but_the_api_does(self):
        code, body = self.call("/", token=False)
        self.assertEqual(code, 200)
        self.assertIn(b"Control Panel", body)
        self.assertEqual(self.call("/api/state", token=False)[0], 401)
        self.assertEqual(self.call("/api/state", token="wrong")[0], 401)
        self.assertEqual(self.call("/api/remote/stop", {}, token=False)[0], 401)
        code, st = self.call("/api/state")
        self.assertEqual(code, 200)
        self.assertFalse(st["remote"]["running"])
        self.assertEqual(st["config"]["pin"], "123456")

    def test_window_icon_is_served_without_a_token(self):
        code, body = self.call("/icon.png", token=False)
        self.assertEqual(code, 200)
        self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(self.call("/icon.png", token=False, headers={"Host": "evil.example"})[0], 403)
        self.assertIn(b'rel="icon"', self.call("/", token=False)[1])
        # a missing file is a clean 404, not a crash
        (self.root / "app" / "assets" / "icon.png").unlink()
        self.assertEqual(self.call("/icon.png", token=False)[0], 404)

    def test_other_websites_and_hostnames_are_refused(self):
        self.assertEqual(self.call("/api/state", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("/api/state", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.call("/", token=False, headers={"Host": "evil.example:%d" % self.mgr.port})[0], 403)
        self.assertEqual(self.call("/api/state", headers={"Origin": self.base})[0], 200)

    def test_actions(self):
        code, j = self.call("/api/config", {"country": "gb"})
        self.assertEqual((code, j["changed"]), (200, ["country"]))
        code, j = self.call("/api/config", {"pin": "1"})
        self.assertEqual(code, 400)
        self.assertIn("PIN", j["error"])
        self.assertEqual(self.call("/api/nothing", {})[0], 400)
        self.assertEqual(self.call("/api/player/mode", {"mode": "x"})[0], 400)
        code, j = self.call("/api/player/open", {})
        self.assertEqual(code, 400)
        self.assertIn("not running", j["error"])
        code, j = self.call("/api/remote/start", {})
        self.assertEqual((code, j["result"]), (200, "started"))
        code, st = self.call("/api/state")
        self.assertTrue(st["remote"]["running"])
        self.assertEqual(self.call("/api/player/mode", {"mode": "pc"})[1]["mode"], "pc")
        self.assertEqual(self.call("/api/tools/folder", {"which": "extension"})[0], 200)
        self.assertEqual(self.call("/api/tools/folder", {"which": "../etc"})[0], 400)
        code, j = self.call("/api/log")
        self.assertIn("running", j["log"].lower())
        self.assertEqual(self.call("/api/remote/stop", {})[0], 200)

    def test_bad_json_is_rejected(self):
        req = urllib.request.Request(self.base + "/api/config", data=b"[1,2]", headers={"X-Panel": self.mgr.token})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 400)

    def test_second_launch_asks_the_running_panel_to_show_its_window(self):
        shown = []
        self.mgr.last_window = 0
        orig = self.panel.open_window
        self.panel.open_window = lambda url: shown.append(url) or True
        self.addCleanup(setattr, self.panel, "open_window", orig)
        self.assertTrue(self.panel.ask_running_panel(self.mgr.port))
        self.assertEqual(len(shown), 1)
        self.assertIn("?t=" + self.mgr.token, shown[0])

    def test_tool_job_runs_and_reports(self):
        job = self.mgr.run_job("demo", [sys.executable, "-c", "print('hello'); print('there')"])
        for _ in range(50):
            if not job.running:
                break
            time.sleep(0.1)
        v = self.mgr.state()["job"]
        self.assertEqual((v["running"], v["code"], v["lines"]), (False, 0, ["hello", "there"]))
        job = self.mgr.run_job("bad", [sys.executable, "-c", "raise SystemExit(4)"])
        for _ in range(50):
            if not job.running:
                break
            time.sleep(0.1)
        self.assertEqual(self.mgr.job.code, 4)
        self.mgr.job = self.panel.Job("busy")
        with self.assertRaises(self.panel.PanelError):
            self.mgr.run_job("x", [sys.executable, "-c", "pass"])

    def test_page_script_is_valid_javascript(self):
        js = self.panel.PAGE.split("<script>")[1].split("</script>")[0]
        p = Path(tempfile.mkdtemp()) / "p.js"
        p.write_text(js)
        r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class Window(Base):
    def test_candidates_cover_edge_chrome_brave(self):
        env = {"ProgramFiles": r"C:\PF", "ProgramFiles(x86)": r"C:\PF86", "LocalAppData": r"C:\L"}.get
        names = [os.path.basename(p.replace("\\", "/")) for p in self.panel.window_candidates(env)]
        self.assertEqual(names[0], "msedge.exe")
        self.assertIn("chrome.exe", names)
        self.assertEqual(names[-1], "brave.exe")

    def test_show_window_is_throttled(self):
        calls = []
        orig = self.panel.open_window
        self.panel.open_window = lambda url: calls.append(url) or True
        self.addCleanup(setattr, self.panel, "open_window", orig)
        self.assertTrue(self.mgr.show_window())
        self.assertFalse(self.mgr.show_window())
        self.assertEqual(len(calls), 1)


class Launch(Base):
    def run_main(self, *args, timeout=6):
        return subprocess.Popen([sys.executable, str(self.root / "app" / "panel.py"), "--port", str(self.mgr.port), *args],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_background_launch_starts_the_remote_and_a_second_one_just_exits(self):
        self.amr.save_config_values({"start_remote_with_panel": True})
        p = self.run_main("--background")
        self.addCleanup(lambda: p.poll() is None and p.kill())
        for _ in range(80):
            if self.mgr.remote_up():
                break
            time.sleep(0.1)
        self.assertTrue(self.mgr.remote_up(), "remote did not start")
        self.assertTrue((self.root / "data" / "panel.token").exists())
        q = self.run_main("--background")
        self.assertEqual(q.wait(8), 0)
        self.assertIsNone(p.poll())  # the first panel is still running
        # stop everything the launched panel started
        token = (self.root / "data" / "panel.token").read_text()
        req = urllib.request.Request("http://127.0.0.1:%d/api/quit" % self.mgr.port, data=b"{}", headers={"X-Panel": token})
        urllib.request.urlopen(req, timeout=10).read()
        p.wait(8)
        for _ in range(30):
            if not self.mgr.remote_up():
                break
            time.sleep(0.1)
        self.assertFalse(self.mgr.remote_up())


if __name__ == "__main__":
    unittest.main()
