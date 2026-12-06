import importlib.util
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "app" / "apple_music_remote.py"
spec = importlib.util.spec_from_file_location("amr_albums", SRC)
amr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(amr)

PIN = "424242"
ART = "https://is1-ssl.mzstatic.com/image/thumb/x/100x100bb.jpg"


def album_item(cid, name="A Night at the Opera", artist="Queen", aid=3296287):
    return {"wrapperType": "collection", "collectionType": "Album", "collectionId": cid, "collectionName": name,
            "artistName": artist, "artistId": aid, "artworkUrl100": ART, "releaseDate": "1975-11-21T08:00:00Z",
            "primaryGenreName": "Rock", "trackCount": 3, "copyright": "(C) 1975 Queen",
            "collectionViewUrl": "https://music.apple.com/us/album/a-night-at-the-opera/%d?uo=4" % cid}


def track(cid, tid, n, name, disc=1):
    return {"wrapperType": "track", "kind": "song", "trackId": tid, "collectionId": cid, "trackName": name,
            "artistName": "Queen", "artistId": 3296287, "collectionName": "A Night at the Opera", "trackNumber": n,
            "discNumber": disc, "trackTimeMillis": 200000, "artworkUrl100": ART,
            "trackViewUrl": "https://music.apple.com/us/album/a-night-at-the-opera/%d?i=%d&uo=4" % (cid, tid)}


LOOKUP = {
    "1": [album_item(1), track(1, 12, 2, "Second"), track(1, 11, 1, "First"), track(1, 13, 1, "Disc2 First", disc=2),
          {"wrapperType": "track", "kind": "music-video", "trackId": 99, "trackName": "Video", "collectionId": 1,
           "trackViewUrl": "https://music.apple.com/us/music-video/x/99"},
          {"wrapperType": "track", "kind": "song", "trackId": 98, "trackName": "Evil", "collectionId": 1,
           "trackViewUrl": "https://evil.example.com/x"}],
    "2": [album_item(2, "Jazz", "Queen"), track(2, 21, 1, "Mustapha")],
    "3": [album_item(3, "Empty", "Nobody")],
    "3296287": [{"wrapperType": "artist", "artistName": "Queen", "artistId": 3296287, "primaryGenreName": "Rock"},
                album_item(1, "Old One", "Queen"), dict(album_item(2, "Newer", "Queen"), releaseDate="1999-01-01T00:00:00Z"),
                {"wrapperType": "collection", "collectionId": 5, "collectionName": "Evil", "artistName": "Queen",
                 "collectionViewUrl": "https://evil.example.com/a"}],
}


class Mock(BaseHTTPRequestHandler):
    mode = "ok"
    hits = []

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        Mock.hits.append(self.path)
        if Mock.mode == "429":
            self.send_response(429); self.end_headers(); return
        if u.path == "/search":
            data = {"results": [album_item(1), album_item(2, "Jazz"), album_item(1), track(1, 11, 1, "First"),
                                {"wrapperType": "collection", "collectionId": 7, "collectionName": "X",
                                 "collectionViewUrl": "https://evil.example.com/z"}]}
        elif u.path == "/lookup":
            key = q["id"][0]
            ent = q.get("entity", [""])[0]
            res = LOOKUP.get(key)
            if res is None:
                data = {"results": []}
            elif key == "3296287" and ent == "song":
                data = {"results": [{"wrapperType": "artist", "artistName": "Queen"}, track(1, 11, 1, "First")]}
            else:
                data = {"results": res}
        elif u.path == "/genretracks":
            data = {"feed": {"entry": []}}
        elif u.path == "/songcharts":
            data = {"feed": {"results": []}}
        elif u.path == "/charts":
            data = {"feed": {"results": [
                {"id": "1", "name": "Top One", "artistName": "Queen", "artworkUrl100": ART, "releaseDate": "2020-01-01",
                 "url": "https://music.apple.com/us/album/top-one/1"},
                {"id": "x", "name": "Bad id", "url": "https://music.apple.com/us/album/x/1"},
                {"id": "8", "name": "Evil", "url": "https://evil.example.com/e"}]}}
        elif u.path == "/genre":
            data = {"feed": {"entry": [
                {"id": {"label": "https://music.apple.com/us/album/g/55?uo=2", "attributes": {"im:id": "55"}},
                 "im:name": {"label": "Genre Album"}, "im:artist": {"label": "Someone"},
                 "im:image": [{"label": "https://is1-ssl.mzstatic.com/image/thumb/x/55x55bb.png"},
                              {"label": "https://is1-ssl.mzstatic.com/image/thumb/x/170x170bb.png"}]},
                {"broken": True}]}}
        else:
            self.send_response(404); self.end_headers(); return
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def log_message(self, *a): pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = HTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=cls.mock.serve_forever, daemon=True).start()
        b = "http://127.0.0.1:%d" % cls.mock.server_port
        amr.ITUNES_SEARCH_URL = b + "/search"
        amr.ITUNES_LOOKUP_URL = b + "/lookup"
        amr.CHARTS_URL = b + "/songcharts?c={country}&n={n}"
        amr.ALBUM_CHARTS_URL = b + "/charts?c={country}&n={n}"
        amr.GENRE_ALBUMS_URL = b + "/genre?c={country}&n={n}&g={gid}"
        cls.tmp = Path(tempfile.mkdtemp())
        cls.cfg = {"pin": PIN, "port": 0, "country": "us", "open": "music", "match": "applemusic|apple"}
        amr.PLAYLIST_PATH = cls.tmp / "playlists.json"
        amr.HISTORY_PATH = cls.tmp / "history.json"
        amr.ALBUMS_PATH = cls.tmp / "albums.json"
        amr.Handler.ctx = amr.make_ctx(cls.cfg, None)
        cls.srv = amr.Server(("127.0.0.1", 0), amr.Handler)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.mock.shutdown()

    def setUp(self):
        Mock.mode = "ok"
        Mock.hits = []
        amr.ALBUM_CACHE.clear(); amr.ALBUM_CHART_CACHE.clear(); amr.ALBUM_RECS_CACHE.clear(); amr.GENRE_CACHE.clear()
        self.opened = []
        pl = amr.Player(self.cfg, None, None, amr.Playlists(None), amr.History(None), amr.Albums(None))
        pl.open = lambda url, title=None, sid=None: (self.opened.append((url, title, sid)) or "fake")
        amr.Handler.ctx["player"] = pl
        amr.Handler.ctx["auth"] = amr.Auth(PIN)

    def req(self, path, body=None, pin=PIN):
        h = {"Content-Type": "application/json"}
        if pin is not None: h["X-PIN"] = pin
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def player(self):
        return amr.Handler.ctx["player"]


