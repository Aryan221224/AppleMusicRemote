import sys, unittest
import os as _os; sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import test_remote as T
amr = T.amr


class TestReadVolume(unittest.TestCase):
    def setUp(self):
        self.old = (amr.IS_WINDOWS, getattr(amr, "_read_volume_windows", None))
        amr.VOLUME_CACHE[:] = [0.0, None]; amr._volume_failed[0] = False
        self.addCleanup(self.restore)

    def restore(self):
        amr.IS_WINDOWS, amr._read_volume_windows = self.old
        amr.VOLUME_CACHE[:] = [0.0, None]

    def test_not_windows_is_none(self):
        amr.IS_WINDOWS = False
        self.assertIsNone(amr.read_volume())

    def test_reading_is_cached_briefly(self):
        amr.IS_WINDOWS = True; calls = []
        amr._read_volume_windows = lambda: (calls.append(1) or (42, False))
        t = [100.0]
        self.assertEqual(amr.read_volume(lambda: t[0]), (42, False))
        t[0] += 0.1
        self.assertEqual(amr.read_volume(lambda: t[0]), (42, False))
        self.assertEqual(len(calls), 1)
        t[0] += 1
        amr.read_volume(lambda: t[0])
        self.assertEqual(len(calls), 2)

    def test_failure_gives_none_and_does_not_raise(self):
        amr.IS_WINDOWS = True
        def boom(): raise OSError("no audio device")
        amr._read_volume_windows = boom
        self.assertIsNone(amr.read_volume())


class TestNowCarriesVolume(T.Base):
    def test_volume_in_now(self):
        orig = amr.read_volume
        amr.read_volume = lambda *a: (37, False)
        try:
            c, j = self.j("/api/now")
        finally:
            amr.read_volume = orig
        self.assertEqual((c, j["volume"], j["muted"]), (200, 37, False))

    def test_muted(self):
        orig = amr.read_volume
        amr.read_volume = lambda *a: (80, True)
        try:
            j = self.j("/api/now")[1]
        finally:
            amr.read_volume = orig
        self.assertEqual((j["volume"], j["muted"]), (80, True))

    def test_no_volume_when_unreadable(self):
        orig = amr.read_volume
        amr.read_volume = lambda *a: None
        try:
            j = self.j("/api/now")[1]
        finally:
            amr.read_volume = orig
        self.assertNotIn("volume", j)


if __name__ == "__main__":
    unittest.main()
