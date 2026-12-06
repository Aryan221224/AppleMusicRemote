import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import time
import threading
import types
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

SRC = Path(__file__).resolve().parents[1] / "app" / "apple_music_remote.py"
spec = importlib.util.spec_from_file_location("amr", SRC)
amr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(amr)
import tempfile as _tf
_TMP = Path(_tf.mkdtemp())
amr.PLAYLIST_PATH = _TMP / "playlists.json"
amr.HISTORY_PATH = _TMP / "history.json"

PIN = "424242"
SONG = "https://music.apple.com/us/album/killer-queen-2011-remaster/1434899831?i=1434899925&uo=4"

ITUNES_JSON = {
    "resultCount": 6,
    "results": [
        {"wrapperType": "track", "kind": "song", "trackId": 1434899925, "trackName": "Killer Queen",
         "artistName": "Queen", "collectionName": "Greatest Hits", "trackViewUrl": SONG,
         "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/x/100x100bb.jpg"},
        {"wrapperType": "track", "kind": "song", "trackId": 2, "trackName": "No Art",
         "artistName": "A", "collectionName": "B",
         "trackViewUrl": "https://music.apple.com/us/album/x/1?i=2", "artworkUrl100": "http://insecure/x.jpg"},
        {"wrapperType": "track", "kind": "music-video", "trackId": 3, "trackName": "Video",
         "artistName": "A", "trackViewUrl": "https://music.apple.com/us/music-video/x/3"},
        {"wrapperType": "track", "kind": "song", "trackId": 4, "trackName": "Evil",
         "artistName": "A", "trackViewUrl": "https://evil.example.com/x"},
        {"wrapperType": "track", "kind": "song", "trackName": "No id",
         "artistName": "A", "trackViewUrl": "https://music.apple.com/us/album/x/1?i=9"},
        {"wrapperType": "track", "kind": "song", "trackId": 6, "trackName": "<b>Tag</b> & \"quote\"",
         "artistName": "A", "collectionName": "B", "trackViewUrl": "https://music.apple.com/us/album/x/1?i=6"},
    ],
}


class MockItunes(BaseHTTPRequestHandler):
    mode = "ok"
    last_path = None

    def do_GET(self):
        MockItunes.last_path = self.path
        if MockItunes.mode == "429":
            self.send_response(429); self.end_headers(); return
        body = json.dumps(ITUNES_JSON).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def log_message(self, *a): pass


class FakeSmtc:
    def __init__(self, result=True, raises=False, now=None, ok=True):
        self.ok = ok; self.result = result; self.raises = raises; self._now = now; self.calls = []

    def act(self, name):
        self.calls.append(name)
        if self.raises: raise RuntimeError("boom")
        return self.result

    def now(self):
        if self.raises: raise RuntimeError("boom")
        return dict(self._now) if self._now else None


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.itunes = HTTPServer(("127.0.0.1", 0), MockItunes)
        threading.Thread(target=cls.itunes.serve_forever, daemon=True).start()
        amr.ITUNES_SEARCH_URL = "http://127.0.0.1:%d/search" % cls.itunes.server_port
        amr.ITUNES_LOOKUP_URL = amr.ALBUM_CHARTS_URL = "http://127.0.0.1:1/{country}/{n}"   # album lookups: refused at once, never the real internet
        amr.GENRE_ALBUMS_URL = "http://127.0.0.1:1/{country}/{n}/{gid}"
        cls.cfg = {"pin": PIN, "port": 0, "country": "in", "open": "music", "match": "applemusic|apple"}
        amr.Handler.ctx = amr.make_ctx(cls.cfg, None)
        cls.srv = amr.Server(("127.0.0.1", 0), amr.Handler)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.itunes.shutdown()

    def setUp(self):
        amr.Handler.ctx["auth"] = amr.Auth(PIN)
        amr.Handler.ctx["smtc"] = None
        amr.Handler.ctx["player"] = amr.Player(self.cfg, None)
        self.cfg["open"] = "music"
        MockItunes.mode = "ok"
        self.calls = []
        self._orig = (amr.IS_WINDOWS, getattr(os, "startfile", None))
        self.addCleanup(self._restore)

    def _restore(self):
        amr.IS_WINDOWS = self._orig[0]
        if self._orig[1] is None:
            if hasattr(os, "startfile"): delattr(os, "startfile")
        else:
            os.startfile = self._orig[1]

    def req(self, path, body=None, pin=PIN, raw=None, method=None, headers=None):
        h = {"Content-Type": "application/json"}
        if pin is not None: h["X-PIN"] = pin
        if headers: h.update(headers)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def j(self, *a, **k):
        code, body, _ = self.req(*a, **k)
        return code, json.loads(body)

    def fake_windows(self, fail_all=False):
        amr.IS_WINDOWS = True
        def sf(target):
            self.calls.append(target)
            if fail_all: raise OSError("cannot open")
        os.startfile = sf

    def player(self):
        return amr.Handler.ctx["player"]