class TestAlbumLookup(Base):
    def test_search_dedups_and_filters(self):
        c, j = self.req("/api/albums/search?q=queen")
        self.assertEqual(c, 200)
        self.assertEqual([a["id"] for a in j["albums"]], ["1", "2"])
        self.assertEqual(j["albums"][0]["artist_id"], "3296287")
        self.assertFalse(j["albums"][0]["in_library"])

    def test_search_needs_pin_and_term(self):
        self.assertEqual(self.req("/api/albums/search?q=a", pin=None)[0], 401)
        self.assertEqual(self.req("/api/albums/search?q=")[0], 400)
        self.assertEqual(self.req("/api/albums/search?q=" + "a" * 101)[0], 400)

    def test_rate_limit_is_reported(self):
        Mock.mode = "429"
        c, j = self.req("/api/albums/search?q=queen")
        self.assertEqual(c, 502)
        self.assertIn("rate", j["error"].lower())

    def test_album_tracks_sorted_and_filtered(self):
        c, j = self.req("/api/album?id=1")
        self.assertEqual(c, 200)
        self.assertEqual([s["title"] for s in j["songs"]], ["First", "Second", "Disc2 First"])
        self.assertEqual(j["album"]["title"], "A Night at the Opera")
        self.assertEqual(j["album"]["count"], 3)
        self.assertEqual(j["album"]["ms"], 600000)
        self.assertEqual(j["album"]["year"], "1975")
        self.assertEqual(j["album"]["date"], "1975-11-21")
        self.assertEqual(j["songs"][0]["album_id"], "1")
        self.assertFalse(j["album"]["in_library"])

    def test_album_is_cached(self):
        self.req("/api/album?id=1"); self.req("/api/album?id=1")
        self.assertEqual(len([h for h in Mock.hits if h.startswith("/lookup")]), 1)

    def test_unknown_and_bad_ids(self):
        self.assertEqual(self.req("/api/album?id=999")[0], 404)
        self.assertEqual(self.req("/api/album?id=abc")[0], 400)
        self.assertEqual(self.req("/api/album")[0], 400)

    def test_songs_can_be_queued_after_opening(self):
        self.req("/api/album?id=1")
        c, j = self.req("/api/queue/add", {"id": "11"})
        self.assertEqual(c, 200)

    def test_artist_albums_newest_first(self):
        c, j = self.req("/api/artist?id=3296287")
        self.assertEqual(c, 200)
        self.assertEqual(j["artist"]["name"], "Queen")
        self.assertEqual([a["title"] for a in j["albums"]], ["Newer", "Old One"])
        self.assertEqual([s["title"] for s in j["songs"]], ["First"])
        self.assertEqual(self.req("/api/artist?id=1")[0], 404)
        self.assertEqual(self.req("/api/artist?id=x")[0], 400)


