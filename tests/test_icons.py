import json, sys, unittest, urllib.request
import os as _os; sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import test_remote as T
amr = T.amr


class TestIcons(T.Base):
    def test_manifest_needs_no_pin_and_points_at_real_icons(self):
        c, body, h = self.req("/manifest.webmanifest", pin=None)
        self.assertEqual(c, 200)
        self.assertIn("manifest+json", h["Content-Type"])
        m = json.loads(body)
        self.assertEqual((m["start_url"], m["display"]), ("/", "standalone"))
        self.assertTrue(len(m["short_name"]) <= 12)
        self.assertEqual({i["sizes"] for i in m["icons"]}, {"192x192", "512x512"})
        for i in m["icons"]:
            c, png, _ = self.req(i["src"], pin=None)
            self.assertEqual(c, 200, i["src"])
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")

    def test_icons_are_full_size_and_cacheable(self):
        from PIL import Image
        import io
        c, png, h = self.req("/icon-512.png", pin=None)
        im = Image.open(io.BytesIO(png))
        self.assertEqual(im.size, (512, 512))
        # full-bleed: the whole square is painted (light glass background, no see-through corners)
        px = im.convert("RGBA")
        self.assertEqual(px.getpixel((1, 1))[3], 255)
        self.assertGreater(sum(px.getpixel((1, 1))[:3]) / 3, 200)
        self.assertIn("max-age", h["Cache-Control"])
        c, png, _ = self.req("/apple-touch-icon.png", pin=None)
        self.assertEqual(Image.open(io.BytesIO(png)).size, (180, 180))

    def test_page_links_manifest_and_icons(self):
        c, body, _ = self.req("/", pin=None)
        html = body.decode()
        for needle in ('rel="manifest" href="/manifest.webmanifest"', 'rel="apple-touch-icon" href="/apple-touch-icon.png"', 'rel="icon"'):
            self.assertIn(needle, html)

    def test_only_the_listed_files_are_served(self):
        for path in ("/assets/icon-512.png", "/icon-512.png/../apple_music_remote.py", "/../apple_music_remote.py", "/icon-999.png"):
            self.assertIn(self.req(path, pin=None)[0], (404, 400))

    def test_missing_icon_is_a_clean_404(self):
        old = amr.ASSETS_DIR
        amr.ASSETS_DIR = old / "nope"
        try:
            self.assertEqual(self.req("/icon-192.png", pin=None)[0], 404)
        finally:
            amr.ASSETS_DIR = old


if __name__ == "__main__":
    unittest.main()