class TestWeb(Base):
    def test_page_has_notification_controls(self):
        html = self.req("/", pin=None)[1].decode()
        for needle in ('id="nssw"', 'id="nsqsw"', 'id="nsvsw"', "navigator.mediaSession", "MediaMetadata", "nexttrack", "previoustrack"):
            self.assertIn(needle, html)
        # Chrome only lets audio start from a real tap; pointerdown is not one, so the restart hook must use these
        self.assertIn('["click","touchend","pointerup","keydown"].forEach(function(n){document.addEventListener(n,nsStart', html)
        self.assertNotIn('addEventListener("pointerdown",nsStart', html)

    def test_page_script_is_valid_and_notification_block_works(self):
        import shutil
        import tempfile
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        html = self.req("/", pin=None)[1].decode()
        js = html.split("<script>")[1].split("</script>")[0]
        p = Path(tempfile.mkdtemp()) / "page.js"
        p.write_text(js, encoding="utf-8")
        r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([node, str(Path(__file__).with_name("notify_test.js")), str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_page_served_without_pin(self):
        code, body, hdr = self.req("/", pin=None)
        self.assertEqual(code, 200)
        self.assertIn("text/html", hdr["Content-Type"])
        self.assertIn(b"Apple Music Remote", body)
        self.assertNotIn(PIN.encode(), body)  # the PIN is never baked into the page

    def test_favicon_and_404(self):
        self.assertEqual(self.req("/favicon.ico", pin=None)[0], 204)
        self.assertEqual(self.j("/nope", pin=None)[0], 404)
        self.assertEqual(self.j("/api/nothing")[0], 404)

    def test_api_requires_pin(self):
        for p in ("/api/ping", "/api/now", "/api/search?q=queen"):
            self.assertEqual(self.j(p, pin=None)[0], 401, p)
            self.assertEqual(self.j(p, pin="000000")[0], 401, p)
        self.assertEqual(self.j("/api/next", body={}, pin=None)[0], 401)
        self.assertEqual(self.j("/api/ping")[0], 200)

    def test_lockout_after_wrong_pins(self):
        for _ in range(8):
            self.assertEqual(self.j("/api/ping", pin="bad")[0], 401)
        self.assertEqual(self.j("/api/ping", pin="bad")[0], 429)
        self.assertEqual(self.j("/api/ping")[0], 429)  # even the right PIN waits

    def test_non_ascii_pin_header_does_not_crash(self):
        code, _ = self.j("/api/ping", pin="p\u00e9\u00e9")
        self.assertEqual(code, 401)


class TestSearch(Base):
    def test_search_filters_and_shapes(self):
        code, d = self.j("/api/search?q=killer%20queen")
        self.assertEqual(code, 200)
        ids = [r["id"] for r in d["results"]]
        self.assertEqual(ids, ["1434899925", "2", "6"])  # video, evil host, missing id dropped
        self.assertTrue(d["results"][0]["art"].startswith("https://"))
        self.assertEqual(d["results"][1]["art"], "")  # insecure art dropped
        self.assertEqual(d["results"][0]["title"], "Killer Queen")
        self.assertIn("term=killer+queen", MockItunes.last_path)
        self.assertIn("country=in", MockItunes.last_path)
        self.assertIn("entity=song", MockItunes.last_path)
        with amr.CACHE_LOCK:
            self.assertEqual(amr.CACHE["1434899925"]["url"], SONG)
            self.assertEqual(amr.CACHE["1434899925"]["title"], "Killer Queen")

    def test_empty_and_long_query(self):
        self.assertEqual(self.j("/api/search?q=")[0], 400)
        self.assertEqual(self.j("/api/search")[0], 400)
        self.assertEqual(self.j("/api/search?q=" + "a" * 101)[0], 400)

    def test_rate_limit_maps_to_message(self):
        MockItunes.mode = "429"
        code, d = self.j("/api/search?q=queen")
        self.assertEqual(code, 502)
        self.assertIn("rate-limiting", d["error"])

    def test_unreachable_maps_to_message(self):
        old = amr.ITUNES_SEARCH_URL
        amr.ITUNES_SEARCH_URL = "http://127.0.0.1:1/search"
        try:
            code, d = self.j("/api/search?q=queen")
        finally:
            amr.ITUNES_SEARCH_URL = old
        self.assertEqual(code, 502)
        self.assertIn("Could not reach", d["error"])

    def test_cache_is_bounded(self):
        for i in range(700):
            amr.remember(str(10000 + i), "https://music.apple.com/us/album/x/1?i=%d" % i)
        with amr.CACHE_LOCK:
            self.assertLessEqual(len(amr.CACHE), 500)
            self.assertIn("10699", amr.CACHE)
            self.assertNotIn("10000", amr.CACHE)


class TestUrlValidation(unittest.TestCase):
    def test_valid(self):
        for u in (SONG, "https://music.apple.com/in/album/x/1?i=2",
                  "https://itunes.apple.com/us/album/x/id1?i=2&uo=4"):
            self.assertTrue(amr.valid_apple_url(u), u)

    def test_invalid(self):
        bad = [
            "", None, 5, "http://music.apple.com/us/album/x/1",
            "javascript:alert(1)//music.apple.com", "file:///C:/Windows/System32/calc.exe",
            "https://music.apple.com.evil.com/us/album/x/1",
            "https://music.apple.com@evil.com/us/album/x/1",
            "https://evil.com/?u=https://music.apple.com/x",
            "music://music.apple.com/us/album/x/1",
            "https://music.apple.com/us/album/x 1", "https://music.apple.com/us/\"x",
            "https://music.apple.com/us/<x>", "https://music.apple.com/" + "a" * 600,
            "https://music.apple.com/us/album/x\n/1", "https://music.apple.com/us/\u00e9",
            "calc.exe", "\\\\evil\\share\\x",
        ]
        for u in bad:
            self.assertFalse(amr.valid_apple_url(u), repr(u))


class TestPlay(Base):
    def fake_windows(self, fail_music=False):
        amr.IS_WINDOWS = True
        def sf(target):
            self.calls.append(target)
            if fail_music and target.startswith("music://"):
                raise OSError("no handler")
        os.startfile = sf

    def search_first(self):
        self.j("/api/search?q=queen")

    def test_play_by_id_opens_app_link(self):
        self.fake_windows(); self.search_first()
        code, d = self.j("/api/play", {"id": "1434899925"})
        self.assertEqual((code, d["via"]), (200, "music"))
        self.assertEqual(self.calls, ["music://music.apple.com/us/album/killer-queen-2011-remaster/1434899831?i=1434899925&uo=4"])

    def test_play_falls_back_to_https_when_app_link_fails(self):
        self.fake_windows(fail_music=True); self.search_first()
        code, d = self.j("/api/play", {"id": "1434899925"})
        self.assertEqual((code, d["via"]), (200, "https"))
        self.assertEqual(self.calls[-1], SONG)
        self.assertEqual(len(self.calls), 2)

    def test_https_mode(self):
        self.fake_windows(); self.search_first(); self.cfg["open"] = "https"
        code, d = self.j("/api/play", {"id": "1434899925"})
        self.assertEqual((code, d["via"]), (200, "https"))
        self.assertEqual(self.calls, [SONG])

    def test_itunes_host_always_https(self):
        self.fake_windows()
        link = "https://itunes.apple.com/us/album/x/id1?i=2"
        code, d = self.j("/api/play", {"link": link})
        self.assertEqual((code, d["via"]), (200, "https"))
        self.assertEqual(self.calls, [link])

    def test_unknown_id_and_missing_fields(self):
        self.fake_windows()
        self.assertEqual(self.j("/api/play", {"id": "999999999"})[0], 404)
        self.assertEqual(self.j("/api/play", {})[0], 400)
        self.assertEqual(self.calls, [])

    def test_evil_links_never_reach_the_os(self):
        self.fake_windows()
        for link in ("http://music.apple.com/x", "calc.exe", "https://evil.com/x",
                     "file:///C:/Windows/notepad.exe", "https://music.apple.com@evil.com/x",
                     "https://music.apple.com.evil.com/x", ["list"], 5, {"a": 1}):
            code, _ = self.j("/api/play", {"link": link})
            self.assertEqual(code, 400, link)
        self.assertEqual(self.calls, [])

    def test_pasted_valid_link(self):
        self.fake_windows()
        code, d = self.j("/api/play", {"link": "  " + SONG + "  "})
        self.assertEqual((code, d["via"]), (200, "music"))

    def test_dry_run_on_non_windows(self):
        amr.IS_WINDOWS = False
        code, d = self.j("/api/play", {"link": SONG})
        self.assertEqual((code, d["via"]), (200, "music"))

    def test_bad_bodies(self):
        self.assertEqual(self.j("/api/play", raw=b"{not json")[0], 400)
        self.assertEqual(self.j("/api/play", raw=b"[1,2]")[0], 400)
        self.assertEqual(self.j("/api/play", raw=b"x" * 5000)[0], 400)
        self.assertEqual(self.j("/api/play", raw=b"\xff\xfe")[0], 400)
        self.assertEqual(self.j("/api/next", raw=b"", method="POST")[0], 200)
        self.assertEqual(self.j("/api/play", method="POST", headers={"Content-Length": "abc"}, raw=b"{}")[0] in (400, 500), True)


class TestQueue(Base):
    def setUp(self):
        super().setUp()
        self.j("/api/search?q=queen")  # fills the song cache: ids 1434899925, 2, 6

    def order(self):
        return [x["id"] for x in self.j("/api/queue")[1]["queue"]]

    def test_requires_pin(self):
        self.assertEqual(self.j("/api/queue", pin=None)[0], 401)
        self.assertEqual(self.j("/api/queue/add", {"id": "2"}, pin=None)[0], 401)
        self.assertEqual(self.j("/api/queue/clear", {}, pin="x")[0], 401)

    def test_add_end_and_front_ordering(self):
        self.assertEqual(self.j("/api/queue/add", {"id": "1434899925"})[1], {"ok": True, "position": 1, "count": 1})
        self.assertEqual(self.j("/api/queue/add", {"id": "2"})[1], {"ok": True, "position": 2, "count": 2})
        self.assertEqual(self.j("/api/queue/add", {"id": "6", "front": True})[1], {"ok": True, "position": 1, "count": 3})
        self.assertEqual(self.order(), ["6", "1434899925", "2"])
        self.assertEqual(self.j("/api/queue/add", {"id": "2", "front": "yes"})[1]["position"], 4)  # only real true = front
        self.assertEqual(self.order(), ["6", "1434899925", "2", "2"])  # same song twice is allowed

    def test_snapshot_shape_hides_links(self):
        self.j("/api/queue/add", {"id": "1434899925"})
        code, d = self.j("/api/queue")
        self.assertEqual(code, 200)
        item = d["queue"][0]
        self.assertEqual(set(item), {"qid", "id", "title", "artist", "art"})
        self.assertEqual(item["title"], "Killer Queen")
        self.assertFalse(d["auto"])
        self.assertNotIn(b"music.apple.com", self.req("/api/queue")[1])

    def test_add_bad_ids(self):
        self.assertEqual(self.j("/api/queue/add", {"id": "999999"})[0], 404)
        self.assertEqual(self.j("/api/queue/add", {})[0], 404)
        self.assertEqual(self.j("/api/queue/add", {"id": None})[0], 404)
        self.assertEqual(self.j("/api/queue/add", {"link": SONG})[0], 404)  # queue takes searched songs only
        self.assertEqual(self.order(), [])

    def test_queue_limit(self):
        self.player().queue.limit = 2
        self.j("/api/queue/add", {"id": "2"}); self.j("/api/queue/add", {"id": "6"})
        code, d = self.j("/api/queue/add", {"id": "1434899925"})
        self.assertEqual(code, 400); self.assertIn("full", d["error"])
        self.assertEqual(self.j("/api/queue/add", {"id": "6", "front": True})[0], 400)

    def test_remove_and_clear(self):
        for i in ("2", "6", "1434899925"): self.j("/api/queue/add", {"id": i})
        qids = [x["qid"] for x in self.j("/api/queue")[1]["queue"]]
        self.assertEqual(self.j("/api/queue/remove", {"qid": qids[1]})[1], {"ok": True, "count": 2})
        self.assertEqual(self.order(), ["2", "1434899925"])
        self.assertEqual(self.j("/api/queue/remove", {"qid": qids[1]})[0], 404)  # already gone
        for bad in ("1", True, None, 1.5, [1]):
            self.assertEqual(self.j("/api/queue/remove", {"qid": bad})[0], 400, bad)
        self.assertEqual(self.j("/api/queue/remove", {})[0], 400)
        self.assertEqual(self.j("/api/queue/clear", {})[1], {"ok": True, "removed": 2})
        self.assertEqual(self.order(), [])
        self.assertEqual(self.j("/api/queue/clear", {})[1]["removed"], 0)

    def test_unknown_queue_action(self):
        self.assertEqual(self.j("/api/queue/zzz", {"qid": 1})[0], 404)

    def test_play_now_from_queue(self):
        self.fake_windows()
        for i in ("2", "6", "1434899925"): self.j("/api/queue/add", {"id": i})
        qids = [x["qid"] for x in self.j("/api/queue")[1]["queue"]]
        code, d = self.j("/api/queue/play", {"qid": qids[1]})
        self.assertEqual((code, d["via"], d["title"], d["count"]), (200, "music", "<b>Tag</b> & \"quote\"", 2))
        self.assertEqual(self.calls, ["music://music.apple.com/us/album/x/1?i=6"])
        self.assertEqual(self.order(), ["2", "1434899925"])
        self.assertEqual(self.j("/api/queue/play", {"qid": qids[1]})[0], 404)

    def test_play_failure_keeps_song_in_place(self):
        self.fake_windows(fail_all=True)
        for i in ("2", "6", "1434899925"): self.j("/api/queue/add", {"id": i})
        qids = [x["qid"] for x in self.j("/api/queue")[1]["queue"]]
        self.assertEqual(self.j("/api/queue/play", {"qid": qids[1]})[0], 500)
        self.assertEqual(self.order(), ["2", "6", "1434899925"])

    @unittest.skipIf(sys.platform == "win32", "simulates a machine without Windows; run on Linux/CI")
    def test_next_plays_queue_instead_of_skipping(self):
        self.fake_windows()
        u32 = FakeUser32(); had = hasattr(amr.ctypes, "windll"); old = getattr(amr.ctypes, "windll", None)
        amr.ctypes.windll = SimpleNamespace(user32=u32)
        self.addCleanup(lambda: setattr(amr.ctypes, "windll", old) if had else delattr(amr.ctypes, "windll"))
        for i in ("2", "6"): self.j("/api/queue/add", {"id": i})
        code, d = self.j("/api/next", {})
        self.assertEqual((code, d["via"], d["remaining"]), (200, "queue", 1))
        self.assertEqual(self.calls, ["music://music.apple.com/us/album/x/1?i=2"])
        self.assertEqual(u32.events, [])  # no media key was sent
        self.assertEqual(self.j("/api/next", {})[1]["remaining"], 0)
        self.assertEqual(self.order(), [])
        code, d = self.j("/api/next", {})  # queue empty -> normal skip
        self.assertEqual((code, d["via"]), (200, "media-key"))
        self.assertEqual([e[0] for e in u32.events], [0xB0, 0xB0])

    def test_next_failure_restores_queue(self):
        self.fake_windows(fail_all=True)
        for i in ("2", "6"): self.j("/api/queue/add", {"id": i})
        self.assertEqual(self.j("/api/next", {})[0], 500)
        self.assertEqual(self.order(), ["2", "6"])

    def test_queue_survives_search_cache_eviction(self):
        self.j("/api/queue/add", {"id": "2"})
        for i in range(600):
            amr.remember(str(50000 + i), {"url": "https://music.apple.com/us/album/x/1?i=1"})
        self.fake_windows()
        self.assertEqual(self.j("/api/next", {})[1]["via"], "queue")  # still has its own link

    def test_parallel_adds_are_all_kept(self):
        def add(): self.j("/api/queue/add", {"id": "2"})
        ts = [threading.Thread(target=add) for _ in range(30)]
        [t.start() for t in ts]; [t.join() for t in ts]
        qids = [x["qid"] for x in self.j("/api/queue")[1]["queue"]]
        self.assertEqual(len(qids), 30); self.assertEqual(len(set(qids)), 30)


class FakeNow:
    ok = True
    def __init__(self): self.info = None; self.raises = False
    def now(self):
        if self.raises: raise RuntimeError("boom")
        return self.info


class TestPlayerAuto(unittest.TestCase):
    def setUp(self):
        self.old = amr.IS_WINDOWS
        amr.IS_WINDOWS = False  # open_on_pc only logs
        self.cfg = {"open": "music", "auto_advance": True}
        self.sm = FakeNow()
        self.p = amr.Player(self.cfg, self.sm)

    def tearDown(self): amr.IS_WINDOWS = self.old

    def song(self, n): return {"id": str(n), "title": "S%d" % n, "artist": "A", "art": "",
                               "url": "https://music.apple.com/us/album/x/1?i=%d" % n}

    def info(self, title, artist="A"): return {"title": title, "artist": artist, "playing": True}

    def test_decide(self):
        t = 1000.0
        self.assertFalse(self.p.decide(None, t))
        self.assertFalse(self.p.decide({"title": ""}, t))
        self.assertFalse(self.p.decide(self.info("A"), t))         # first sighting only records it
        self.assertFalse(self.p.decide(self.info("A"), t + 2))     # same song
        self.assertTrue(self.p.decide(self.info("B"), t + 4))      # changed on its own
        self.assertFalse(self.p.decide(self.info("B"), t + 6))
        self.assertTrue(self.p.decide(self.info("B", "Other"), t + 8))  # same title, other artist counts

    def test_changes_right_after_we_open_a_song_are_ignored(self):
        self.p.decide(self.info("A"), 1000.0)
        self.p.open(self.song(1)["url"])                           # sets the quiet period
        now = amr.time.time()
        self.assertFalse(self.p.decide(self.info("B"), now + 2))   # our own change
        self.assertFalse(self.p.decide(self.info("B"), now + 4))
        self.assertFalse(self.p.decide(self.info("B"), now + amr.AUTO_GRACE + 5))  # re-learns B
        self.assertTrue(self.p.decide(self.info("C"), now + amr.AUTO_GRACE + 8))

    def test_tick_advances_queue_once_per_change(self):
        for n in (1, 2): self.p.queue.add(self.song(n))
        t0 = amr.time.time()
        seq = [("A", 0, False), ("A", 2, False), ("B", 4, True), ("B", 6, False)]
        for title, dt, expect in seq:
            self.sm.info = self.info(title)
            self.assertEqual(self.p.tick(t0 + dt), expect, (title, dt))
        self.assertEqual([x["title"] for x in self.p.queue.snapshot()], ["S2"])
        self.sm.info = self.info("B");  self.assertFalse(self.p.tick(t0 + 40))   # learns B after grace
        self.sm.info = self.info("C");  self.assertTrue(self.p.tick(t0 + 42))
        self.assertEqual(len(self.p.queue), 0)
        self.sm.info = self.info("D");  self.assertFalse(self.p.tick(t0 + 44))   # queue empty: nothing to do
        self.sm.info = self.info("E");  self.assertFalse(self.p.tick(t0 + 46))

    def test_tick_survives_media_errors_and_no_session(self):
        self.p.queue.add(self.song(1))
        self.sm.raises = True
        self.assertFalse(self.p.tick(1000.0))
        self.sm.raises = False; self.sm.info = None
        self.assertFalse(self.p.tick(1002.0))
        self.assertEqual(len(self.p.queue), 1)

    def test_open_failure_keeps_song_queued(self):
        self.p.queue.add(self.song(1))
        amr.IS_WINDOWS = True
        def boom(t): raise OSError("x")
        os.startfile = boom
        try:
            with self.assertRaises(OSError): self.p.play_next_from_queue()
        finally:
            del os.startfile
        self.assertEqual(len(self.p.queue), 1)

    def test_auto_active_and_start(self):
        self.assertTrue(self.p.auto_active)
        self.sm.ok = False
        self.assertFalse(self.p.auto_active); self.assertFalse(self.p.start())
        self.sm.ok = True; self.cfg["auto_advance"] = False
        self.assertFalse(self.p.auto_active)
        self.assertFalse(amr.Player(self.cfg, None).auto_active)

    def test_empty_queue_returns_none(self):
        self.assertIsNone(self.p.play_next_from_queue())
        self.assertIsNone(self.p.play_queue_item(5))


class FakeUser32:
    def __init__(self): self.events = []
    def keybd_event(self, vk, scan, flags, extra): self.events.append((vk, scan, flags, extra))


class TestKeys(Base):
    def setUp(self):
        super().setUp()
        self.u32 = FakeUser32()
        amr.IS_WINDOWS = True
        self._had = hasattr(amr.ctypes, "windll")
        self._old = getattr(amr.ctypes, "windll", None)
        amr.ctypes.windll = SimpleNamespace(user32=self.u32)
        self.addCleanup(self._unpatch)

    def _unpatch(self):
        if self._had: amr.ctypes.windll = self._old
        else: del amr.ctypes.windll

    @unittest.skipIf(sys.platform == "win32", "simulates a machine without Windows; run on Linux/CI")
    def test_next_sends_down_and_up(self):
        code, d = self.j("/api/next", {})
        self.assertEqual((code, d["via"]), (200, "media-key"))
        self.assertEqual(self.u32.events, [(0xB0, 0, 1, 0), (0xB0, 0, 3, 0)])

    @unittest.skipIf(sys.platform == "win32", "simulates a machine without Windows; run on Linux/CI")
    def test_each_key_code(self):
        expect = {"prev": 0xB1, "playpause": 0xB3, "mute": 0xAD}
        for action, vk in expect.items():
            self.u32.events.clear()
            self.assertEqual(self.j("/api/" + action, {})[0], 200)
            self.assertEqual(self.u32.events[0][0], vk, action)
            self.assertEqual(len(self.u32.events), 2, action)

    @unittest.skipIf(sys.platform == "win32", "simulates a machine without Windows; run on Linux/CI")
    def test_volume_presses_twice(self):
        self.assertEqual(self.j("/api/volup", {})[0], 200)
        self.assertEqual([e[0] for e in self.u32.events], [0xAF] * 4)
        self.u32.events.clear()
        self.assertEqual(self.j("/api/voldown", {})[0], 200)
        self.assertEqual([e[0] for e in self.u32.events], [0xAE] * 4)

    def test_volume_goes_through_taskbar_when_it_works_and_no_keys(self):
        sent = []
        saved = amr.send_appcommand
        amr.send_appcommand = lambda n: sent.append(n) or True
        self.addCleanup(lambda: setattr(amr, "send_appcommand", saved))
        for a in ("volup", "voldown", "mute"): self.assertEqual(self.j("/api/" + a, {})[0], 200)
        self.assertEqual(sent, ["volup", "volup", "voldown", "voldown", "mute"])
        self.assertEqual(self.u32.events, [])  # no key was pressed, so no window can swallow it

    def test_taskbar_failure_falls_back_to_keys(self):
        saved = amr.send_appcommand
        amr.send_appcommand = lambda n: False
        self.addCleanup(lambda: setattr(amr, "send_appcommand", saved))
        self.assertEqual(self.j("/api/volup", {})[0], 200)
        self.assertEqual([e[0] for e in self.u32.events], [0xAF] * 4)

    def test_appcommand_codes_and_message(self):
        calls = []
        class U:
            def __init__(s):
                s.FindWindowW = SimpleNamespace(argtypes=None, restype=None); s.SendMessageTimeoutW = SimpleNamespace(argtypes=None, restype=None)
            def __getattribute__(s, n):
                if n == "FindWindowW":
                    f = lambda c, t: 1234
                    f.argtypes = f.restype = None
                    return f
                if n == "SendMessageTimeoutW":
                    def g(h, m, w, l, fl, to, out): calls.append((h, m, l >> 16, fl, to)); return 1
                    g.argtypes = g.restype = None
                    return g
                return object.__getattribute__(s, n)
        had = hasattr(amr.ctypes, "WinDLL"); old = getattr(amr.ctypes, "WinDLL", None)
        amr.ctypes.WinDLL = lambda name: U()
        amr._APPCMD.clear()
        def undo():
            amr._APPCMD.clear()
            if had: amr.ctypes.WinDLL = old
            else: del amr.ctypes.WinDLL
        self.addCleanup(undo)
        self.assertTrue(amr.send_appcommand("volup")); self.assertTrue(amr.send_appcommand("mute"))
        self.assertEqual([(c[0], c[1], c[2]) for c in calls], [(1234, 0x319, 10), (1234, 0x319, 8)])
        self.assertEqual(amr.APPCOMMAND["voldown"], 9)

    @unittest.skipIf(sys.platform == "win32", "simulates a machine without Windows; run on Linux/CI")
    def test_prefers_apple_music_session_then_falls_back(self):
        f = FakeSmtc(result=True); amr.Handler.ctx["smtc"] = f
        code, d = self.j("/api/next", {})
        self.assertEqual(d["via"], "apple-music"); self.assertEqual(self.u32.events, [])
        f.result = False
        self.assertEqual(self.j("/api/playpause", {})[1]["via"], "media-key")
        self.assertEqual(len(self.u32.events), 2)
        self.u32.events.clear(); f.raises = True
        self.assertEqual(self.j("/api/prev", {})[1]["via"], "media-key")
        self.assertEqual(len(self.u32.events), 2)
        self.assertEqual(f.calls, ["next", "playpause", "prev"])

    def test_smtc_not_ok_uses_keys(self):
        amr.Handler.ctx["smtc"] = FakeSmtc(ok=False)
        self.assertEqual(self.j("/api/next", {})[1]["via"], "media-key")

    def test_now_endpoint(self):
        self.assertEqual(self.j("/api/now")[1], {"ok": True, "available": False})
        amr.Handler.ctx["smtc"] = FakeSmtc(now={"title": "T", "artist": "A", "album": "B", "playing": True})
        d = self.j("/api/now")[1]
        self.assertEqual((d["title"], d["artist"], d["playing"], d["active"], d["available"]), ("T", "A", True, True, True))
        amr.Handler.ctx["smtc"] = FakeSmtc(now=None)
        self.assertEqual(self.j("/api/now")[1], {"ok": True, "available": True, "active": False})
        amr.Handler.ctx["smtc"] = FakeSmtc(raises=True)
        self.assertEqual(self.j("/api/now")[1], {"ok": True, "available": False})

    def test_now_fills_in_the_album_for_the_notification(self):
        amr.Handler.ctx["smtc"] = FakeSmtc(now={"title": "T", "artist": "A", "playing": True})
        amr.Handler.ctx["player"].current = {"id": "7", "title": "T", "artist": "A", "album": "The Album", "art": "https://x/100x100bb.jpg"}
        d = self.j("/api/now")[1]
        self.assertEqual((d["album"], d["art"]), ("The Album", "https://x/100x100bb.jpg"))


# ---- the real Smtc class against a fake winrt module
class FakeSession:
    def __init__(self, aumid, title, artist, status=4, result=True):
        self.source_app_user_model_id = aumid; self.title = title; self.artist = artist
        self.status = status; self.result = result; self.calls = []

    async def try_get_media_properties_async(self):
        return SimpleNamespace(title=self.title, artist=self.artist, album_title="Album")

    def get_playback_info(self): return SimpleNamespace(playback_status=self.status)
    async def try_play_async(self): self.calls.append("play"); return self.result
    async def try_skip_next_async(self): self.calls.append("next"); return self.result
    async def try_skip_previous_async(self): self.calls.append("prev"); return self.result
    async def try_toggle_play_pause_async(self): self.calls.append("playpause"); return self.result


SESSIONS = []


class FakeManager:
    def get_sessions(self): return list(SESSIONS)


class FakeMediaManager:
    @staticmethod
    async def request_async(): return FakeManager()


def install_fake_winrt():
    names = ["winrt", "winrt.windows", "winrt.windows.media", "winrt.windows.media.control",
             "winrt.windows.foundation", "winrt.windows.foundation.collections"]
    saved = {n: sys.modules.get(n) for n in names}
    for n in names:
        sys.modules[n] = types.ModuleType(n)
    sys.modules["winrt.windows.media.control"].GlobalSystemMediaTransportControlsSessionManager = FakeMediaManager
    return saved


def remove_fake_winrt(saved):
    for n, m in saved.items():
        if m is None: sys.modules.pop(n, None)
        else: sys.modules[n] = m


class TestSmtcClass(unittest.TestCase):
    def setUp(self):
        self.old = amr.IS_WINDOWS
        amr.IS_WINDOWS = True
        self.saved = install_fake_winrt()
        self.chrome = FakeSession("chrome.exe", "Video", "Someone")
        self.apple = FakeSession("AppleInc.AppleMusicWin_nzyj5cx40ttqa!App", "Killer Queen", "Queen", status=5)
        SESSIONS[:] = [self.chrome, self.apple]
        self.s = amr.Smtc("applemusic|apple")

    def tearDown(self):
        amr.IS_WINDOWS = self.old
        remove_fake_winrt(self.saved)

    def test_targets_apple_music_not_other_players(self):
        self.assertTrue(self.s.ok)
        for name in ("next", "prev", "playpause"):
            self.assertTrue(self.s.act(name))
        self.assertEqual(self.apple.calls, ["next", "prev", "playpause"])
        self.assertEqual(self.chrome.calls, [])

    def test_now_playing(self):
        info = self.s.now()
        self.assertEqual((info["title"], info["artist"], info["album"], info["playing"]),
                         ("Killer Queen", "Queen", "Album", False))
        self.apple.status = 4
        self.assertTrue(self.s.now()["playing"])

    def test_no_apple_session(self):
        SESSIONS[:] = [self.chrome]
        self.assertFalse(self.s.act("next")); self.assertIsNone(self.s.now())
        self.assertEqual(self.chrome.calls, [])

    def test_unknown_action_and_false_result(self):
        self.assertFalse(self.s.act("explode"))
        self.apple.result = False
        self.assertFalse(self.s.act("next"))

    def test_play_targets_apple_music(self):
        self.assertTrue(self.s.play())
        self.assertEqual((self.apple.calls, self.chrome.calls), (["play"], []))
        SESSIONS[:] = [self.chrome]
        self.assertFalse(self.s.play())

    def test_list_sessions(self):
        names = [a for a, _ in self.s.list_sessions()]
        self.assertEqual(names, ["chrome.exe", "AppleInc.AppleMusicWin_nzyj5cx40ttqa!App"])

    def test_missing_packages_disable_gracefully(self):
        remove_fake_winrt(self.saved)
        for n in list(sys.modules):
            if n.startswith("winrt") or n.startswith("winsdk"): sys.modules.pop(n)
        sys.modules["winrt"] = None  # makes `import winrt...` raise ImportError
        sys.modules["winsdk"] = None
        try:
            s = amr.Smtc("apple")
            self.assertFalse(s.ok); self.assertIn("not installed", s.err)
        finally:
            sys.modules.pop("winrt", None); sys.modules.pop("winsdk", None)
            self.saved = install_fake_winrt()

    def test_not_windows(self):
        amr.IS_WINDOWS = False
        self.assertFalse(amr.Smtc("apple").ok)


class TestConfig(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.d = Path(tempfile.mkdtemp())
        self.old = amr.CONFIG_PATH
        amr.CONFIG_PATH = self.d / "config.json"

    def tearDown(self):
        amr.CONFIG_PATH = self.old

    def args(self, **kw):
        base = dict(port=None, pin=None, country=None, open=None, match=None)
        base.update(kw)
        return SimpleNamespace(**base)

    def test_first_run_creates_pin_and_saves_it(self):
        c = amr.load_config(self.args())
        self.assertRegex(c["pin"], r"^\d{6}$")
        saved = json.loads(amr.CONFIG_PATH.read_text())
        self.assertEqual(saved["pin"], c["pin"])
        self.assertEqual(amr.load_config(self.args())["pin"], c["pin"])  # stable across runs

    def test_overrides_and_sanitising(self):
        amr.CONFIG_PATH.write_text(json.dumps({"pin": "1111", "port": "9000", "country": "GB", "open": "weird"}))
        c = amr.load_config(self.args())
        self.assertEqual((c["pin"], c["port"], c["country"], c["open"]), ("1111", 9000, "gb", "music"))
        c = amr.load_config(self.args(port=1234, pin="9", country="US", open="https"))
        self.assertEqual((c["pin"], c["port"], c["country"], c["open"]), ("9", 1234, "us", "https"))

    def test_corrupt_config_falls_back(self):
        amr.CONFIG_PATH.write_text("{oops")
        c = amr.load_config(self.args())
        self.assertRegex(c["pin"], r"^\d{6}$")
        self.assertEqual(c["port"], 8765)


class TestConcurrency(Base):
    def test_many_parallel_requests(self):
        amr.IS_WINDOWS = False
        results = []
        def hit():
            results.append(self.j("/api/ping")[0])
            results.append(self.j("/api/next", {})[0])
        ts = [threading.Thread(target=hit) for _ in range(25)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(results.count(200), 50)


class PatchedWorld(unittest.TestCase):
    """Replaces the Windows-facing helpers so the 'start playback after opening' logic can be tested."""
    NAMES = ("get_foreground", "foreground_title", "set_foreground", "press_vk", "press_key", "IS_WINDOWS", "CONFIG_PATH")

    def setUp(self):
        self.saved = {n: getattr(amr, n) for n in self.NAMES}
        self.saved_sleep = amr.time.sleep
        self.saved_startfile = getattr(os, "startfile", None)
        amr.time.sleep = lambda s: None
        amr.IS_WINDOWS = True
        self.title = "Apple Music"
        self.titles = None  # optional list of successive titles
        self.pressed = []; self.focused = []; self.opened = []
        amr.get_foreground = lambda: 77
        amr.set_foreground = lambda h: self.focused.append(h) or True
        amr.press_vk = lambda k: self.pressed.append(k)
        amr.press_key = lambda k, times=1: self.pressed.append("media:" + k)
        def ft():
            if self.titles: return self.titles.pop(0) if len(self.titles) > 1 else self.titles[0]
            return self.title
        amr.foreground_title = ft
        os.startfile = lambda t: self.opened.append(t)
        self.cfg = {"open": "music", "after_open": [], "after_open_delay": 2.5, "restore_focus": True,
                    "window_title": "apple music", "auto_advance": True}

    def tearDown(self):
        for n, v in self.saved.items(): setattr(amr, n, v)
        amr.time.sleep = self.saved_sleep
        if self.saved_startfile is None:
            if hasattr(os, "startfile"): delattr(os, "startfile")
        else:
            os.startfile = self.saved_startfile


class PlaySmtc:
    ok = True
    def __init__(self, result=True, raises=False): self.result = result; self.raises = raises; self.n = 0
    def play(self):
        self.n += 1
        if self.raises: raise RuntimeError("boom")
        return self.result


class TestAfterOpen(PatchedWorld):
    def test_sends_keys_only_when_apple_music_is_in_front_then_restores(self):
        self.titles = ["My Game", "My Game", "Apple Music"]  # app takes a moment to come forward
        self.assertTrue(amr.send_after_open(self.cfg, None, ["down", "enter"], 77))
        self.assertEqual(self.pressed, ["down", "enter"])
        self.assertEqual(self.focused, [77])

    def test_never_presses_keys_into_another_window(self):
        self.title = "My Game"
        self.assertFalse(amr.send_after_open(self.cfg, None, ["enter"], 77, wait=0.05))
        self.assertEqual((self.pressed, self.focused), ([], []))

    def test_title_match_is_case_insensitive_and_partial(self):
        self.title = "Killer Queen - Apple MUSIC"
        self.assertTrue(amr.send_after_open(self.cfg, None, ["space"], 0))
        self.assertEqual((self.pressed, self.focused), (["space"], []))  # no previous window to restore

    def test_cancelled_by_a_newer_song(self):
        self.assertFalse(amr.send_after_open(self.cfg, None, ["enter"], 77, current=lambda: False))
        calls = iter([True, True, False])
        amr.send_after_open(self.cfg, None, ["down", "enter"], 77, current=lambda: next(calls))
        self.assertEqual(self.pressed, ["down"])  # stopped before the second key
        self.assertEqual(self.focused, [])

    def test_restore_focus_can_be_turned_off(self):
        self.cfg["restore_focus"] = False
        amr.send_after_open(self.cfg, None, ["enter"], 77)
        self.assertEqual((self.pressed, self.focused), (["enter"], []))

    def test_play_command_does_not_need_the_window_in_front(self):
        self.title = "My Game"
        sm = PlaySmtc()
        self.assertTrue(amr.send_after_open(self.cfg, sm, ["play"], 77))
        self.assertEqual((sm.n, self.pressed, self.focused), (1, [], [77]))

    def test_play_falls_back_to_media_key(self):
        for sm in (None, PlaySmtc(result=False), PlaySmtc(raises=True)):
            self.pressed.clear()
            amr.send_after_open(self.cfg, sm, ["play"], 0)
            self.assertEqual(self.pressed, ["media:playpause"])

    def test_no_keys_means_nothing_happens(self):
        self.assertFalse(amr.send_after_open(self.cfg, None, [], 77))
        self.assertEqual((self.pressed, self.focused), ([], []))

    def test_dry_run_outside_windows(self):
        amr.IS_WINDOWS = False
        self.title = "whatever"
        self.assertTrue(amr.send_after_open(self.cfg, None, ["enter"], 0))

    def test_helper_exceptions_do_not_escape(self):
        def boom(k): raise RuntimeError("x")
        amr.press_vk = boom
        amr.run_after_open(self.cfg, None, ["enter"], 77)  # must not raise


class TestPlayerOpenIntegration(PatchedWorld):
    def setUp(self):
        super().setUp()
        self.runs = []
        self.saved_run = amr.run_after_open
        amr.run_after_open = lambda *a, **k: self.runs.append((a, k))
        self.addCleanup(lambda: setattr(amr, "run_after_open", self.saved_run))

    def test_open_schedules_keys_with_previous_window(self):
        self.cfg["after_open"] = ["enter"]
        p = amr.Player(self.cfg, None)
        self.assertEqual(p.open(SONG), "music")
        self.assertEqual(self.opened, ["music://" + SONG[len("https://"):]])
        self.assertEqual(len(self.runs), 1)
        args, kw = self.runs[0]
        self.assertEqual((args[2], args[3]), (["enter"], 77))
        self.assertTrue(kw["current"]())

    def test_second_open_cancels_the_first(self):
        self.cfg["after_open"] = ["enter"]
        p = amr.Player(self.cfg, None)
        p.open(SONG); p.open(SONG)
        first, second = self.runs[0][1]["current"], self.runs[1][1]["current"]
        self.assertFalse(first()); self.assertTrue(second())

    def test_nothing_scheduled_without_keys_or_when_opened_in_browser(self):
        p = amr.Player(self.cfg, None); p.open(SONG)
        self.assertEqual(self.runs, [])
        self.cfg["after_open"] = ["enter"]; self.cfg["open"] = "https"
        p.open(SONG)
        self.assertEqual(self.runs, [])  # keys are for the app, never the browser
        self.assertEqual(self.opened[-1], SONG)

    def test_real_thread_runs_keys(self):
        amr.run_after_open = self.saved_run
        self.cfg["after_open"] = ["down", "enter"]
        amr.Player(self.cfg, None).open(SONG)
        for _ in range(100):
            if self.pressed == ["down", "enter"] and self.focused: break
            time.sleep(0.02) if False else threading.Event().wait(0.02)
        self.assertEqual(self.pressed, ["down", "enter"]); self.assertEqual(self.focused, [77])

    def test_queue_advance_also_gets_the_keys(self):
        self.cfg["after_open"] = ["enter"]
        p = amr.Player(self.cfg, None)
        p.queue.add({"id": "1", "title": "Q", "artist": "A", "art": "", "url": SONG})
        song, via = p.play_next_from_queue()
        self.assertEqual(via, "music"); self.assertEqual(len(self.runs), 1)


class TestAfterOpenConfig(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.old = amr.CONFIG_PATH
        amr.CONFIG_PATH = Path(tempfile.mkdtemp()) / "config.json"
        self.addCleanup(lambda: setattr(amr, "CONFIG_PATH", self.old))

    def load(self, data):
        amr.CONFIG_PATH.write_text(json.dumps(dict({"pin": "1"}, **data)))
        return amr.load_config(SimpleNamespace(port=None, pin=None, country=None, open=None, match=None))

    def test_defaults(self):
        c = self.load({})
        self.assertEqual((c["after_open"], c["after_open_delay"], c["restore_focus"], c["window_title"]),
                         ([], 2.5, True, "apple music"))

    def test_sanitising(self):
        c = self.load({"after_open": ["enter", "rm -rf", 5, "PLAY", "play", "down"], "after_open_delay": 999,
                       "restore_focus": 0, "window_title": ""})
        self.assertEqual(c["after_open"], ["enter", "play", "down"])
        self.assertEqual((c["after_open_delay"], c["restore_focus"], c["window_title"]), (15.0, False, "apple music"))
        self.assertEqual(self.load({"after_open": "enter"})["after_open"], [])
        self.assertEqual(self.load({"after_open_delay": "abc"})["after_open_delay"], 2.5)
        self.assertEqual(self.load({"after_open_delay": 0})["after_open_delay"], 0.5)


class TestSetupWizard(PatchedWorld):
    def setUp(self):
        super().setUp()
        import tempfile, builtins
        amr.CONFIG_PATH = Path(tempfile.mkdtemp()) / "config.json"
        amr.IS_WINDOWS = False  # open_on_pc only logs; foreground helpers are patched anyway
        self.saved_input = builtins.input
        self.addCleanup(lambda: setattr(builtins, "input", self.saved_input))
        self.cfg = dict(amr.DEFAULTS, pin="1", match="apple")

    def run_wizard(self, answers):
        import builtins, io, contextlib
        it = iter(answers)
        builtins.input = lambda q="": next(it)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            amr.cmd_test_open(self.cfg)
        return buf.getvalue(), list(it)

    def saved_cfg(self):
        return json.loads(amr.CONFIG_PATH.read_text()) if amr.CONFIG_PATH.exists() else None

    def test_works_by_itself(self):
        out, left = self.run_wizard(["", "y", "y"])
        self.assertEqual(self.saved_cfg()["after_open"], [])
        self.assertIn("DONE", out); self.assertEqual(left, [])
        self.assertEqual(self.pressed, [])

    def test_play_command_works(self):
        out, _ = self.run_wizard(["", "y", "n", "", "y"])
        self.assertEqual(self.saved_cfg()["after_open"], ["play"])
        self.assertEqual(self.pressed, ["media:playpause"])  # no media session here -> media key

    def test_enter_key_works(self):
        self.run_wizard(["", "y", "n", "", "n", "", "y"])
        self.assertEqual(self.saved_cfg()["after_open"], ["enter"])
        self.assertEqual(self.pressed, ["media:playpause", "enter"])

    def test_later_sequence_works(self):
        self.run_wizard(["", "y"] + ["n", ""] * 4 + ["y"])  # trials 1-4 fail, trial 5 (down, enter) works
        self.assertEqual(self.saved_cfg()["after_open"], ["down", "enter"])
        self.assertEqual(self.pressed, ["media:playpause", "enter", "space", "down", "enter"])

    def test_app_did_not_open(self):
        out, _ = self.run_wizard(["", "n"])
        self.assertIsNone(self.saved_cfg()); self.assertIn("https", out)

    def test_nothing_works_saves_nothing_and_asks_for_info(self):
        out, left = self.run_wizard(["", "y"] + ["n", ""] * 7)
        self.assertIsNone(self.saved_cfg()); self.assertIn("None of the ways worked", out)
        self.assertEqual(self.pressed, ["media:playpause", "enter", "space", "down", "enter", "tab", "enter", "tab", "tab", "enter"])

    def test_wizard_keeps_other_settings(self):
        amr.CONFIG_PATH.write_text(json.dumps({"pin": "999", "country": "gb"}))
        self.run_wizard(["", "y", "y"])
        d = self.saved_cfg(); self.assertEqual((d["pin"], d["country"], d["after_open"]), ("999", "gb", []))

    def test_eof_does_not_crash(self):
        import builtins, io, contextlib
        def eof(q=""): raise EOFError
        builtins.input = eof
        with contextlib.redirect_stdout(io.StringIO()):
            amr.cmd_test_open(self.cfg)


class FakeCtrl:
    def __init__(self, name, ctype="ButtonControl", aid="", invoke_ok=True, children=()):
        self.Name, self.ControlTypeName, self.AutomationId, self.ClassName = name, ctype, aid, "C"
        self.children = list(children); self.invoke_ok = invoke_ok; self.pressed = 0
        self.focused = 0; self.doubleclicked = 0; self.on_enter = None; self.on_dbl = None
        self.legacy = None; self.row_invoke = None
    def GetChildren(self): return self.children
    def SetFocus(self): self.focused += 1
    def DoubleClick(self, **kw):
        self.doubleclicked += 1
        if self.on_dbl: self.on_dbl()
    def GetScrollItemPattern(self):
        class P:
            def ScrollIntoView(self_): pass
        return P()
    def GetSelectionItemPattern(self):
        class P:
            def Select(self_): pass
        return P()
    def GetValuePattern(self):
        me = self
        class P:
            def SetValue(self_, v): me.value = v
        return P()
    def GetLegacyIAccessiblePattern(self):
        me = self
        class P:
            def DoDefaultAction(self_):
                if me.legacy is None: raise RuntimeError("no legacy")
                me.legacy()
        return P()
    def GetInvokePattern(self):
        me = self
        class P:
            def Invoke(self_):
                if not me.invoke_ok: raise RuntimeError("no invoke")
                me.pressed += 1
                if me.row_invoke: me.row_invoke()
        return P()


def make_fake_auto(window):
    mod = types.ModuleType("uiautomation")
    root = FakeCtrl("root", "PaneControl", children=[FakeCtrl("Other app", "WindowControl"), window] if window else [])
    mod.GetRootControl = lambda: root
    def walk(ctrl, includeTop=True, maxDepth=25):
        stack = [(ctrl, 0)]
        while stack:
            c, d = stack.pop(0)
            yield c, d
            stack = [(k, d + 1) for k in c.children] + stack
    mod.WalkControl = walk
    mod.GetCursorPos = lambda: (5, 5)
    mod.SetCursorPos = lambda x, y: None
    class Init:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    mod.UIAutomationInitializerInThread = Init
    return mod


def music_window(rows=("Somebody To Love", "Killer Queen", "Bohemian Rhapsody")):
    play_page = FakeCtrl("Play", aid="PlayButtonElement")
    transport = FakeCtrl("Play", aid="TransportControl_PlayPauseStop")
    lcd = FakeCtrl("Galliyan Ankit Tiwari", "GroupControl", aid="LCD")
    items = [FakeCtrl("Track %d %s 2 minutes, 59 seconds" % (i + 1, r), "ListItemControl") for i, r in enumerate(rows)]
    win = FakeCtrl("Apple Music", "WindowControl",
                   children=[FakeCtrl("bar", "GroupControl", children=[transport, lcd]),
                             FakeCtrl("Content", "GroupControl", children=[play_page] + items)])
    return win, play_page, transport, lcd, items


class TestUia(PatchedWorld):
    def setUp(self):
        super().setUp()
        self.saved_mod = sys.modules.get("uiautomation")
        self.addCleanup(self.restore_mod)

    def restore_mod(self):
        if self.saved_mod is None: sys.modules.pop("uiautomation", None)
        else: sys.modules["uiautomation"] = self.saved_mod

    def test_pick_play_button_ignores_player_bar(self):
        items = [("Play", "ButtonControl", "TransportControl_PlayPauseStop"), ("Shuffle", "ButtonControl", "ShuffleButtonElement"),
                 ("Play next", "ButtonControl", ""), ("Play", "TextControl", ""), ("Play", "ButtonControl", "PlayButtonElement")]
        self.assertEqual(amr.pick_play_button(items), 4)
        self.assertIsNone(amr.pick_play_button([("Play", "ButtonControl", "TransportControl_PlayPauseStop")]))
        self.assertIsNone(amr.pick_play_button([("Add to queue", "ButtonControl", ""), ("Play last", "ButtonControl", "")]))
        self.assertIsNone(amr.pick_play_button([]))

    def test_pick_track(self):
        mk = lambda *names: [(n, "ListItemControl") for n in names]
        rows = mk("Track 4 Keep Yourself Alive (Live At The Rainbow) 3 minutes, 56 seconds",
                  "Track 5 Killer Queen 2 minutes, 59 seconds", "Track 7 Bohemian Rhapsody 5 minutes, 55 seconds",
                  "Track 16 Bohemian Rhapsody (Live Aid) 2 minutes, 28 seconds", "Track 9 Hammer To Fall 41 seconds")
        self.assertEqual(amr.pick_track(rows, "Killer Queen"), 1)
        self.assertEqual(amr.pick_track(rows, "Killer Queen (2011 Remaster)"), 1)
        self.assertEqual(amr.pick_track(rows, "bohemian rhapsody"), 2)  # exact beats the live version
        self.assertEqual(amr.pick_track(rows, "Hammer To Fall"), 4)
        self.assertEqual(amr.pick_track(rows, "Keep Yourself Alive"), 0)
        self.assertIsNone(amr.pick_track(rows, "Galliyan")); self.assertIsNone(amr.pick_track(rows, ""))
        self.assertIsNone(amr.pick_track([("Killer Queen", "ButtonControl")], "Killer Queen"))

    def test_song_row_silent_invoke_needs_no_mouse_or_keys(self):
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        items[1].row_invoke = lambda: setattr(lcd, "Name", "Killer Queen Queen")
        self.assertTrue(amr.uia_press_play({}, "Killer Queen", timeout=1))
        self.assertEqual((self.pressed, items[1].focused, items[1].doubleclicked), ([], 0, 0))

    def test_song_row_silent_default_action(self):
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        for r in items: r.invoke_ok = False
        items[1].legacy = lambda: setattr(lcd, "Name", "Killer Queen Queen")
        self.assertTrue(amr.uia_press_play({}, "Killer Queen", timeout=1))
        self.assertEqual((self.pressed, items[1].doubleclicked), ([], 0))

    def test_learns_the_working_method_and_tries_it_first(self):
        import tempfile
        saved_path = amr.CONFIG_PATH
        amr.CONFIG_PATH = Path(tempfile.mkdtemp()) / "config.json"
        self.addCleanup(lambda: setattr(amr, "CONFIG_PATH", saved_path))
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        items[1].on_dbl = lambda: setattr(lcd, "Name", "Killer Queen Queen")
        cfg = {}
        self.assertTrue(amr.uia_press_play(cfg, "Killer Queen", timeout=2))
        self.assertEqual(cfg["uia_method"], "doubleclick")
        self.assertEqual(json.loads(amr.CONFIG_PATH.read_text())["uia_method"], "doubleclick")
        # second time: the remembered way goes first, so invoke/enter are not even tried
        lcd.Name = "other"; items[1].pressed = 0; items[1].focused = 0; self.pressed.clear()
        self.assertTrue(amr.uia_press_play(cfg, "Killer Queen", timeout=2))
        self.assertEqual((items[1].pressed, items[1].focused, self.pressed, items[1].doubleclicked), (0, 0, [], 2))

    def test_waits_for_the_new_page_before_falling_back_to_play_button(self):
        win, play_page, transport, lcd, items = music_window(rows=("Old Song",))  # page still shows the old song
        sys.modules["uiautomation"] = make_fake_auto(win)
        t = [0.0]; real = amr.time.time
        amr.time.time = lambda: t.__setitem__(0, t[0] + 0.5) or t[0]
        self.addCleanup(lambda: setattr(amr.time, "time", real))
        order = []
        play_page.row_invoke = lambda: order.append(t[0])
        self.assertTrue(amr.uia_press_play({}, "New Song", timeout=20, fallback_after=5.0))
        self.assertGreaterEqual(order[0], 5.0)  # not pressed straight away

    def test_new_row_is_used_not_play_button(self):
        win, play_page, transport, lcd, items = music_window(rows=("Old Song",))
        sys.modules["uiautomation"] = make_fake_auto(win)
        newrow = FakeCtrl("Track 1 New Song 2 minutes, 1 seconds", "ListItemControl")
        newrow.on_dbl = lambda: setattr(lcd, "Name", "New Song X")
        win.children[1].children.append(newrow)  # the new row is on the page next to the old one
        self.assertTrue(amr.uia_press_play({}, "New Song", timeout=3))
        self.assertEqual((newrow.doubleclicked, play_page.pressed), (1, 0))

    def test_probe_writes_dumps_without_mouse_or_keys(self):
        import tempfile, io, contextlib
        edit = FakeCtrl("Search", "EditControl", aid="TextBox"); qb = FakeCtrl("Search", aid="QueryButton")
        more = FakeCtrl("More"); row = FakeCtrl("Killer Queen Queen Greatest Hits", "ListItemControl", children=[more])
        win = FakeCtrl("Apple Music", "WindowControl", children=[edit, qb, row])
        fake = make_fake_auto(win)
        popup = FakeCtrl("", "WindowControl", children=[FakeCtrl("Play Next", "MenuItemControl")]); popup.ClassName = "PopupWindowSiteBridge"
        orig_root = fake.GetRootControl()
        orig_root.children.append(popup)
        sys.modules["uiautomation"] = fake
        outdir = Path(tempfile.mkdtemp())
        amr.__file__ = str(outdir / "apple_music_remote.py")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = amr.cmd_probe({})
        self.assertEqual(rc, 0)
        self.assertEqual(edit.value, amr.TEST_SEARCH); self.assertEqual((qb.pressed, more.pressed), (1, 1))
        self.assertEqual((self.pressed, row.doubleclicked), ([], 0))
        names = {p.name for p in outdir.iterdir()}
        self.assertTrue({"probe_1_typed.txt", "probe_2_results.txt", "probe_3_menu_popups.txt"} <= names, names)
        self.assertIn("Play Next", (outdir / "probe_3_menu_popups.txt").read_text())

    def test_title_is_app_ignores_the_remotes_own_window(self):
        self.assertTrue(amr.title_is_app("Apple Music")); self.assertTrue(amr.title_is_app("Apple Music - Killer Queen"))
        self.assertFalse(amr.title_is_app("Apple Music Remote")); self.assertFalse(amr.title_is_app("Apple Music Remote - probe"))
        self.assertFalse(amr.title_is_app("Apple Music Remote - fix autoplay")); self.assertFalse(amr.title_is_app("My Game"))

    def test_finds_the_real_window_not_the_terminal_running_the_remote(self):
        real = FakeCtrl("Apple Music", "WindowControl", children=[FakeCtrl("Play", aid="PlayButtonElement")])
        term = FakeCtrl("Apple Music Remote - probe", "WindowControl"); term.ClassName = "CASCADIA_HOSTING_WINDOW_CLASS"
        fake = make_fake_auto(real)
        fake.GetRootControl().children[:] = [term, FakeCtrl("Other", "WindowControl"), real]  # the terminal is listed first
        self.assertIs(amr.uia_find_window(fake), real)
        fake.GetRootControl().children[:] = [term]
        self.assertIsNone(amr.uia_find_window(fake))

    def test_post_double_click_sends_the_message_sequence(self):
        posted = []
        class U:
            def ScreenToClient(s, hwnd, pt):
                pt._obj.x -= 100; pt._obj.y -= 50  # window sits at (100, 50) on screen
            def PostMessageW(s, hwnd, msg, wp, lp): posted.append((hwnd, msg, wp, lp & 0xFFFF, lp >> 16))
        amr.post_double_click(U(), 7, 400, 250)
        self.assertEqual([p[1] for p in posted], [0x200, 0x201, 0x202, 0x203, 0x202])
        self.assertTrue(all(p[0] == 7 and (p[3], p[4]) == (300, 200) for p in posted))
        self.assertEqual(posted[1][2], 1)

    def test_probe_click_needs_windows(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(amr.cmd_probe_click({}), 1)

    def test_song_row_enter_starts_it(self):
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        amr.press_vk = lambda k: (self.pressed.append(k), setattr(lcd, "Name", "Killer Queen Queen \u2014 Greatest Hits"))
        self.assertTrue(amr.uia_press_play({}, "Killer Queen", timeout=1))
        self.assertEqual(self.pressed, ["enter"]); self.assertEqual(items[1].focused, 1)
        self.assertEqual((play_page.pressed, transport.pressed), (0, 0))

    def test_song_row_falls_back_to_double_click(self):
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        items[1].on_dbl = lambda: setattr(lcd, "Name", "Killer Queen Queen")
        self.assertTrue(amr.uia_press_play({}, "Killer Queen", timeout=1))
        self.assertEqual((items[1].doubleclicked, play_page.pressed), (1, 0))

    def test_row_fails_then_page_play_button(self):
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        self.assertTrue(amr.uia_press_play({}, "Killer Queen", timeout=1))  # nothing changes the LCD
        self.assertEqual((play_page.pressed, transport.pressed), (1, 0))

    def test_without_title_uses_page_play_not_player_bar(self):
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        self.assertTrue(amr.uia_press_play({}, None, timeout=1))
        self.assertEqual((play_page.pressed, transport.pressed), (1, 0))

    def test_title_not_on_page_uses_play_button(self):
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        self.assertTrue(amr.uia_press_play({}, "Not There", timeout=1, fallback_after=0))
        self.assertEqual(play_page.pressed, 1)

    def test_no_window_or_button_gives_up(self):
        sys.modules["uiautomation"] = make_fake_auto(None)
        t = [0]; real = amr.time.time
        amr.time.time = lambda: t.__setitem__(0, t[0] + 1) or t[0]
        try:
            self.assertFalse(amr.uia_press_play({}, "x", timeout=3))
        finally:
            amr.time.time = real

    def test_invoke_failure_is_false_not_crash(self):
        win = FakeCtrl("Apple Music", "WindowControl", children=[FakeCtrl("Play", aid="PlayButtonElement", invoke_ok=False)])
        sys.modules["uiautomation"] = make_fake_auto(win)
        self.assertFalse(amr.uia_press_play({}, None, timeout=1))

    def test_missing_package_is_false(self):
        sys.modules["uiautomation"] = None
        self.assertFalse(amr.uia_press_play({}, None, timeout=1))

    def test_after_open_passes_title(self):
        win, play_page, transport, lcd, items = music_window()
        sys.modules["uiautomation"] = make_fake_auto(win)
        items[1].on_dbl = lambda: setattr(lcd, "Name", "killer queen")
        self.title = "My Game"
        self.assertTrue(amr.send_after_open(self.cfg, PlaySmtc(), ["uia"], 77, title="Killer Queen"))
        self.assertEqual(items[1].doubleclicked, 1)

    def test_player_open_passes_title_to_thread(self):
        seen = {}
        amr.run_after_open = lambda *a, **k: seen.update(k)
        pl = amr.Player(dict(self.cfg, after_open=["uia"]), PlaySmtc())
        pl.open(SONG, "Killer Queen")
        import time as _t
        for _ in range(50):
            if seen: break
            _t.sleep(0.02)
        self.assertEqual(seen.get("title"), "Killer Queen")

    def test_dump_writes_file(self):
        import tempfile
        win = FakeCtrl("Apple Music", "WindowControl", children=[FakeCtrl("Play", aid="playBtn")])
        sys.modules["uiautomation"] = make_fake_auto(win)
        out = Path(tempfile.mkdtemp()) / "d.txt"
        n = amr.uia_dump(out, {})
        self.assertEqual(n, 3); self.assertIn("playBtn", out.read_text())

    def test_config_accepts_uia(self):
        args = SimpleNamespace(port=None, pin="1", country=None, open=None, match=None)
        saved = amr.CONFIG_PATH
        import tempfile
        amr.CONFIG_PATH = Path(tempfile.mkdtemp()) / "config.json"
        amr.CONFIG_PATH.write_text(json.dumps({"after_open": ["uia", "bogus"]}))
        try:
            self.assertEqual(amr.load_config(args)["after_open"], ["uia"])
        finally:
            amr.CONFIG_PATH = saved


if __name__ == "__main__":
    unittest.main(verbosity=2)


# --------------------------------------------------------------------------- browser (extension) mode
class BrowserBase(Base):
    TOKEN = "s3cret-token"

    def setUp(self):
        super().setUp()
        self.bridge = amr.WebBridge(self.TOKEN)
        self.answer = {"ok": True, "err": ""}   # what the fake extension replies to every command (None = silence)
        real_send = self.bridge.send
        def send(cmd):
            n = real_send(cmd)
            if self.answer is not None:
                self.bridge.set_result(n, dict(self.answer))
            return n
        self.bridge.send = send
        self.old_wait = amr.BROWSER_WAIT
        amr.BROWSER_WAIT = 0.3
        self.addCleanup(lambda: setattr(amr, "BROWSER_WAIT", self.old_wait))
        amr.Handler.ctx["bridge"] = self.bridge
        amr.Handler.ctx["player"] = amr.Player(self.cfg, None, self.bridge)
        self.j("/api/search?q=queen")

    def ext(self, path, body=None, token=TOKEN, method=None):
        return self.j(path, body, pin=None, headers={"X-Token": token} if token is not None else None, method=method)

    def connect(self, **kw):
        st = {"tab": True, "title": "Killer Queen", "artist": "Queen", "album": "Hits", "state": "playing", "playing": True}
        st.update(kw)
        self.assertEqual(self.ext("/api/ext/state", st)[0], 200)



class TestBrowserMode(BrowserBase):
    def test_extension_endpoints_need_the_token(self):
        for tok in (None, "", "wrong"):
            self.assertEqual(self.ext("/api/ext/poll?wait=0", token=tok)[0], 403)
            self.assertEqual(self.ext("/api/ext/state", {"tab": True}, token=tok)[0], 403)
            self.assertEqual(self.ext("/api/ext/result", {"ok": True}, token=tok)[0], 403)
        self.assertFalse(self.bridge.connected)

    def test_phone_pin_does_not_open_extension_endpoints_and_token_does_not_open_phone_ones(self):
        self.assertEqual(self.j("/api/ext/poll?wait=0")[0], 403)           # PIN is not the token
        self.assertEqual(self.ext("/api/queue")[0], 401)                    # token is not the PIN

    def test_no_token_configured_blocks_everything(self):
        amr.Handler.ctx["bridge"] = amr.WebBridge("")
        self.assertEqual(self.ext("/api/ext/poll?wait=0", token="")[0], 403)

    @unittest.skipIf(sys.platform == "win32", "simulates a machine without Windows; run on Linux/CI")
    def test_state_makes_it_connected_and_now_comes_from_the_browser(self):
        self.assertEqual(self.j("/api/now")[1], {"ok": True, "available": False})
        self.connect()
        self.assertTrue(self.bridge.connected)
        code, d = self.j("/api/now")
        self.assertEqual((code, d["title"], d["artist"], d["playing"], d["via"]), (200, "Killer Queen", "Queen", True, "browser"))

    def test_no_tab_means_not_connected(self):
        self.connect(tab=False)
        self.assertFalse(self.bridge.connected)

    def test_goes_stale_when_the_extension_stops_polling(self):
        self.connect()
        self.bridge.last_seen -= amr.WebBridge.STALE + 1
        self.assertFalse(self.bridge.connected)

    def test_poll_returns_queued_commands_once(self):
        self.bridge.send({"type": "next"})
        code, d = self.ext("/api/ext/poll?wait=0")
        self.assertEqual([c["type"] for c in d["cmds"]], ["next"])
        self.assertEqual(self.ext("/api/ext/poll?wait=0")[1]["cmds"], [])

    def test_poll_wakes_up_when_a_command_arrives(self):
        out = {}
        t = threading.Thread(target=lambda: out.update(self.ext("/api/ext/poll?wait=10")[1]))
        t.start()
        amr.time.sleep(0.3)
        self.bridge.send({"type": "playpause"})
        t.join(5)
        self.assertEqual([c["type"] for c in out["cmds"]], ["playpause"])

    def test_play_goes_to_the_browser_and_the_app_is_left_alone(self):
        self.fake_windows(); self.connect()
        code, d = self.j("/api/play", {"id": "1434899925"})
        self.assertEqual((code, d["via"]), (200, "browser"))
        self.assertEqual(self.calls, [])                                    # no music:// link, nothing came forward
        cmds = self.bridge.poll(0)
        self.assertEqual([(c["type"], c["id"]) for c in cmds], [("play", "1434899925")])

    def test_play_falls_back_to_the_app_when_no_tab_is_open(self):
        self.fake_windows(); self.connect(tab=False)
        code, d = self.j("/api/play", {"id": "1434899925"})
        self.assertEqual((code, d["via"]), (200, "music"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.bridge.poll(0), [])

    def test_pasted_link_without_an_id_still_uses_the_app(self):
        self.fake_windows(); self.connect()
        code, d = self.j("/api/play", {"link": SONG})
        self.assertEqual((code, d["via"]), (200, "music"))

    def test_transport_buttons_go_to_the_browser(self):
        self.connect()
        for action in ("next", "prev", "playpause"):
            self.assertEqual(self.j("/api/" + action, {})[1], {"ok": True, "via": "browser"})
        self.assertEqual([c["type"] for c in self.bridge.poll(0)], ["next", "prev", "playpause"])

    def test_next_prefers_the_queue_then_the_browser(self):
        self.connect()
        self.j("/api/queue/add", {"id": "2"})
        d = self.j("/api/next", {})[1]
        self.assertEqual(d["via"], "queue")
        cmds = self.bridge.poll(0)
        self.assertEqual([(c["type"], c.get("id")) for c in cmds], [("play", "2")])

    def test_result_errors_are_accepted(self):
        self.assertEqual(self.ext("/api/ext/result", {"ok": False, "err": "x" * 500, "n": 1})[0], 200)

    @unittest.skipIf(sys.platform == "win32", "simulates a machine without Windows; run on Linux/CI")
    def test_unknown_extension_path(self):
        self.assertEqual(self.ext("/api/ext/nope")[0], 404)
        self.assertEqual(self.ext("/api/ext/poll", {}, method="POST")[0], 404)

    def test_state_is_trimmed_and_typed(self):
        self.connect(title="t" * 1000, playing="yes", authorized=False)
        st = self.bridge.state
        self.assertEqual(len(st["title"]), 200)
        self.assertIs(st["playing"], True)
        self.assertIs(st["authorized"], False)

    def test_queue_advances_by_itself_when_the_song_ends(self):
        p = amr.Handler.ctx["player"]
        self.cfg["auto_advance"] = True
        self.connect()                                  # playing Killer Queen
        self.j("/api/queue/add", {"id": "2"})
        t = amr.time.time() + amr.AUTO_GRACE + 5
        self.assertFalse(p.tick(t))                     # first sighting
        self.connect(state="ended", playing=False)
        self.assertTrue(p.tick(t + 2))                  # ended after playing -> next song
        self.assertEqual([(c["type"], c.get("id")) for c in self.bridge.poll(0)], [("play", "2")])
        self.assertEqual(len(p.queue), 0)

    def test_pausing_does_not_advance(self):
        p = amr.Handler.ctx["player"]
        self.cfg["auto_advance"] = True
        self.connect(); self.j("/api/queue/add", {"id": "2"})
        t = amr.time.time() + amr.AUTO_GRACE + 5
        p.tick(t)
        self.connect(state="paused", playing=False)
        self.assertFalse(p.tick(t + 2))
        self.assertEqual(len(p.queue), 1)

    def test_change_of_song_by_itself_advances(self):
        p = amr.Handler.ctx["player"]
        self.cfg["auto_advance"] = True
        self.connect(); self.j("/api/queue/add", {"id": "2"})
        t = amr.time.time() + amr.AUTO_GRACE + 5
        p.tick(t)
        self.connect(title="Another", artist="Someone")
        self.assertTrue(p.tick(t + 2))

    def test_song_we_just_started_does_not_advance_the_queue(self):
        p = amr.Handler.ctx["player"]
        self.cfg["auto_advance"] = True
        self.connect(); self.j("/api/queue/add", {"id": "2"})
        p.tick(amr.time.time())
        self.j("/api/play", {"id": "1434899925"})
        self.connect(state="stopped", playing=False)    # old song stops while the new one loads
        self.assertFalse(p.tick(amr.time.time() + 1))
        self.assertEqual(len(p.queue), 1)

    def test_auto_active_follows_the_connection(self):
        p = amr.Handler.ctx["player"]
        self.cfg["auto_advance"] = True
        self.assertFalse(p.auto_active)
        self.connect()
        self.assertTrue(p.auto_active)
        self.assertTrue(self.j("/api/queue")[1]["auto"])


class TestBrowserConfig(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        self.old = (amr.CONFIG_PATH, amr.EXT_DIR)
        amr.CONFIG_PATH = self.tmp / "config.json"
        amr.EXT_DIR = self.tmp / "extension"
        self.addCleanup(lambda: setattr(amr, "CONFIG_PATH", self.old[0]) or setattr(amr, "EXT_DIR", self.old[1]))
        self.args = SimpleNamespace(port=None, pin="111111", country=None, open=None, match=None)

    def test_token_is_created_once_and_kept(self):
        a = amr.load_config(self.args)["ext_token"]
        self.assertGreaterEqual(len(a), 20)
        self.assertEqual(json.loads(amr.CONFIG_PATH.read_text())["ext_token"], a)
        self.assertEqual(amr.load_config(self.args)["ext_token"], a)

    def test_extension_config_is_written_only_when_the_folder_exists(self):
        cfg = amr.load_config(self.args)
        self.assertFalse(amr.write_extension_config(cfg))
        amr.EXT_DIR.mkdir()
        self.assertTrue(amr.write_extension_config(cfg))
        data = json.loads((amr.EXT_DIR / "config.json").read_text())
        self.assertEqual(data, {"port": cfg["port"], "token": cfg["ext_token"]})
        self.assertTrue(amr.write_extension_config(cfg))   # unchanged: fine

    def test_bridge_connection_log_message(self):
        logs = []
        old = amr.log
        amr.log = lambda m: logs.append(m)
        try:
            b = amr.WebBridge("t")
            b.set_state({"tab": True, "title": "x"})
            b.set_state({"tab": False})
        finally:
            amr.log = old
        self.assertEqual(len(logs), 2)
        self.assertIn("connected", logs[0]); self.assertIn("no music.apple.com tab", logs[1])


class TestBrowserModeSwitch(BrowserBase):
    """Same setup, but with browser_mode switched off: everything must use the Apple Music app."""
    def setUp(self):
        super().setUp()
        self.cfg["browser_mode"] = False
        self.addCleanup(lambda: self.cfg.pop("browser_mode", None))

    def test_play_uses_the_app_even_when_the_extension_is_connected(self):
        self.fake_windows(); self.connect()
        code, d = self.j("/api/play", {"id": "1434899925"})
        self.assertEqual((code, d["via"]), (200, "music"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.bridge.poll(0), [])

    @unittest.skipIf(sys.platform == "win32", "simulates a machine without Windows; run on Linux/CI")
    def test_transport_and_now_ignore_the_browser(self):
        self.connect()
        self.assertEqual(self.j("/api/next", {})[1]["via"], "media-key")
        self.assertEqual(self.j("/api/now")[1], {"ok": True, "available": False})
        self.assertEqual(self.bridge.poll(0), [])
        self.assertFalse(amr.Handler.ctx["player"].auto_active)

    def test_load_config_flag_and_key(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp()); old = amr.CONFIG_PATH; amr.CONFIG_PATH = tmp / "config.json"
        try:
            a = SimpleNamespace(port=None, pin="1", country=None, open=None, match=None, lossless=False)
            self.assertTrue(amr.load_config(a)["browser_mode"])
            a.lossless = True
            self.assertFalse(amr.load_config(a)["browser_mode"])
            self.assertTrue(json.loads(amr.CONFIG_PATH.read_text()).get("browser_mode", True))  # flag is not saved
            a.lossless = False
            amr.CONFIG_PATH.write_text(json.dumps({"pin": "1", "browser_mode": False}))
            self.assertFalse(amr.load_config(a)["browser_mode"])
        finally:
            amr.CONFIG_PATH = old


class FakeWorld:
    """Pretend windows on the PC: the Apple Music app window and Brave's app-style window."""
    def __init__(self, test):
        self.app = []; self.web = []; self.closed = []; self.popen = []
        self.old = (amr.find_app_windows, amr.music_web_windows, amr.close_window, amr.subprocess.Popen,
                    amr.brave_path, amr.get_foreground, amr.hide_new_window)
        amr.find_app_windows = lambda: list(self.app)
        amr.music_web_windows = lambda: list(self.web)
        amr.close_window = lambda h: self.closed.append(h) or True
        amr.subprocess.Popen = lambda cmd, **k: self.popen.append(cmd)
        amr.brave_path = lambda *a: r"C:\Brave\brave.exe"
        amr.hide_new_window = lambda *a, **k: True
        test.addCleanup(self.undo)

    def undo(self):
        (amr.find_app_windows, amr.music_web_windows, amr.close_window, amr.subprocess.Popen,
         amr.brave_path, amr.get_foreground, amr.hide_new_window) = self.old


class TestModeToggle(BrowserBase):
    def setUp(self):
        super().setUp()
        self.cfg["browser_mode"] = True
        self.addCleanup(lambda: self.cfg.pop("browser_mode", None))
        self.world = FakeWorld(self)

    def test_needs_pin_and_valid_mode(self):
        self.assertEqual(self.j("/api/mode", pin=None)[0], 401)
        self.assertEqual(self.j("/api/mode", {"mode": "pc"}, pin="x")[0], 401)
        self.assertEqual(self.j("/api/mode", {"mode": "ultra"})[0], 400)
        self.assertEqual(self.j("/api/mode", {})[0], 400)
        self.assertTrue(self.cfg["browser_mode"])

    def test_reports_state(self):
        d = self.j("/api/mode")[1]
        self.assertEqual((d["mode"], d["browser_ready"], d["browser_open"], d["pc_open"]), ("browser", False, False, False))
        self.connect(); self.world.app = [5]
        d = self.j("/api/mode")[1]
        self.assertEqual((d["browser_ready"], d["browser_open"], d["pc_open"]), (True, True, True))
        self.world.web = [8]; self.bridge.last_seen -= 99   # extension gone but the window is there
        d = self.j("/api/mode")[1]
        self.assertEqual((d["browser_ready"], d["browser_open"]), (False, True))

    def test_choosing_pc_only_selects_it_and_pauses_the_tab(self):
        self.fake_windows(); self.connect()
        d = self.j("/api/mode", {"mode": "pc"})[1]
        self.assertEqual((d["mode"], d["lossless"]), ("pc", True))
        self.assertEqual(self.calls, [])                                  # nothing is started by the toggle itself
        self.assertEqual([c["type"] for c in self.bridge.poll(0)], ["pause"])
        self.assertFalse(self.cfg["browser_mode"])
        self.assertEqual(self.j("/api/mode", {"mode": "lossless"})[1]["mode"], "pc")   # old name still works

    def test_songs_follow_the_selected_player(self):
        self.fake_windows(); self.connect()
        self.j("/api/mode", {"mode": "pc"}); self.bridge.poll(0)
        self.assertEqual(self.j("/api/play", {"id": "1434899925"})[1]["via"], "music")
        self.assertEqual(self.bridge.poll(0), [])
        self.j("/api/mode", {"mode": "browser"})
        self.assertEqual(self.j("/api/play", {"id": "1434899925"})[1]["via"], "browser")

    def test_back_to_browser_does_not_pause_anything(self):
        self.connect(); self.j("/api/mode", {"mode": "pc"}); self.bridge.poll(0)
        self.j("/api/mode", {"mode": "browser"})
        self.assertEqual(self.bridge.poll(0), [])
        self.assertTrue(self.cfg["browser_mode"])

    def test_load_config_flag_and_key(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp()); old = amr.CONFIG_PATH; amr.CONFIG_PATH = tmp / "config.json"
        try:
            a = SimpleNamespace(port=None, pin="1", country=None, open=None, match=None, lossless=False)
            self.assertTrue(amr.load_config(a)["browser_mode"])
            a.lossless = True
            self.assertFalse(amr.load_config(a)["browser_mode"])
            a.lossless = False
            amr.CONFIG_PATH.write_text(json.dumps({"pin": "1", "browser_mode": False}))
            self.assertFalse(amr.load_config(a)["browser_mode"])
        finally:
            amr.CONFIG_PATH = old

    def test_page_has_the_controls(self):
        html = self.req("/")[1].decode()
        for needle in ('id="seg"', 'data-m="browser"', 'data-m="pc"', 'id="ob"', 'id="cb"', 'id="sb"', 'id="sp"', "/api/open", "/api/close", "/api/mode"):
            self.assertIn(needle, html)
        self.assertNotIn('id="lb"', html)


class TestOpenClose(BrowserBase):
    def setUp(self):
        super().setUp()
        self.cfg["browser_mode"] = True
        self.addCleanup(lambda: self.cfg.pop("browser_mode", None))
        self.world = FakeWorld(self)
        self.fake_windows()

    def test_needs_pin(self):
        for path in ("/api/open", "/api/close"):
            self.assertEqual(self.j(path, {}, pin=None)[0], 401)
            self.assertEqual(self.j(path, {}, pin="x")[0], 401)

    def test_open_browser_starts_one_app_window(self):
        d = self.j("/api/open", {})[1]
        self.assertEqual((d["target"], d["already"]), ("browser", False))
        self.assertEqual(self.world.popen, [[r"C:\Brave\brave.exe", "--autoplay-policy=no-user-gesture-required",
                                              "--app=https://music.apple.com/"]])

    def test_tapping_open_again_while_it_loads_does_not_open_another(self):
        self.j("/api/open", {})
        d = self.j("/api/open", {})[1]
        self.assertEqual((d["already"], d.get("loading")), (True, True))
        self.j("/api/open", {})
        self.assertEqual(len(self.world.popen), 1)

    def test_open_does_nothing_when_connected_or_a_window_exists(self):
        self.connect()
        self.assertEqual(self.j("/api/open", {})[1]["already"], True)
        self.bridge.last_seen -= 99                      # extension not answering, but its window is on screen
        self.world.web = [3]
        self.assertEqual(self.j("/api/open", {})[1]["already"], True)
        self.assertEqual(self.world.popen, [])

    def test_open_works_again_after_it_was_closed(self):
        self.j("/api/open", {})
        self.assertEqual(self.j("/api/close", {})[1]["target"], "browser")   # resets the "still loading" guard
        d = self.j("/api/open", {})[1]
        self.assertFalse(d["already"])
        self.assertEqual(len(self.world.popen), 2)

    def test_stale_connection_after_the_window_was_closed_does_not_say_already_open(self):
        self.connect(); self.assertEqual(self.j("/api/open", {})[1]["already"], True)
        self.connect(tab=False)                          # extension reports: no Apple Music tab any more
        self.assertFalse(self.j("/api/open", {})[1]["already"])

    def test_default_browser_when_brave_is_missing(self):
        amr.brave_path = lambda *a: ""
        self.assertEqual(self.j("/api/open", {})[0], 200)
        self.assertEqual(self.calls, ["https://music.apple.com/"])
        self.assertEqual(self.world.popen, [])

    def test_open_failure_is_reported(self):
        self.fake_windows(fail_all=True)
        amr.brave_path = lambda *a: ""
        code, d = self.j("/api/open", {})
        self.assertEqual(code, 502); self.assertIn("Could not open", d["error"])

    def test_close_browser_asks_the_extension_to_close_it(self):
        self.connect()
        d = self.j("/api/close", {})[1]
        self.assertEqual((d["target"], d["closed"]), ("browser", True))
        self.assertEqual([c["type"] for c in self.bridge.poll(0)], ["close"])
        self.assertEqual(self.world.closed, [])

    def test_close_browser_without_the_extension_closes_only_the_app_style_window(self):
        self.world.web = [11]
        d = self.j("/api/close", {})[1]
        self.assertEqual((d["closed"], self.world.closed), (True, [11]))

    def test_close_when_nothing_is_open(self):
        self.assertEqual(self.j("/api/close", {})[1]["closed"], False)

    def test_open_and_close_the_pc_app(self):
        self.j("/api/mode", {"mode": "pc"})
        d = self.j("/api/open", {})[1]
        self.assertEqual((d["target"], d["already"]), ("pc", False))
        self.assertEqual(self.calls, ["music://"])
        self.world.app = [42]
        self.assertEqual(self.j("/api/open", {})[1]["already"], True)      # never a second copy
        self.assertEqual(self.calls, ["music://"])
        d = self.j("/api/close", {})[1]
        self.assertEqual((d["target"], d["closed"], self.world.closed), ("pc", True, [42]))
        self.assertEqual(self.world.popen, [])

    def test_pc_open_failure_is_reported(self):
        self.j("/api/mode", {"mode": "pc"})
        self.fake_windows(fail_all=True)
        self.assertEqual(self.j("/api/open", {})[0], 502)


class TestPlayErrorsReachThePhone(BrowserBase):
    def setUp(self):
        super().setUp()
        self.cfg["browser_mode"] = True
        self.addCleanup(lambda: self.cfg.pop("browser_mode", None))
        self.connect()

    def test_browser_error_text_is_shown(self):
        self.answer = {"ok": False, "err": "Brave blocked autoplay. Click once ..."}
        code, d = self.j("/api/play", {"id": "1434899925"})
        self.assertEqual(code, 502); self.assertIn("blocked autoplay", d["error"])

    def test_silent_browser_is_reported_not_ignored(self):
        self.answer = None
        code, d = self.j("/api/play", {"id": "1434899925"})
        self.assertEqual(code, 502); self.assertIn("did not answer", d["error"])

    def test_failed_queue_song_stays_in_the_queue(self):
        self.j("/api/queue/add", {"id": "2"})
        self.answer = {"ok": False, "err": "nope"}
        self.assertEqual(self.j("/api/next", {})[0], 502)
        self.assertEqual(len(amr.Handler.ctx["player"].queue), 1)

    def test_result_is_stored_by_command_number(self):
        b = amr.WebBridge("t")
        n = b.send({"type": "next"})
        self.assertIsNone(b.wait_result(n, 0.05))
        b.set_result(n, {"ok": True})
        self.assertEqual(b.wait_result(n, 0.05), {"ok": True})
        b.set_result("x", {}); b.set_result(True, {})                 # junk numbers are ignored
        for i in range(100): b.set_result(1000 + i, {"ok": True})
        self.assertLessEqual(len(b.results), 50)

    def test_extension_endpoint_stores_the_answer(self):
        self.answer = None
        out = {}
        t = threading.Thread(target=lambda: out.update(r=self.bridge.wait_result(7, 3)))
        t.start()
        self.assertEqual(self.ext("/api/ext/result", {"n": 7, "ok": False, "err": "boom"})[0], 200)
        t.join(5)
        self.assertEqual(out["r"], {"ok": False, "err": "boom"})


class TestWindowMatching(unittest.TestCase):
    def test_app_window_rules(self):
        self.assertTrue(amr.is_app_window("Apple Music", "WinUIDesktopWin32WindowClass"))
        for t, c in (("Apple Music", "Chrome_WidgetWin_1"), ("Apple Music", "CabinetWClass"),
                     ("Apple Music Remote", "ConsoleWindowClass"), ("Notepad", "Notepad")):
            self.assertFalse(amr.is_app_window(t, c), (t, c))

    def test_web_window_rules(self):
        self.assertTrue(amr.is_music_web_window("Apple Music - Web Player", "Chrome_WidgetWin_1"))
        self.assertTrue(amr.is_music_web_window("Apple Music", "Chrome_WidgetWin_1"))
        # a normal Brave window (other tabs!) is never treated as ours, so it is never closed
        self.assertFalse(amr.is_music_web_window("Apple Music - Web Player - Brave", "Chrome_WidgetWin_1"))
        self.assertFalse(amr.is_music_web_window("Apple Music", "WinUIDesktopWin32WindowClass"))

    def test_dry_run_lists_nothing(self):
        old = amr.IS_WINDOWS; amr.IS_WINDOWS = False
        try:
            self.assertEqual(amr.find_app_windows(), []); self.assertEqual(amr.music_web_windows(), [])
        finally:
            amr.IS_WINDOWS = old


class TestHideNewWindow(unittest.TestCase):
    def run_it(self, frames, prev=77, before=None, timeout=1.0):
        frames = list(frames); log = []
        def find():
            return frames.pop(0) if len(frames) > 1 else frames[0]
        r = amr.hide_new_window({1, 2} if before is None else before, prev, timeout=timeout, find=find,
                                minimize=lambda h: log.append(("min", h)),
                                restore=lambda h: log.append(("front", h)), pause=lambda s: None)
        return r, log

    def test_new_window_is_minimized_and_the_old_one_gets_the_screen_back(self):
        r, log = self.run_it([{1, 2}, {1, 2}, {1, 2, 9}])
        self.assertTrue(r)
        self.assertEqual(log[0], ("min", 9))
        self.assertEqual([x for x in log if x[0] == "front"], [("front", 77)] * 3)

    def test_existing_windows_are_left_alone(self):
        r, log = self.run_it([{1, 2, 9}], before={1, 2, 9}, timeout=0.05)
        self.assertFalse(r)
        self.assertEqual(log, [])

    def test_cannot_list_windows_does_nothing(self):
        self.assertFalse(amr.hide_new_window(None, 77))
        r, log = self.run_it([None], timeout=0.05)
        self.assertFalse(r); self.assertEqual(log, [])

    def test_no_previous_window_still_minimizes(self):
        r, log = self.run_it([{1, 2, 9}], prev=0)
        self.assertTrue(r); self.assertEqual(log, [("min", 9)])

    def test_dry_run_lists_nothing(self):
        old = amr.IS_WINDOWS; amr.IS_WINDOWS = False
        try:
            self.assertIsNone(amr.browser_windows())
        finally:
            amr.IS_WINDOWS = old


# ----------------------------------------------------------------- playlists, likes, history, home
def mk_song(n, artist="A"):
    return {"id": str(n), "title": "Song %d" % n, "artist": artist, "art": "https://x/%d/100x100bb.jpg" % n,
            "url": "https://music.apple.com/us/album/x/1?i=%d" % n}


class TestPlaylistStore(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "playlists.json"
        self.p = amr.Playlists(self.path)

    def test_liked_songs_is_always_first_and_protected(self):
        s = self.p.summaries()
        self.assertEqual((s[0]["id"], s[0]["name"], s[0]["special"]), (0, "Liked Songs", True))
        self.assertRaises(ValueError, self.p.rename, 0, "x")
        self.assertRaises(ValueError, self.p.delete, 0)
        self.assertRaises(ValueError, self.p.create, "liked songs")      # name taken

    def test_create_rename_delete_and_names(self):
        a = self.p.create("  Gym   mix ")
        self.assertEqual(a["name"], "Gym mix")
        self.assertRaises(ValueError, self.p.create, "GYM MIX")
        for bad in ("", "   ", "x" * 61, "a\x01b", None):
            self.assertRaises(ValueError, self.p.create, bad)
        b = self.p.create("Chill")
        self.assertNotEqual(a["id"], b["id"])
        self.assertRaises(ValueError, self.p.rename, b["id"], "gym mix")
        self.p.rename(b["id"], "Chill 2")
        self.p.delete(a["id"])
        self.assertEqual([x["name"] for x in self.p.summaries()], ["Liked Songs", "Chill 2"])
        self.assertRaises(KeyError, self.p.delete, a["id"])
        c = self.p.create("New")
        self.assertGreater(c["id"], b["id"])                               # ids are never reused

    def test_songs_add_remove_move(self):
        pid = self.p.create("P")["id"]
        for n in (1, 2, 3): self.assertTrue(self.p.add(pid, mk_song(n)))
        self.assertFalse(self.p.add(pid, mk_song(2)))                      # no duplicates
        ids = lambda: [x["id"] for x in self.p.get(pid)["songs"]]
        self.assertEqual(self.p.move(pid, "3", -1), 1); self.assertEqual(ids(), ["1", "3", "2"])
        self.assertEqual(self.p.move(pid, "1", -1), 0)                     # clamps at the top
        self.assertEqual(self.p.move(pid, "1", 5), 2); self.assertEqual(ids(), ["3", "2", "1"])
        self.p.remove(pid, "2"); self.assertEqual(ids(), ["3", "1"])
        self.assertRaises(KeyError, self.p.remove, pid, "2")
        self.assertRaises(KeyError, self.p.add, 999, mk_song(1))
        self.assertEqual(set(self.p.get(pid)["songs"][0]), {"id", "title", "artist", "art", "url", "album", "album_id", "artist_id"})

    def test_get_returns_a_copy(self):
        pid = self.p.create("P")["id"]; self.p.add(pid, mk_song(1))
        self.p.get(pid)["songs"].clear()
        self.assertEqual(len(self.p.get(pid)["songs"]), 1)
        self.assertIsNone(self.p.get(12345))

    def test_likes_newest_first_and_toggle(self):
        self.assertTrue(self.p.toggle_like(mk_song(1)))
        self.assertTrue(self.p.toggle_like(mk_song(2)))
        self.assertEqual(self.p.liked_ids(), ["2", "1"])
        self.assertFalse(self.p.toggle_like(mk_song(1)))
        self.assertEqual(self.p.liked_ids(), ["2"])

    def test_saved_and_loaded(self):
        pid = self.p.create("Road trip")["id"]
        self.p.add(pid, mk_song(7)); self.p.toggle_like(mk_song(9))
        q = amr.Playlists(self.path)
        self.assertEqual([x["name"] for x in q.summaries()], ["Liked Songs", "Road trip"])
        self.assertEqual(q.liked_ids(), ["9"])
        self.assertEqual(q.get(pid)["songs"][0]["id"], "7")
        self.assertEqual(amr.recall("7")["url"], mk_song(7)["url"])          # loaded songs are playable by id
        self.assertGreater(q.create("x")["id"], pid)

    def test_bad_or_evil_file(self):
        self.path.write_text("{not json")
        q = amr.Playlists(self.path)
        self.assertEqual(len(q.summaries()), 1)
        self.assertTrue((self.dir / "playlists.json.bad").exists())
        self.path.write_text(json.dumps({"playlists": [{"id": 3, "name": "X", "songs": [
            {"id": "1", "url": "https://evil.example.com/x"}, mk_song(2)]}]}))
        q = amr.Playlists(self.path)
        self.assertEqual([s["id"] for s in q.get(3)["songs"]], ["2"])       # bad links are dropped
        self.assertEqual(q.summaries()[0]["id"], 0)

    def test_limits(self):
        old = (amr.PLAYLIST_MAX, amr.PLAYLIST_SONGS)
        amr.PLAYLIST_MAX, amr.PLAYLIST_SONGS = 2, 2
        try:
            pid = self.p.create("a")["id"]; self.p.create("b")
            self.assertRaises(ValueError, self.p.create, "c")
            self.p.add(pid, mk_song(1)); self.p.add(pid, mk_song(2))
            self.assertRaises(ValueError, self.p.add, pid, mk_song(3))
        finally:
            amr.PLAYLIST_MAX, amr.PLAYLIST_SONGS = old

    def test_memory_only_store_writes_nothing(self):
        q = amr.Playlists()
        q.create("x")
        self.assertIsNone(q.path)


class TestPlaylistSession(unittest.TestCase):
    def setUp(self):
        self.old = amr.IS_WINDOWS
        amr.IS_WINDOWS = False
        self.p = amr.Player({"open": "music", "auto_advance": True}, FakeNow())
        self.opened = []
        self.failing = False
        real = self.p.open
        def op(url, title=None, song_id=None):
            if self.failing: raise amr.UserError("nope")
            self.opened.append(song_id); return "music"
        self.p.open = op
        self.pid = self.p.playlists.create("P")["id"]
        for n in (1, 2, 3, 4): self.p.playlists.add(self.pid, mk_song(n))

    def tearDown(self): amr.IS_WINDOWS = self.old

    def nexts(self, k, auto=False):
        out = []
        for _ in range(k):
            r = self.p.playlist_step(1, auto)
            out.append(r[0]["id"] if r else None)
        return out

    def test_in_order_then_stops(self):
        song, via, name = self.p.start_playlist(self.pid)
        self.assertEqual((song["id"], via, name), ("1", "music", "P"))
        self.assertEqual(self.nexts(4), ["2", "3", "4", None])
        self.assertIsNone(self.p.session)
        self.assertIsNone(self.p.playlist_step(1))

    def test_start_from_a_song_and_go_back(self):
        self.p.start_playlist(self.pid, "3")
        self.assertTrue(self.p.can_step_back())
        self.assertEqual(self.p.playlist_step(-1)[0]["id"], "2")
        self.assertEqual(self.p.playlist_step(-1)[0]["id"], "1")
        self.assertFalse(self.p.can_step_back())
        self.assertRaises(KeyError, self.p.start_playlist, self.pid, "99")
        self.assertRaises(KeyError, self.p.start_playlist, 777)
        empty = self.p.playlists.create("E")["id"]
        self.assertRaises(ValueError, self.p.start_playlist, empty)

    def test_repeat_all_and_one(self):
        self.p.set_playlist_mode(repeat="all")
        self.p.start_playlist(self.pid, "4")
        self.assertEqual(self.nexts(2), ["1", "2"])
        self.p.set_playlist_mode(repeat="one")
        self.assertEqual(self.nexts(2, auto=True), ["2", "2"])        # the song ended: play it again
        self.assertEqual(self.nexts(1, auto=False), ["3"])            # pressing next still moves on
        self.assertRaises(ValueError, self.p.set_playlist_mode, None, "sometimes")

    def test_shuffle_plays_every_song_once(self):
        self.p.set_playlist_mode(shuffle=True)
        first = self.p.start_playlist(self.pid)[0]["id"]
        rest = self.nexts(3)
        self.assertEqual(sorted([first] + rest), ["1", "2", "3", "4"])
        self.assertEqual(self.nexts(1), [None])
        self.p.start_playlist(self.pid, "2")
        self.assertEqual(self.opened[-1], "2")                           # a tapped song plays first even in shuffle

    def test_shuffle_repeat_all_does_not_play_the_same_song_twice_in_a_row(self):
        self.p.set_playlist_mode(shuffle=True, repeat="all")
        for _ in range(20):
            self.p.start_playlist(self.pid)
            last = self.nexts(3)[-1]
            self.assertNotEqual(self.nexts(1)[0], last)

    def test_turning_shuffle_on_and_off_mid_play(self):
        self.p.start_playlist(self.pid, "2")
        self.p.set_playlist_mode(shuffle=True)
        rest = self.nexts(3)
        self.assertEqual(sorted(rest), ["1", "3", "4"])               # all the others, current not repeated
        self.p.start_playlist(self.pid, "1")
        self.p.set_playlist_mode(shuffle=True)
        self.p.set_playlist_mode(shuffle=False)
        self.assertEqual(self.nexts(1), ["2"])                         # back to normal order after the current song

    def test_follows_edits_while_playing(self):
        self.p.start_playlist(self.pid, "2")
        self.p.playlists.remove(self.pid, "2")                        # the playing song is removed
        self.p.playlists.add(self.pid, mk_song(5))
        self.assertEqual(self.nexts(1), ["3"])
        self.p.playlists.remove(self.pid, "4")
        self.assertEqual(self.nexts(2), ["5", None])

    def test_deleted_playlist_ends_session(self):
        self.p.start_playlist(self.pid)
        self.p.playlists.delete(self.pid)
        self.assertIsNone(self.p.playlist_step(1))
        self.assertIsNone(self.p.session)

    def test_failed_start_keeps_position(self):
        self.p.start_playlist(self.pid)
        self.failing = True
        self.assertRaises(amr.UserError, self.p.playlist_step, 1)
        self.failing = False
        self.assertEqual(self.nexts(1), ["2"])
        self.failing = True
        before = self.p.session
        self.assertRaises(amr.UserError, self.p.start_playlist, self.pid, "4")
        self.assertIs(self.p.session, before)

    def test_status(self):
        st = self.p.playlist_status()
        self.assertEqual(st, {"shuffle": False, "repeat": "off", "playing": None})
        self.p.start_playlist(self.pid, "3")
        self.assertEqual(self.p.playlist_status()["playing"], {"pid": self.pid, "name": "P", "song": "3", "left": 1})

    def test_tick_moves_through_the_playlist_after_the_queue(self):
        self.p.start_playlist(self.pid)
        self.p.queue.add(mk_song(9))
        self.p.quiet_until = 0
        self.p.decide = lambda info, now: True
        self.p.smtc.info = {"title": "x"}
        self.assertTrue(self.p.tick())
        self.assertEqual(self.opened[-1], "9")                          # the queue goes first
        self.assertTrue(self.p.tick())
        self.assertEqual(self.opened[-1], "2")                          # then the playlist continues
        self.p.end_session()
        self.assertFalse(self.p.tick())


class TestPlaylistApi(Base):
    def setUp(self):
        super().setUp()
        self.j("/api/search?q=queen")   # ids 1434899925, 2, 6
        self.fake_windows()

    def opened_ids(self):
        return [c.split("i=")[1].split("&")[0] for c in self.calls if "i=" in c]

    def make(self, name="Mix", ids=("1434899925", "2", "6")):
        pid = self.j("/api/playlists/create", {"name": name})[1]["playlist"]["id"]
        for i in ids:
            self.assertEqual(self.j("/api/playlists/add", {"pid": pid, "id": i})[1]["added"], True)
        return pid

    def test_needs_pin(self):
        for path in ("/api/playlists", "/api/playlists/0", "/api/history", "/api/home"):
            self.assertEqual(self.j(path, pin=None)[0], 401, path)
        for path in ("/api/playlists/create", "/api/like", "/api/history/clear", "/api/playlists/play"):
            self.assertEqual(self.j(path, {}, pin="x")[0], 401, path)

    def test_list_and_detail(self):
        pid = self.make()
        d = self.j("/api/playlists")[1]
        self.assertEqual([(p["name"], p["count"]) for p in d["playlists"]], [("Liked Songs", 0), ("Mix", 3)])
        self.assertEqual(d["liked"], [])
        self.assertEqual((d["shuffle"], d["repeat"], d["playing"]), (False, "off", None))
        pl = self.j("/api/playlists/%d" % pid)[1]["playlist"]
        self.assertEqual([s["id"] for s in pl["songs"]], ["1434899925", "2", "6"])
        self.assertEqual(self.j("/api/playlists/999")[0], 404)
        self.assertEqual(self.j("/api/playlists/abc")[0], 404)

    def test_bad_requests(self):
        pid = self.make()
        self.assertEqual(self.j("/api/playlists/create", {"name": ""})[0], 400)
        self.assertEqual(self.j("/api/playlists/create", {"name": "mix"})[0], 400)
        self.assertEqual(self.j("/api/playlists/add", {"pid": "1", "id": "2"})[0], 400)
        self.assertEqual(self.j("/api/playlists/add", {"pid": True, "id": "2"})[0], 400)
        self.assertEqual(self.j("/api/playlists/add", {"pid": pid, "id": "nope"})[0], 404)
        self.assertEqual(self.j("/api/playlists/add", {"pid": pid, "id": "2"})[1]["added"], False)
        self.assertEqual(self.j("/api/playlists/add", {"pid": 999, "id": "2"})[0], 404)
        self.assertEqual(self.j("/api/playlists/whatever", {"pid": pid})[0], 404)
        self.assertEqual(self.j("/api/playlists/move", {"pid": pid, "id": "2", "delta": "up"})[0], 400)
        self.assertEqual(self.j("/api/playlists/mode", {"repeat": "x"})[0], 400)
        self.assertEqual(self.j("/api/playlists/rename", {"pid": 0, "name": "x"})[0], 400)
        self.assertEqual(self.j("/api/playlists/delete", {"pid": 0})[0], 400)

    def test_create_with_song_rename_move_remove_delete(self):
        d = self.j("/api/playlists/create", {"name": "One", "id": "6"})[1]["playlist"]
        self.assertEqual(d["count"], 1)
        self.assertEqual(self.j("/api/playlists/rename", {"pid": d["id"], "name": "Uno"})[0], 200)
        self.j("/api/playlists/add", {"pid": d["id"], "id": "2"})
        self.assertEqual(self.j("/api/playlists/move", {"pid": d["id"], "id": "2", "delta": -1})[1]["index"], 0)
        self.assertEqual(self.j("/api/playlists/remove", {"pid": d["id"], "id": "6"})[0], 200)
        pl = self.j("/api/playlists/%d" % d["id"])[1]["playlist"]
        self.assertEqual((pl["name"], [s["id"] for s in pl["songs"]]), ("Uno", ["2"]))
        self.assertEqual(self.j("/api/playlists/delete", {"pid": d["id"]})[0], 200)
        self.assertEqual(self.j("/api/playlists/%d" % d["id"])[0], 404)

    def test_play_next_prev_and_end(self):
        pid = self.make()
        d = self.j("/api/playlists/play", {"pid": pid})[1]
        self.assertEqual((d["title"], d["playing"]["song"], d["playing"]["name"]), ("Killer Queen", "1434899925", "Mix"))
        d = self.j("/api/next", {})[1]
        self.assertEqual((d["via"], d["playlist"]), ("playlist", "Mix"))
        self.assertEqual(self.j("/api/prev", {})[1]["via"], "playlist")
        self.assertEqual(self.opened_ids(), ["1434899925", "2", "1434899925"])
        self.j("/api/next", {}); self.j("/api/next", {})
        code, d = self.j("/api/next", {})                                   # past the end: plain skip
        self.assertNotEqual(d.get("via"), "playlist")                       # (the plain skip itself needs Windows)
        self.assertIsNone(self.j("/api/playlists")[1]["playing"])

    def test_play_from_song_with_shuffle_and_repeat_flags(self):
        pid = self.make()
        d = self.j("/api/playlists/play", {"pid": pid, "id": "6", "shuffle": True, "repeat": "all"})[1]
        self.assertEqual((d["shuffle"], d["repeat"], d["playing"]["song"]), (True, "all", "6"))
        d = self.j("/api/playlists/play", {"pid": pid, "shuffle": False})[1]
        self.assertEqual((d["shuffle"], d["repeat"], d["playing"]["song"]), (False, "all", "1434899925"))
        self.assertEqual(self.j("/api/playlists/play", {"pid": pid, "id": "nope"})[0], 404)

    def test_queue_beats_playlist_and_manual_play_leaves_it(self):
        pid = self.make()
        self.j("/api/playlists/play", {"pid": pid})
        self.j("/api/queue/add", {"id": "6"})
        self.assertEqual(self.j("/api/next", {})[1]["via"], "queue")
        self.assertEqual(self.j("/api/next", {})[1]["via"], "playlist")
        self.j("/api/play", {"id": "6"})
        self.assertIsNone(self.j("/api/playlists")[1]["playing"])

    def test_deleting_the_playing_playlist_stops_it(self):
        pid = self.make()
        self.j("/api/playlists/play", {"pid": pid})
        self.j("/api/playlists/delete", {"pid": pid})
        self.assertIsNone(self.j("/api/playlists")[1]["playing"])

    def test_stop_and_mode(self):
        pid = self.make()
        self.j("/api/playlists/play", {"pid": pid})
        d = self.j("/api/playlists/mode", {"shuffle": True, "repeat": "one"})[1]
        self.assertEqual((d["shuffle"], d["repeat"]), (True, "one"))
        self.assertIsNone(self.j("/api/playlists/stop", {})[1]["playing"])

    def test_empty_playlist_cannot_play(self):
        pid = self.make(ids=())
        code, d = self.j("/api/playlists/play", {"pid": pid})
        self.assertEqual(code, 400); self.assertIn("no songs", d["error"])

    def test_play_failure_reported(self):
        pid = self.make()
        self.fake_windows(fail_all=True)
        self.assertEqual(self.j("/api/playlists/play", {"pid": pid})[0], 500)  # OSError from the PC side
        self.assertIsNone(self.j("/api/playlists")[1]["playing"])

    def test_detail_makes_songs_queueable_after_restart(self):
        pid = self.make()
        with amr.CACHE_LOCK: amr.CACHE.clear()
        self.assertEqual(self.j("/api/queue/add", {"id": "2"})[0], 404)
        self.j("/api/playlists/%d" % pid)
        self.assertEqual(self.j("/api/queue/add", {"id": "2"})[0], 200)


class TestLikeApi(BrowserBase):
    def test_like_by_id_and_now_playing(self):
        self.assertEqual(self.j("/api/like", {})[0], 404)                 # nothing played yet
        d = self.j("/api/like", {"id": "2"})[1]
        self.assertEqual((d["liked"], d["id"]), (True, "2"))
        self.assertEqual(self.j("/api/playlists")[1]["liked"], ["2"])
        self.assertEqual(self.j("/api/like", {"id": "2"})[1]["liked"], False)
        self.assertEqual(self.j("/api/like", {"id": "zzz"})[0], 404)
        self.cfg["browser_mode"] = True
        self.addCleanup(lambda: self.cfg.pop("browser_mode", None))
        self.connect()
        self.j("/api/play", {"id": "1434899925"})
        now = self.j("/api/now")[1]
        self.assertEqual((now["id"], now["liked"]), ("1434899925", False))
        self.assertTrue(now["art"].startswith("https://"))
        self.assertEqual(self.j("/api/like", {})[1]["id"], "1434899925")    # no id = the song now playing
        self.assertTrue(self.j("/api/now")[1]["liked"])
        self.connect(title="Something Else")
        self.assertNotIn("id", self.j("/api/now")[1])                       # changed elsewhere: unknown song

    def test_song_that_autoplays_gets_artwork_and_a_like_id(self):
        """Apple Music moved on to the next song by itself: we did not start it, so the phone used to show no picture."""
        self.cfg["browser_mode"] = True
        self.addCleanup(lambda: self.cfg.pop("browser_mode", None))
        with amr.CACHE_LOCK:
            amr.SONG_LOOKUPS.clear(); amr.SONG_PENDING.clear()
        self.connect(title="Killer Queen", artist="Queen")        # never started from the phone
        self.j("/api/now")                                           # first look starts the search
        for _ in range(50):
            d = self.j("/api/now")[1]
            if d.get("art", "").startswith("https://is1-ssl"):
                break
            time.sleep(0.05)
        self.assertEqual((d["id"], d["liked"]), ("1434899925", False))
        self.assertTrue(d["art"].startswith("https://is1-ssl.mzstatic.com"))
        self.connect(title="Nothing Like This", artist="Nobody")   # not found: no picture, no id, no crash
        for _ in range(3):
            d = self.j("/api/now")[1]
            time.sleep(0.1)
        self.assertNotIn("id", d)

    def test_artwork_reported_by_the_browser_is_used_and_checked(self):
        self.connect(title="Obscure Tune", artist="Nobody", art="https://is1-ssl.mzstatic.com/image/thumb/Music/a/100x100bb.jpg")
        self.assertEqual(self.j("/api/now")[1]["art"], "https://is1-ssl.mzstatic.com/image/thumb/Music/a/100x100bb.jpg")
        for bad in ("http://x.com/a.jpg", "https://x.com/a\".jpg", "https://x.com/a.jpg)", "javascript:alert(1)", "https://x" + "a" * 500 + "/x"):
            self.connect(title="Obscure Tune", artist="Nobody", art=bad)
            self.assertEqual(self.j("/api/now")[1].get("art", ""), "", bad)

    def test_liked_songs_playlist_plays_like_any_other(self):
        self.cfg["browser_mode"] = True
        self.addCleanup(lambda: self.cfg.pop("browser_mode", None))
        self.connect()
        self.j("/api/like", {"id": "2"}); self.j("/api/like", {"id": "6"})
        d = self.j("/api/playlists/play", {"pid": 0})[1]
        self.assertEqual((d["via"], d["playing"]["song"], d["playing"]["name"]), ("browser", "6", "Liked Songs"))

    def test_current_for_matching(self):
        p = amr.Player({}, None)
        self.assertIsNone(p.current_for("x"))
        p.current = {"id": "1", "title": "Killer Queen (2011 Remaster)"}
        self.assertTrue(p.current_for("killer queen"))
        self.assertTrue(p.current_for("Killer  Queen (2011 Remaster)"))
        self.assertIsNone(p.current_for("Bohemian Rhapsody"))
        self.assertIsNone(p.current_for(""))


class TestHistoryAndHome(Base):
    def setUp(self):
        super().setUp()
        amr.RECS_CACHE.clear()
        self.charts_srv = None

    def serve_charts(self, results, status=200):
        class H(BaseHTTPRequestHandler):
            def do_GET(s):
                body = json.dumps({"feed": {"results": results}}).encode()
                s.send_response(status); s.send_header("Content-Length", str(len(body))); s.end_headers(); s.wfile.write(body)
            def log_message(s, *a): pass
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        old = amr.CHARTS_URL
        amr.CHARTS_URL = "http://127.0.0.1:%d/{country}/{n}" % srv.server_port
        self.addCleanup(lambda: setattr(amr, "CHARTS_URL", old))

    def test_picked_songs_are_remembered_newest_first(self):
        self.j("/api/search?q=queen")
        self.assertEqual(self.j("/api/history")[1]["picks"], [])           # searching alone adds nothing
        for i in ("2", "6", "1434899925", "2"):
            self.assertEqual(self.j("/api/history/pick", {"id": i})[0], 200)
        picks = self.j("/api/history")[1]["picks"]
        self.assertEqual([x["id"] for x in picks], ["2", "1434899925", "6"])   # newest first, no repeats
        self.assertEqual(set(picks[0]), {"id", "title", "artist", "art", "url", "album", "album_id", "artist_id"})
        self.assertEqual([x["id"] for x in self.j("/api/history/remove", {"id": "6"})[1]["picks"]], ["2", "1434899925"])
        self.assertEqual(self.j("/api/history/pick", {"id": "nope"})[0], 404)
        self.assertEqual(self.j("/api/history/pick", {})[0], 404)
        self.assertEqual(self.j("/api/history/clear", {})[1]["picks"], [])
        for path in ("/api/history/pick", "/api/history/remove", "/api/history/clear"):
            self.assertEqual(self.j(path, {"id": "2"}, pin="x")[0], 401)

    def test_picks_can_be_played_after_a_restart(self):
        import tempfile
        path = Path(tempfile.mkdtemp()) / "h.json"
        amr.Handler.ctx["player"].history = amr.History(path)
        self.j("/api/search?q=queen"); self.j("/api/history/pick", {"id": "2"})
        with amr.CACHE_LOCK: amr.CACHE.clear()
        self.assertEqual(self.j("/api/play", {"id": "2"})[0], 404)
        amr.Handler.ctx["player"].history = amr.History(path)               # a fresh start reads history.json
        self.assertEqual(self.j("/api/history")[1]["picks"][0]["id"], "2")
        self.fake_windows()
        self.assertEqual(self.j("/api/play", {"id": "2"})[0], 200)

    def test_history_limit_and_storage(self):
        import tempfile
        path = Path(tempfile.mkdtemp()) / "h.json"
        h = amr.History(path)
        for n in range(30): h.add_pick(mk_song(n))
        self.assertEqual(len(h.picks), amr.HISTORY_PICKS)
        for n in range(40): h.add_played(mk_song(n))
        h.add_played(mk_song(5))
        h.add_played({"id": "", "title": "x"})
        h2 = amr.History(path)
        self.assertEqual([x["id"] for x in h2.recent_picks()][:2], ["29", "28"])
        self.assertEqual([x["id"] for x in h2.recent_played(3)], ["5", "39", "38"])
        self.assertEqual(len(h2.played), amr.HISTORY_PLAYED)
        path.write_text(json.dumps({"picks": [{"id": "1", "url": "https://evil.example.com/x"}, "junk", mk_song(3)]}))
        self.assertEqual([x["id"] for x in amr.History(path).picks], ["3"])
        path.write_text("garbage")
        self.assertEqual(amr.History(path).picks, [])

    def test_home_without_history_uses_the_chart(self):
        self.serve_charts([{"id": "11", "name": "Hit", "artistName": "Star", "artworkUrl100": "https://a/100x100bb.jpg",
                            "url": "https://music.apple.com/in/album/hit/1?i=11"},
                           {"id": "12", "name": "Evil", "url": "https://evil.example.com/x"}])
        d = self.j("/api/home")[1]
        self.assertEqual((d["recent"], d["reason"]), ([], "Popular right now"))
        self.assertEqual([s["id"] for s in d["recs"]], ["11"])
        self.fake_windows()
        self.assertEqual(self.j("/api/play", {"id": "11"})[0], 200)       # chart songs are playable

    def test_home_uses_plays_and_likes(self):
        self.serve_charts([])
        self.fake_windows()
        self.j("/api/search?q=queen")
        self.j("/api/play", {"id": "1434899925"})
        self.j("/api/like", {"id": "6"})
        d = self.j("/api/home")[1]
        self.assertEqual([s["id"] for s in d["recent"]], ["1434899925"])
        self.assertTrue(d["reason"].startswith("Because you like"))
        self.assertIn("A", d["reason"]); self.assertIn("Queen", d["reason"])
        ids = [s["id"] for s in d["recs"]]
        self.assertNotIn("1434899925", ids); self.assertNotIn("6", ids)    # nothing you already have
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(d["liked"], ["6"])

    def test_home_reports_network_trouble_without_failing(self):
        self.serve_charts([], status=500)
        d = self.j("/api/home")[1]
        self.assertEqual(d["recs"], [])
        self.assertIn("charts", d["error"])

    def test_recommendations_are_cached_until_refresh(self):
        calls = []
        old = amr.itunes_search
        amr.itunes_search = lambda term, c, n=25: calls.append(term) or [dict(mk_song(len(calls) * 10), artist=term)]
        self.addCleanup(lambda: setattr(amr, "itunes_search", old))
        liked = [mk_song(1, "X")]
        a = amr.recommendations("in", liked, [])
        b = amr.recommendations("in", liked, [])
        self.assertEqual((a, len(calls)), (b, 1))
        amr.recommendations("in", liked, [], force=True)
        self.assertEqual(len(calls), 2)
        amr.recommendations("in", liked, [], now=lambda: amr.time.time() + amr.RECS_TTL + 1)
        self.assertEqual(len(calls), 3)

    def test_country_code(self):
        self.assertEqual(amr.country_code({"country": "IN"}), "in")
        for bad in ("", "india", "1n", None, "../"):
            self.assertEqual(amr.country_code({"country": bad}), "us")


GENRE_FEED = {"feed": {"entry": [
    {"im:name": {"label": "Song A"}, "im:artist": {"label": "Artist A"},
     "im:image": [{"label": "https://is1-ssl.mzstatic.com/x/55x55bb.png"}, {"label": "https://is1-ssl.mzstatic.com/x/170x170bb.png"}],
     "link": [{"attributes": {"rel": "alternate", "href": "https://music.apple.com/in/album/a/10?i=111&uo=2"}},
              {"attributes": {"rel": "enclosure", "href": "https://audio-ssl.itunes.apple.com/a.m4a"}}]},
    {"im:name": {"label": "Single link"}, "im:artist": {"label": "B"}, "im:image": [],
     "link": {"attributes": {"rel": "alternate", "href": "https://music.apple.com/in/album/b/10?i=222"}}},
    {"im:name": {"label": "Evil host"}, "im:artist": {"label": "C"}, "im:image": [],
     "link": [{"attributes": {"rel": "alternate", "href": "https://evil.example.com/x?i=333"}}]},
    {"im:name": {"label": "No track id"}, "im:artist": {"label": "D"}, "im:image": [],
     "link": [{"attributes": {"rel": "alternate", "href": "https://music.apple.com/in/album/d/10"}}]},
    {"im:name": {"label": "Broken"}},
]}}


class TestGenres(Base):
    def setUp(self):
        super().setUp()
        amr.GENRE_CACHE.clear()
        self.hits = []
        test = self
        class H(BaseHTTPRequestHandler):
            def do_GET(s):
                test.hits.append(s.path)
                body = json.dumps(test.feed).encode()
                s.send_response(test.status); s.send_header("Content-Length", str(len(body))); s.end_headers(); s.wfile.write(body)
            def log_message(s, *a): pass
        self.feed, self.status = GENRE_FEED, 200
        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        old = amr.GENRE_URL
        amr.GENRE_URL = "http://127.0.0.1:%d/{country}/{n}/{gid}" % srv.server_port
        self.addCleanup(lambda: setattr(amr, "GENRE_URL", old))

    def test_needs_pin(self):
        self.assertEqual(self.j("/api/genres", pin=None)[0], 401)
        self.assertEqual(self.j("/api/genre?id=14", pin="x")[0], 401)

    def test_list_puts_the_local_genre_first(self):
        names = [g["name"] for g in self.j("/api/genres")[1]["genres"]]     # the test config is country "in"
        self.assertEqual(names[0], "Bollywood")
        self.assertEqual(len(names), len(amr.GENRES))
        self.assertEqual(names[1:], [n for n, _ in amr.GENRES if n != "Bollywood"])
        self.assertEqual(amr.genre_list("us")[0]["name"], "Pop")

    def test_songs_are_parsed_and_playable(self):
        d = self.j("/api/genre?id=14")[1]
        self.assertEqual([(s["id"], s["title"], s["artist"]) for s in d["songs"]],
                         [("111", "Song A", "Artist A"), ("222", "Single link", "B")])    # bad entries are skipped
        self.assertEqual(d["songs"][0]["art"], "https://is1-ssl.mzstatic.com/x/100x100bb.jpg")
        self.assertEqual(d["songs"][1]["art"], "")
        self.assertIn("/in/20/14", self.hits[0])
        self.fake_windows()
        self.assertEqual(self.j("/api/play", {"id": "111"})[0], 200)
        self.assertIn("i=111", self.calls[0])

    def test_cached_per_genre(self):
        self.j("/api/genre?id=14"); self.j("/api/genre?id=14")
        self.assertEqual(len(self.hits), 1)
        self.j("/api/genre?id=18")
        self.assertEqual(len(self.hits), 2)
        calls = []
        later = lambda: amr.time.time() + amr.GENRE_TTL + 5
        amr.genre_songs("in", 14, now=later)
        self.assertEqual(len(self.hits), 3)

    def test_single_entry_feed(self):
        self.feed = {"feed": {"entry": GENRE_FEED["feed"]["entry"][0]}}
        self.assertEqual(len(self.j("/api/genre?id=21")[1]["songs"]), 1)

    def test_bad_ids(self):
        self.assertEqual(self.j("/api/genre?id=999")[0], 404)       # only genres from the list
        for q in ("", "?id=", "?id=abc", "?id=-1", "?id=14;x"):
            self.assertEqual(self.j("/api/genre" + q)[0], 400, q)
        self.assertEqual(self.hits, [])

    def test_upstream_trouble_is_a_clean_error(self):
        self.status = 503
        code, d = self.j("/api/genre?id=14")
        self.assertEqual(code, 502); self.assertIn("charts", d["error"])