class TestLibrary(Base):
    def test_add_remove_list(self):
        c, j = self.req("/api/library/albums/add", {"id": "1"})
        self.assertEqual((c, j["added"], j["count"]), (200, True, 1))
        self.assertFalse(self.req("/api/library/albums/add", {"id": "1"})[1]["added"])
        self.req("/api/library/albums/add", {"id": 2})
        c, j = self.req("/api/library/albums")
        self.assertEqual([a["id"] for a in j["albums"]], ["2", "1"])
        self.assertNotIn("songs", j["albums"][0])
        self.assertTrue(self.req("/api/album?id=1")[1]["album"]["in_library"])
        self.assertTrue(self.req("/api/library/albums/remove", {"id": "1"})[1]["removed"])
        self.assertFalse(self.req("/api/library/albums/remove", {"id": "1"})[1]["removed"])
        self.assertEqual([a["id"] for a in self.req("/api/library/albums")[1]["albums"]], ["2"])

    def test_empty_album_not_added(self):
        c, j = self.req("/api/library/albums/add", {"id": "3"})
        self.assertEqual(c, 400)

    def test_library_album_opens_without_internet(self):
        self.req("/api/library/albums/add", {"id": "1"})
        amr.ALBUM_CACHE.clear(); Mock.mode = "429"
        c, j = self.req("/api/album?id=1")
        self.assertEqual(c, 200)
        self.assertEqual(len(j["songs"]), 3)

    def test_persists_across_restart(self):
        path = Path(tempfile.mkdtemp()) / "albums.json"
        a = amr.Albums(path)
        album, songs = amr.lookup_album(1, "us")
        a.add(album, songs)
        b = amr.Albums(path)
        self.assertEqual(b.ids(), ["1"])
        meta, sg = b.get("1")
        self.assertEqual([s["title"] for s in sg], ["First", "Second", "Disc2 First"])
        self.assertEqual(meta["title"], "A Night at the Opera")
        self.assertEqual((meta["ms"], meta["date"], meta["copyright"]), (600000, "1975-11-21", "(C) 1975 Queen"))
        self.assertEqual(sg[0]["n"], 1)

    def test_library_album_keeps_details(self):
        self.req("/api/library/albums/add", {"id": "1"})
        amr.ALBUM_CACHE.clear()
        j = self.req("/api/album?id=1")[1]
        self.assertEqual((j["album"]["ms"], j["album"]["date"]), (600000, "1975-11-21"))

    def test_corrupt_file_is_set_aside(self):
        path = Path(tempfile.mkdtemp()) / "albums.json"
        path.write_text("{not json")
        a = amr.Albums(path)
        self.assertEqual(a.ids(), [])
        self.assertTrue(path.with_name("albums.json.bad").exists())

    def test_bad_songs_are_dropped_on_load(self):
        path = Path(tempfile.mkdtemp()) / "albums.json"
        path.write_text(json.dumps({"albums": [{"id": "1", "title": "T", "songs": [
            {"id": "1", "title": "ok", "url": "https://music.apple.com/us/album/x/1?i=1"},
            {"id": "2", "title": "evil", "url": "https://evil.example.com/x"}]}]}))
        a = amr.Albums(path)
        self.assertEqual([s["id"] for s in a.get("1")[1]], ["1"])

    def test_limit(self):
        a = amr.Albums(None)
        old = amr.ALBUMS_MAX
        amr.ALBUMS_MAX = 2
        try:
            a.add({"id": "1"}, []); a.add({"id": "2"}, [])
            with self.assertRaises(ValueError):
                a.add({"id": "3"}, [])
        finally:
            amr.ALBUMS_MAX = old


