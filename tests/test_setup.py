"""Tests for the first-run setup check (app/setup_check.py), its panel routes and the new remote bits."""
import json, sys, unittest
import os as _os; sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import test_panel as P
import test_remote as T


class Checks(P.Base):
    def sc(self):
        return self.panel.sc

    def test_report_lists_everything_and_a_scannable_qr_code(self):
        r = self.mgr.setup_report()
        ids = [i["id"] for i in r["items"]]
        for need in ("python", "data", "browser", "network", "firewall", "extension", "signin", "songinfo", "helper", "startup", "phone"):
            self.assertIn(need, ids)
        for i in r["items"]:
            self.assertIn(i["status"], ("ok", "warn", "fail", "info"))
            self.assertTrue(i["title"] and i["detail"])
        self.assertTrue(r["phone"]["qr"].startswith("<svg"))
        self.assertEqual(r["phone"]["pin"], "123456")
        self.assertFalse(r["done"])

    def test_qr_code_decodes_to_the_phone_address(self):
        try:
            import cv2, numpy as np  # noqa
        except ImportError:
            self.skipTest("no QR decoder here")
        url = "http://192.168.1.23:8765"
        import re
        svg = self.sc().qr_svg(url)
        n = int(re.search(r'viewBox="0 0 (\d+)', svg).group(1)); k = 12
        img = np.full((n * k, n * k), 255, np.uint8)
        for x, y in re.findall(r"M(\d+),(\d+)h1v1h-1z", svg):
            img[int(y) * k:(int(y) + 1) * k, int(x) * k:(int(x) + 1) * k] = 0
        text, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
        self.assertEqual(text, url)

    def test_firewall_state_reads_the_rule_and_its_port(self):
        sc = self.sc()
        sc.IS_WINDOWS = True
        try:
            sc.run_quiet = lambda cmd, timeout=20: (0, "Rule Name: Apple Music Remote\nLocalPort: 8765\n")
            self.assertEqual(sc.firewall_state(8765), "ok")
            self.assertEqual(sc.firewall_state(9000), "missing")     # the port changed: the old rule no longer fits
            sc.run_quiet = lambda cmd, timeout=20: (1, "No rules match the specified criteria.")
            self.assertEqual(sc.firewall_state(8765), "missing")
            it = sc.check_firewall(8765)
            self.assertEqual((it["status"], it["fix"]["id"]), ("warn", "firewall"))
            self.assertEqual(sc.check_firewall(8765, connected=True)["status"], "ok")   # a phone got through: it is fine
        finally:
            sc.IS_WINDOWS = False

    def test_firewall_command_asks_windows_for_permission_and_limits_to_private_networks(self):
        cmd = " ".join(self.sc().firewall_commands(8765))
        self.assertIn("-Verb RunAs", cmd)
        self.assertIn("localport=8765", cmd)
        self.assertIn("profile=private,domain", cmd)
        self.assertNotIn("public", cmd.replace("profile=private,domain", ""))

    def test_extension_states(self):
        sc = self.sc(); sc.IS_WINDOWS = True
        try:
            self.assertEqual(sc.check_extension(self.mgr, None)["fix"]["id"], "start")
            self.assertEqual(sc.check_extension(self.mgr, {"browser_ready": True})["status"], "ok")
            self.assertEqual(sc.check_extension(self.mgr, {"browser_open": False})["fix"]["id"], "open")
            bad = sc.check_extension(self.mgr, {"browser_open": True, "browser_ready": False})
            self.assertEqual((bad["status"], bad["fix"]["id"]), ("fail", "ext_auto"))
            self.assertEqual(len(bad["steps"]), 3)
            self.amr.save_config_values({"browser_mode": False})        # PC-app (lossless) users do not need it
            self.assertEqual(sc.check_extension(self.mgr, None)["status"], "info")
        finally:
            sc.IS_WINDOWS = False

    def test_phone_check_follows_the_last_connection(self):
        sc = self.sc()
        self.assertEqual(sc.check_phone(None, False)["fix"]["id"], "start")
        self.assertEqual(sc.check_phone({"phone_seen_s": None}, True)["status"], "warn")
        self.assertEqual(sc.check_phone({"phone_seen_s": 5}, True)["status"], "ok")
        self.assertIn("min ago", sc.check_phone({"phone_seen_s": 600}, True)["detail"])

    def test_extension_auto_setup_saves_restarts_and_waits_for_the_helper(self):
        calls = []
        self.mgr.restart_remote = lambda: calls.append("restart")
        self.mgr.remote_api = lambda path, body=None, timeout=8: calls.append(path) or {}
        self.mgr.player_state = lambda: {"browser_ready": True}
        lines = []
        self.assertIsNot(self.mgr.ext_auto(lines.append), False)
        self.assertEqual(calls, ["restart", "/api/open"])
        self.assertTrue(self.mgr.config()["dedicated_profile"])
        self.assertTrue(any("sign in" in l.lower() for l in lines))

    def test_extension_auto_setup_undoes_itself_when_the_helper_never_connects(self):
        self.mgr.restart_remote = lambda: None
        self.mgr.remote_api = lambda *a, **k: {}
        self.mgr.player_state = lambda: {"browser_ready": False}
        self.mgr.wait_for_helper = lambda say, seconds=40: False
        self.mgr.open_brave_extensions = lambda: None
        lines = []
        self.assertIs(self.mgr.ext_auto(lines.append), False)
        self.assertFalse(self.mgr.config()["dedicated_profile"])
        self.assertTrue(any("manual" in l.lower() for l in lines))

    def test_run_func_reports_progress_and_failures(self):
        job = self.mgr.run_func("demo", lambda say: say("step one"))
        for _ in range(50):
            if not job.running: break
            import time; time.sleep(0.05)
        self.assertEqual((job.code, job.lines), (0, ["step one"]))
        def boom(say): raise RuntimeError("nope")
        job = self.mgr.run_func("demo2", boom)
        for _ in range(50):
            if not job.running: break
            import time; time.sleep(0.05)
        self.assertEqual(job.code, 1)
        self.assertIn("nope", job.lines[0])