class TestAlbumPlay(Base):
    def test_play_album_starts_first_song_and_session(self):
        c, j = self.req("/api/albums/play", {"id": "1", "shuffle": False})
        self.assertEqual(c, 200)
        self.assertEqual(j["title"], "First")
        self.assertEqual(self.opened[0][1], "First")
        self.assertEqual(j["playing"]["pid"], "album:1")
        self.assertEqual(j["playing"]["name"], "A Night at the Opera")

    def test_play_from_a_song(self):
        c, j = self.req("/api/albums/play", {"id": "1", "song_id": "12", "shuffle": False})
        self.assertEqual(j["title"], "Second")
        self.assertEqual(self.req("/api/albums/play", {"id": "1", "song_id": "555"})[0], 404)

    def test_next_follows_album_order(self):
        self.req("/api/albums/play", {"id": "1", "shuffle": False, "repeat": "off"})
        self.player().playlist_step(1)
        self.player().playlist_step(1)
        self.assertEqual([o[1] for o in self.opened], ["First", "Second", "Disc2 First"])
        self.assertIsNone(self.player().playlist_step(1))  # the end, repeat off
        self.assertIsNone(self.player().session)

    def test_shuffle_plays_every_song_once(self):
        self.req("/api/albums/play", {"id": "1", "shuffle": True, "repeat": "off"})
        for _ in range(2):
            self.player().playlist_step(1)
        self.assertEqual(sorted(o[1] for o in self.opened), ["Disc2 First", "First", "Second"])

    def test_play_unknown_album(self):
        self.assertEqual(self.req("/api/albums/play", {"id": "999"})[0], 404)

    def test_album_session_survives_library_removal(self):
        self.req("/api/library/albums/add", {"id": "1"})
        self.req("/api/albums/play", {"id": "1", "shuffle": False})
        self.req("/api/library/albums/remove", {"id": "1"})
        self.assertIsNotNone(self.player().playlist_step(1))

    def test_queue_album_end_and_front(self):
        c, j = self.req("/api/albums/queue", {"id": "1"})
        self.assertEqual((j["added"], j["count"]), (3, 3))
        self.assertEqual([x["title"] for x in self.player().queue.snapshot()], ["First", "Second", "Disc2 First"])
        self.req("/api/albums/queue", {"id": "2", "front": True})
        self.assertEqual(self.player().queue.snapshot()[0]["title"], "Mustapha")
        self.req("/api/queue/clear", {})
        self.req("/api/albums/queue", {"id": "1", "front": True})
        self.assertEqual([x["title"] for x in self.player().queue.snapshot()], ["First", "Second", "Disc2 First"])

    def test_queue_album_partial_when_full(self):
        self.player().queue.limit = 2
        c, j = self.req("/api/albums/queue", {"id": "1"})
        self.assertEqual((c, j["added"]), (200, 2))
        self.assertEqual(self.req("/api/albums/queue", {"id": "1"})[0], 400)

    def test_requires_pin(self):
        for p in ("/api/albums/play", "/api/albums/queue", "/api/library/albums/add", "/api/library/albums/remove"):
            self.assertEqual(self.req(p, {"id": "1"}, pin=None)[0], 401)


class TestShelves(Base):
    def test_home_has_album_shelves(self):
        pl = self.player()
        pl.playlists.toggle_like({"id": "11", "title": "First", "artist": "Queen", "album": "", "art": "",
                                  "url": "https://music.apple.com/us/album/x/1?i=11"})
        pl.albums.add(*amr.lookup_album(2, "us"))
        c, j = self.req("/api/home")
        self.assertEqual(c, 200)
        self.assertEqual([a["id"] for a in j["top_albums"]], ["1"])  # 2 is owned; bad ones filtered
        self.assertEqual([a["id"] for a in j["library_albums"]], ["2"])
        self.assertIn("albums", j)
        self.assertTrue(j["albums_reason"].startswith("More from"))
        self.assertTrue(all(a["id"] != "2" for a in j["albums"]))

    def test_home_without_history_still_has_chart_albums(self):
        c, j = self.req("/api/home")
        self.assertEqual(c, 200)
        self.assertEqual(j["albums"], [])
        self.assertEqual([a["id"] for a in j["top_albums"]], ["1"])

    def test_genre_albums(self):
        c, j = self.req("/api/genre/albums?id=14")
        self.assertEqual(c, 200)
        a = j["albums"][0]
        self.assertEqual((a["id"], a["title"], a["artist"]), ("55", "Genre Album", "Someone"))
        self.assertTrue(a["art"].endswith("/100x100bb.jpg"))
        self.assertEqual(len(j["albums"]), 1)
        self.assertFalse(a["in_library"])
        self.assertEqual(self.req("/api/genre/albums?id=99999")[0], 404)
        self.assertEqual(self.req("/api/genre/albums?id=x")[0], 400)
        self.assertEqual(self.req("/api/genre/albums?id=14", pin=None)[0], 401)

    def test_genre_albums_unknown_genre(self):
        with self.assertRaises(KeyError):
            amr.genre_albums("us", 99999)

    def test_genre_albums_failure_is_a_clean_error(self):
        Mock.mode = "429"
        c, j = self.req("/api/genre/albums?id=14")
        self.assertEqual(c, 502)


class TestSongIds(Base):
    def test_search_songs_carry_album_and_artist_ids(self):
        import urllib.parse as up
        orig = amr.fetch_json
        amr.ITUNES_SEARCH_URL = amr.ITUNES_SEARCH_URL  # songs come from the same mock
        Mock_search = [track(1, 11, 1, "First")]
        # reuse the real parser on a fake response
        class R:
            def __init__(s, d): s.d = d
            def read(s): return json.dumps(s.d).encode()
            def __enter__(s): return s
            def __exit__(s, *a): pass
        old = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=0: R({"results": Mock_search})
        try:
            out = amr.itunes_search("queen", "us")
        finally:
            urllib.request.urlopen = old
        self.assertEqual((out[0]["album_id"], out[0]["artist_id"]), ("1", "3296287"))


if __name__ == "__main__":
    unittest.main()