class Routes(P.Web):
    def test_setup_needs_the_token(self):
        self.assertEqual(self.call("/api/setup", token=False)[0], 401)
        self.assertEqual(self.call("/api/setup/fix", {"id": "firewall"}, token=False)[0], 401)
        code, r = self.call("/api/setup")
        self.assertEqual(code, 200)
        self.assertIn("items", r)

    def test_unknown_fix_is_refused_and_finish_saves(self):
        self.assertEqual(self.call("/api/setup/fix", {"id": "rm -rf"})[0], 400)
        self.assertEqual(self.call("/api/setup/done", {})[0], 200)
        self.assertTrue(self.mgr.config()["setup_done"])
        self.assertTrue(self.call("/api/setup")[1]["done"])

    def test_page_has_the_setup_card(self):
        body = self.call("/", token=False)[1]
        self.assertIn(b'id="setup"', body)
        self.assertIn(b"Setup check", body)


class RemoteBits(T.Base):
    def test_brave_opens_in_its_own_profile_only_when_asked(self):
        plain = T.amr.brave_args("brave.exe", {})
        self.assertEqual(plain[-1], "--app=" + T.amr.MUSIC_WEB_URL)
        self.assertFalse(any(a.startswith("--load-extension") for a in plain))
        own = T.amr.brave_args("brave.exe", {"dedicated_profile": True})
        self.assertTrue(any(a.startswith("--user-data-dir=") and a.endswith("brave-profile") for a in own))
        self.assertTrue(any(a.startswith("--load-extension=") and a.endswith("extension") for a in own))
        self.assertEqual(own[-1], "--app=" + T.amr.MUSIC_WEB_URL)

    def test_phone_connections_are_noted_but_the_control_panel_does_not_count(self):
        self.assertIsNone(self.j("/api/mode", headers={"X-From": "panel"})[1]["phone_seen_s"])
        self.assertIsNone(self.j("/api/mode", pin="wrong")[1].get("phone_seen_s"))
        self.assertIsNone(self.j("/api/mode", headers={"X-From": "panel"})[1]["phone_seen_s"])
        code, r = self.j("/api/mode")
        self.assertEqual(code, 200)
        self.assertLessEqual(self.j("/api/mode", headers={"X-From": "panel"})[1]["phone_seen_s"], 2)


if __name__ == "__main__":
    unittest.main()
