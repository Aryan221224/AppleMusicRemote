#!/usr/bin/env python3
"""Apple Music Remote
=====================
Control the Apple Music app on this Windows PC from your phone's browser.

  * Next / previous / play-pause and volume buttons
  * Search the Apple Music catalog on your phone and tap a song to play it on the PC
  * Shows what is playing (optional, needs the extra packages in the README)

Run it, open the address it prints on your phone (same Wi-Fi), type the PIN.
Core features use only the Python standard library.
"""
import argparse
import asyncio
import collections
import ctypes
import hmac
import re
import json
import os
import secrets
import socket
import subprocess
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
# Folder layout:  <root>/app/ (this code), <root>/extension/ (browser helper), <root>/data/ (settings, playlists, log).
# Run from a flat folder (code next to everything else) it still works: then root = data = the code's own folder.
ROOT_DIR = APP_DIR.parent if APP_DIR.name == "app" else APP_DIR
DATA_DIR = ROOT_DIR / "data" if APP_DIR.name == "app" else APP_DIR
CONFIG_PATH = DATA_DIR / "config.json"
PLAYLIST_PATH = DATA_DIR / "playlists.json"
HISTORY_PATH = DATA_DIR / "history.json"
ALBUMS_PATH = DATA_DIR / "albums.json"
LOG_PATH = DATA_DIR / "remote.log"
DATA_FILES = ("config.json", "playlists.json", "history.json", "albums.json")


def migrate_data():
    """Older versions kept these files in the main folder. Move them into data/ once, never overwriting."""
    if DATA_DIR == ROOT_DIR:
        return
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        for name in DATA_FILES:
            old, new = ROOT_DIR / name, DATA_DIR / name
            if old.is_file() and not new.exists():
                old.replace(new)
    except OSError as e:
        log("could not move settings into the data folder: %s" % e)
CHARTS_URL = "https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/{n}/songs.json"
ITUNES_LOOKUP_URL = "https://itunes.apple.com/lookup"
ALBUM_CHARTS_URL = "https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/{n}/albums.json"
GENRE_ALBUMS_URL = "https://itunes.apple.com/{country}/rss/topalbums/limit={n}/genre={gid}/json"
ALBUMS_MAX = 300  # albums in the library
ALBUM_KEYS = ("id", "title", "artist", "artist_id", "art", "year", "genre", "url", "date", "copyright")
ALBUM_TTL = 3600  # seconds an opened album is reused
GENRE_URL = "https://itunes.apple.com/{country}/rss/topsongs/limit={n}/genre={gid}/json"
GENRES = [("Pop", 14), ("Hip-Hop/Rap", 18), ("Rock", 21), ("Dance", 17), ("Electronic", 7), ("R&B/Soul", 15),
          ("Alternative", 20), ("Country", 6), ("Latin", 12), ("K-Pop", 51), ("Bollywood", 1263), ("Jazz", 11),
          ("Classical", 5)]  # Apple's genre ids
GENRE_FIRST = {"in": "Bollywood", "kr": "K-Pop", "mx": "Latin", "es": "Latin", "ar": "Latin", "co": "Latin"}
GENRE_TTL = 1800  # seconds a genre chart is reused
SONG_KEYS = ("id", "title", "artist", "art", "url", "album", "album_id", "artist_id")  # what is kept for a saved song
LIKED_ID = 0  # the built-in "Liked Songs" playlist
LIKED_NAME = "Liked Songs"
IS_WINDOWS = sys.platform == "win32"

ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
ALLOWED_HOSTS = {"music.apple.com", "itunes.apple.com"}
TEST_SONG_TITLE = "Killer Queen"
TEST_SEARCH = "Killer Queen Queen"
TEST_SONG_URL = "https://music.apple.com/us/album/killer-queen-2011-remaster/1434899831?i=1434899925"

DEFAULTS = {
    "pin": "",
    "port": 8765,
    "country": "in",       # your Apple Music store country (2 letters), used for search results
    "open": "music",       # "music" = open songs in the Apple Music app, "https" = open in browser
    "match": "applemusic|apple",  # text that identifies the Apple Music app in Windows' media list
    "auto_advance": True,  # start the next queued song when the current one changes (needs song info package)
    "after_open": [],      # keys to send to start playback once a song page opens; set by --test-open
    "after_open_delay": 2.5,  # seconds to wait for the app to show the song page before sending them
    "restore_focus": True,  # after sending keys, bring back the window you were in (e.g. your game)
    "window_title": "apple music",  # keys are only sent while the front window's title contains this
    "browser_mode": True,  # play songs in the Brave tab when the extension is connected; false = always use the Apple Music app (lossless)
    "ext_token": "",       # secret shared with the browser extension (created automatically)
    "uia_method": "",      # how the song row gets started on this PC; learned automatically (see README)
    "open_on_start": False,  # open the selected player (Apple Music in Brave, or the app) as soon as the remote starts
    "start_remote_with_panel": True,  # the control panel starts the remote when it launches
    "dedicated_profile": False,  # open Apple Music in its own Brave profile (data/brave-profile) with the helper extension loaded automatically
    "setup_done": False,   # the first-run setup check has been completed once
    "check_updates": True,   # look on GitHub for a newer version now and then (the panel shows a button, nothing installs by itself)
    "auto_update": False,    # install a newer version automatically as soon as it is found
}

QUEUE_MAX = 100
PLAYLIST_MAX = 50  # playlists
PLAYLIST_SONGS = 500  # songs in one playlist
REPEATS = ('off', 'all', 'one')
HISTORY_PICKS = 20  # songs chosen from search results, newest first
HISTORY_PLAYED = 30
RECS_TTL = 600  # seconds a set of recommendations is reused
BROWSER_WAIT = 12  # seconds to wait for the browser to start a song before telling the phone it failed
AUTO_GRACE = 20  # seconds to ignore track changes after we open a song ourselves


def log(msg):
    try:
        print(time.strftime("[%H:%M:%S] ") + str(msg), flush=True)
    except Exception:  # no console (pythonw)
        pass


# --------------------------------------------------------------------------- keys
VK = {
    "next": 0xB0,
    "prev": 0xB1,
    "playpause": 0xB3,
    "mute": 0xAD,
    "voldown": 0xAE,
    "volup": 0xAF,
}
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002


WM_APPCOMMAND = 0x0319
APPCOMMAND = {"mute": 8, "voldown": 9, "volup": 10, "next": 11, "prev": 12, "playpause": 14}
_APPCMD = {}


def send_appcommand(name):
    """Tell Windows' taskbar (the shell) to do the volume/media action. Unlike a pressed key, this does not depend on
    which window is in front (a game, a browser, Discord... can swallow keys, but not this). True if it was delivered."""
    try:
        if "fn" not in _APPCMD:
            u = ctypes.WinDLL("user32")  # our own copy, so nothing else's settings get in the way
            u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            u.FindWindowW.restype = ctypes.c_void_p
            u.SendMessageTimeoutW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
            u.SendMessageTimeoutW.restype = ctypes.c_void_p
            _APPCMD["fn"] = u
        u = _APPCMD["fn"]
        hwnd = u.FindWindowW("Shell_TrayWnd", None)
        if not hwnd:
            return False
        out = ctypes.c_size_t(0)
        ok = u.SendMessageTimeoutW(hwnd, WM_APPCOMMAND, hwnd, APPCOMMAND[name] << 16, 2, 500, ctypes.byref(out))
        return bool(ok)
    except Exception:
        return False


# --------------------------------------------------------------------------- live volume
VOLUME_LOCK = threading.Lock()
VOLUME_CACHE = [0.0, None]  # when it was read, and the (percent, muted) that was read
VOLUME_TTL = 0.4  # seconds a reading is reused, so several phones asking at once cost one lookup
_volume_failed = [False]


def _guid(text):
    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]
    g = GUID()
    if ctypes.windll.ole32.IIDFromString(text, ctypes.byref(g)) != 0:
        raise OSError("bad GUID " + text)
    return g


def _vcall(obj, index, argtypes=(), *args):
    """Call method number `index` of a COM object (a pointer to a table of function pointers)."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0]
    fn = ctypes.cast(table, ctypes.POINTER(ctypes.c_void_p))[index]
    hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(fn)(obj, *args)
    if hr < 0:
        raise OSError("COM call %d failed (0x%08X)" % (index, hr & 0xFFFFFFFF))


def _release(obj):
    if obj and obj.value:
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0]
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(ctypes.cast(table, ctypes.POINTER(ctypes.c_void_p))[2])(obj)


def _read_volume_windows():
    """The master volume of the default speakers (percent) and whether they are muted, from Windows' Core Audio."""
    ole32 = ctypes.windll.ole32
    hr = ole32.CoInitializeEx(None, 0)  # 0 = ok, 1 = already started on this thread; anything else: do not undo it
    enum, dev, ep = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        clsid = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")      # MMDeviceEnumerator
        iid_enum = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")   # IMMDeviceEnumerator
        iid_vol = _guid("{5CDF2C82-841E-4546-9722-0CF74078229A}")    # IAudioEndpointVolume
        res = ole32.CoCreateInstance(ctypes.byref(clsid), None, 23, ctypes.byref(iid_enum), ctypes.byref(enum))
        if res < 0:
            raise OSError("CoCreateInstance failed (0x%08X)" % (res & 0xFFFFFFFF))
        _vcall(enum, 4, (ctypes.c_int, ctypes.c_int, ctypes.c_void_p), 0, 1, ctypes.byref(dev))  # GetDefaultAudioEndpoint(render, multimedia)
        _vcall(dev, 3, (ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p), ctypes.byref(iid_vol), 23, None, ctypes.byref(ep))  # Activate
        level, muted = ctypes.c_float(), ctypes.c_int()
        _vcall(ep, 9, (ctypes.c_void_p,), ctypes.byref(level))   # GetMasterVolumeLevelScalar
        _vcall(ep, 15, (ctypes.c_void_p,), ctypes.byref(muted))  # GetMute
        return max(0, min(100, int(round(level.value * 100)))), bool(muted.value)
    finally:
        for o in (ep, dev, enum):
            try:
                _release(o)
            except Exception:  # noqa: BLE001
                pass
        if hr in (0, 1):
            ole32.CoUninitialize()


def read_volume(now=time.time):
    """(percent 0-100, muted) of the PC's speakers, or None when it cannot be read (not Windows, or Windows says no)."""
    if not IS_WINDOWS:
        return None
    with VOLUME_LOCK:
        t = now()
        if VOLUME_CACHE[1] is not None and 0 <= t - VOLUME_CACHE[0] < VOLUME_TTL:
            return VOLUME_CACHE[1]
        try:
            VOLUME_CACHE[:] = [t, _read_volume_windows()]
        except Exception as e:  # noqa: BLE001
            if not _volume_failed[0]:
                _volume_failed[0] = True
                log("could not read the PC volume (the volume bar stays hidden): %r" % (e,))
            VOLUME_CACHE[:] = [t, None]
        return VOLUME_CACHE[1]


def press_key(name, times=1):
    """Volume / media action. Via the taskbar when possible (works whatever window is in front), else a media key."""
    if not IS_WINDOWS:
        log("[dry-run] media key %s x%d" % (name, times))
        return
    user32 = ctypes.windll.user32
    vk = VK[name]
    for _ in range(times):
        if send_appcommand(name):
            time.sleep(0.02)
            continue
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
        time.sleep(0.02)


KEY_VK = {
    "enter": 0x0D, "space": 0x20, "tab": 0x09, "escape": 0x1B,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
}
EXTENDED_KEYS = {"left", "up", "right", "down"}
AFTER_OPEN_KEYS = set(KEY_VK) | {"play", "playpause", "uia"}
NO_FOCUS_KEYS = ("play", "playpause", "uia")


def press_vk(name):
    """Press an ordinary key (Enter, Space, arrows...) in whatever window is in front."""
    if not IS_WINDOWS:
        log("[dry-run] key %s" % name)
        return
    user32 = ctypes.windll.user32
    vk = KEY_VK[name]
    flags = KEYEVENTF_EXTENDEDKEY if name in EXTENDED_KEYS else 0
    user32.keybd_event(vk, 0, flags, 0)
    user32.keybd_event(vk, 0, flags | KEYEVENTF_KEYUP, 0)


def get_foreground():
    """Handle of the window in front (0 if unknown)."""
    if not IS_WINDOWS:
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        return user32.GetForegroundWindow() or 0
    except Exception:
        return 0


def foreground_title():
    if not IS_WINDOWS:
        return ""
    try:
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value
    except Exception:
        return ""


def set_foreground(hwnd):
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        return bool(user32.SetForegroundWindow(hwnd))
    except Exception:
        return False


def browser_windows():
    """Handles of the visible top-level Chromium (Brave/Chrome/Edge) windows, or None if they cannot be listed."""
    if not IS_WINDOWS:
        return None
    try:
        user32 = ctypes.windll.user32
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        found = set()
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def visit(hwnd, _):
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            if cls.value == "Chrome_WidgetWin_1" and user32.IsWindowVisible(hwnd):
                found.add(hwnd)
            return True

        user32.EnumWindows(enum_proc(visit), 0)
        return found
    except Exception:
        return None


def minimize_window(hwnd):
    """Minimize without activating it (SW_SHOWMINNOACTIVE)."""
    try:
        user32 = ctypes.windll.user32
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        return bool(user32.ShowWindow(hwnd, 7))
    except Exception:
        return False


def hide_new_window(before, prev, timeout=8.0, find=browser_windows, minimize=minimize_window,
                    restore=set_foreground, pause=time.sleep):
    """After opening a browser window: as soon as it appears, minimize it (it keeps playing) and give the screen
    back to the window you were in. Returns True when the new window was found."""
    if before is None:
        return False
    end = time.time() + timeout
    while time.time() < end:
        now = find()
        new = (now - before) if now is not None else set()
        if new:
            for h in new:
                minimize(h)
            for _ in range(3):  # the browser grabs focus a moment after it opens; take it back until it settles
                if prev:
                    restore(prev)
                pause(0.15)
            return True
        pause(0.05)
    return False


def _top_windows(accept):
    """Handles of visible top-level windows for which accept(title, class_name) is true, or None if not listable."""
    if not IS_WINDOWS:
        return None
    try:
        user32 = ctypes.windll.user32
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        found = []
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def visit(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            n = user32.GetWindowTextLengthW(hwnd)
            title = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, title, n + 1)
            if accept(title.value, cls.value):
                found.append(hwnd)
            return True

        user32.EnumWindows(enum_proc(visit), 0)
        return found
    except Exception:
        return None


def is_app_window(title, cls, part="apple music"):
    """The Apple Music app's own window (not a browser window, a terminal, or this remote's window)."""
    if cls in ("Chrome_WidgetWin_1", "CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass", "CabinetWClass"):
        return False
    return title_is_app(title, part)


def is_music_web_window(title, cls):
    """Brave's app-style Apple Music window. Normal browser windows end in "- Brave" and may hold other tabs, so they
    never count (and are never closed by us)."""
    if cls != "Chrome_WidgetWin_1":
        return False
    t = (title or "").strip()
    return t.lower().startswith("apple music") and not t.lower().endswith("brave")


def find_app_windows():
    return _top_windows(is_app_window) or []


def music_web_windows():
    return _top_windows(is_music_web_window) or []


def close_window(hwnd):
    """Politely ask a window to close (like clicking its X)."""
    try:
        user32 = ctypes.windll.user32
        user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        return bool(user32.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE
    except Exception:
        return False


# --------------------------------------------------------------------------- Windows media session (optional)
class Smtc:
    """Talks to the Apple Music entry in Windows' media controls.
    Needs the optional winrt packages. If they are missing, .ok is False and
    everything falls back to plain media keys."""

    def __init__(self, match):
        self.ok = False
        self.err = ""
        self.match = [m.strip().lower() for m in match.split("|") if m.strip()]
        self.M = None
        self.loop = None
        if not IS_WINDOWS:
            self.err = "not Windows"
            return
        try:
            from winrt.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager as M,
            )
            try:  # these register the list/async types the media API returns
                import winrt.windows.foundation  # noqa: F401
                import winrt.windows.foundation.collections  # noqa: F401
            except Exception:
                pass
        except Exception:
            try:
                from winsdk.windows.media.control import (
                    GlobalSystemMediaTransportControlsSessionManager as M,
                )
            except Exception as e:  # not installed
                self.err = "optional packages not installed (%s)" % e
                return
        self.M = M
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.ok = True

    def _run(self, coro, timeout=4):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _find(self):
        mgr = await self.M.request_async()
        for s in mgr.get_sessions():
            aumid = (s.source_app_user_model_id or "").lower()
            if any(m in aumid for m in self.match):
                return s
        return None

    async def _list(self):
        mgr = await self.M.request_async()
        out = []
        for s in mgr.get_sessions():
            title = ""
            try:
                props = await s.try_get_media_properties_async()
                title = "%s - %s" % (props.artist, props.title)
            except Exception:
                pass
            out.append((s.source_app_user_model_id, title))
        return out

    async def _now(self):
        s = await self._find()
        if s is None:
            return None
        props = await s.try_get_media_properties_async()
        playing = False
        try:
            playing = int(s.get_playback_info().playback_status) == 4  # 4 = Playing
        except Exception:
            pass
        return {
            "title": props.title or "",
            "artist": props.artist or "",
            "album": props.album_title or "",
            "playing": playing,
        }

    async def _act(self, name):
        s = await self._find()
        if s is None:
            return False
        if name == "next":
            return bool(await s.try_skip_next_async())
        if name == "prev":
            return bool(await s.try_skip_previous_async())
        if name == "playpause":
            return bool(await s.try_toggle_play_pause_async())
        return False

    async def _play(self):
        s = await self._find()
        if s is None:
            return False
        return bool(await s.try_play_async())

    def play(self):
        return self._run(self._play())

    def list_sessions(self):
        return self._run(self._list())

    def now(self):
        return self._run(self._now())

    def act(self, name):
        return self._run(self._act(name))


# --------------------------------------------------------------------------- actions
def transport(smtc, name, bridge=None):
    """next / prev / playpause. The browser tab if one is connected, else the Apple Music session, else media keys."""
    if bridge is not None and bridge.connected:
        bridge.send({"type": name})
        return "browser"
    if smtc is not None and smtc.ok:
        try:
            if smtc.act(name):
                return "apple-music"
        except Exception as e:
            log("media session failed (%s), using media key" % e)
    press_key(name)
    return "media-key"


def play_command(smtc):
    """An explicit 'play' for Apple Music: its media session if available, else the media play/pause key."""
    if smtc is not None and smtc.ok:
        try:
            if smtc.play():
                return "apple-music"
        except Exception as e:
            log("media session play failed (%s), using media key" % e)
    press_key("playpause")
    return "media-key"


# ---- pressing the Play button inside the Apple Music window (Windows UI Automation) ----------------
# Needs the small optional package "uiautomation" (pip install uiautomation). It clicks the real Play
# button without moving your mouse and without Apple Music being in front, so a game is never disturbed.

PLAY_NAMES_EXACT = ("play", "play song", "play now", "play album", "play track", "play all")
PLAY_NAMES_SKIP = ("play next", "play last", "playing", "play later", "play radio", "play station")


def uia_module():
    if not IS_WINDOWS:
        return None
    try:
        import uiautomation  # noqa
        return uiautomation
    except Exception:
        return None


def title_is_app(title, part="apple music"):
    """True for the Apple Music app window itself. Not for this remote's own window, whose title also contains the
    words "Apple Music" ("Apple Music Remote"), nor for a terminal window running it."""
    t = _norm(title)
    want = _norm(part)
    if not want or want not in t:
        return False
    return t == want or "remote" not in t and "probe" not in t and "autoplay" not in t


def uia_find_window(auto, title_part="apple music"):
    try:
        tops = auto.GetRootControl().GetChildren()
    except Exception:
        return None
    for w in tops:  # the app's own window is named exactly "Apple Music"
        try:
            if _norm(w.Name) == _norm(title_part):
                return w
        except Exception:
            continue
    for w in tops:
        try:
            if title_is_app(w.Name, title_part) and "CASCADIA" not in (w.ClassName or "") and "Console" not in (w.ClassName or ""):
                return w
        except Exception:
            continue
    return None


def uia_walk(auto, root, max_depth=25, limit=4000):
    n = 0
    for ctrl, depth in auto.WalkControl(root, includeTop=True, maxDepth=max_depth):
        yield ctrl, depth
        n += 1
        if n >= limit:
            return


def pick_play_button(items):
    """items: list of (name, control_type, automation_id) in tree order. Returns the index of the page's own
    Play button (not the player bar at the bottom, which would just resume the old song), or None."""
    exact = None
    loose = None
    for i, (name, ctype, aid) in enumerate(items):
        nm = (name or "").strip().lower()
        if not nm or "button" not in (ctype or "").lower():
            continue
        if (aid or "").startswith("TransportControl"):
            continue
        if any(nm.startswith(x) for x in PLAY_NAMES_SKIP):
            continue
        if (aid or "") == "PlayButtonElement" and exact is None:
            exact = i
        elif nm in PLAY_NAMES_EXACT and loose is None:
            loose = i
    return exact if exact is not None else loose


def _norm(text):
    return " ".join((text or "").lower().replace("\u202f", " ").split())


_ART_RE = re.compile(r"^https://[A-Za-z0-9.\-]+/[A-Za-z0-9/._\-%+~,=@]*$")


def safe_art(url):
    """An artwork link is only used if it is a plain https address (it ends up in an <img> and a CSS url())."""
    url = url if isinstance(url, str) else ""
    return url if 0 < len(url) <= 400 and _ART_RE.match(url) else ""


def title_matches(a, b):
    a, b = _norm(a), _norm(b)
    return bool(a and b and (a == b or a in b or b in a))


def pick_track(items, title):
    """items: list of (name, control_type) in tree order. Finds the list row of the song called `title`.
    Rows are named like "Track 5 Killer Queen 2 minutes, 59 seconds". Returns an index or None."""
    want = _norm(title)
    if not want:
        return None
    base = want.split(" (")[0].strip()
    best = None  # (rank, length, index)
    for i, (name, ctype) in enumerate(items):
        if "listitem" not in (ctype or "").lower():
            continue
        m = re.match(r"^track \d+ (.*?)(?: \d+ (?:hours?|minutes?|seconds?)\b.*)?$", _norm(name))
        if not m:
            continue
        t = m.group(1)
        if t == want:
            rank = 0
        elif t == base:
            rank = 1
        elif t.startswith(want) or want.startswith(t):
            rank = 2
        elif t.startswith(base):
            rank = 3
        else:
            continue
        cand = (rank, len(t), i)
        if best is None or cand < best:
            best = cand
    return best[2] if best else None


def _uia_snapshot(auto, win):
    ctrls = [c for c, _d in uia_walk(auto, win)]
    return ctrls, [(c.Name, c.ControlTypeName, c.AutomationId) for c in ctrls]


def _uia_now_playing(auto, win):
    for c, _d in uia_walk(auto, win):
        if c.AutomationId == "LCD":
            return _norm(c.Name)
    return ""


def _uia_confirm(auto, win, title, wait=3.0):
    base = _norm(title).split(" (")[0].strip()
    deadline = time.time() + wait
    while time.time() < deadline:
        if base and base in _uia_now_playing(auto, win):
            return True
        time.sleep(0.4)
    return False


UIA_METHODS = ("invoke", "default action", "enter", "doubleclick")


def _uia_try(auto, win, ctrl, title, method, window_part):
    """Try ONE way of starting a track row. True when the song's title then shows on the player bar."""
    try:
        if method == "invoke":
            ctrl.GetInvokePattern().Invoke()
        elif method == "default action":
            ctrl.GetLegacyIAccessiblePattern().DoDefaultAction()
        elif method == "enter":
            try:
                ctrl.GetSelectionItemPattern().Select()
            except Exception:
                pass
            ctrl.SetFocus()
            time.sleep(0.2)
            if not wait_for_window(window_part, 2.0):
                return False
            press_vk("enter")
        elif method == "doubleclick":
            old = auto.GetCursorPos()
            ctrl.DoubleClick(simulateMove=False, waitTime=0.1)
            try:
                auto.SetCursorPos(*old)
            except Exception:
                pass
        else:
            return False
    except Exception:
        return False
    return _uia_confirm(auto, win, title, wait=3.0 if method == "doubleclick" else 1.5)


def _uia_start_track(auto, win, ctrl, title, window_part="apple music", prefer=None):
    """Make Apple Music play one track row. Quietest way first (no mouse, no keys), then Enter, then a double-click.
    Each attempt is checked against the player bar, so a way that does nothing is skipped. Returns the name of the
    way that worked (so it can be remembered and tried first next time), or None."""
    try:
        ctrl.GetScrollItemPattern().ScrollIntoView()
    except Exception:
        pass
    order = ([prefer] if prefer in UIA_METHODS else []) + [m for m in UIA_METHODS if m != prefer]
    for method in order:
        if _uia_try(auto, win, ctrl, title, method, window_part):
            log("Started the song (%s)" % method)
            return method
    return None


def uia_press_play(cfg, title=None, timeout=10.0, fallback_after=5.0):
    """Start the song in the Apple Music window: its own row when we know the title, otherwise the page's Play
    button. Returns True if something was pressed."""
    auto = uia_module()
    if auto is None:
        log("Play button step needs:  pip install uiautomation   (see README)")
        return False
    start = time.time()
    deadline = start + timeout
    part = cfg.get("window_title", "apple music")
    with auto.UIAutomationInitializerInThread():
        while time.time() < deadline:
            win = uia_find_window(auto, part)
            if win is not None:
                ctrls, items = _uia_snapshot(auto, win)
                if title:
                    ti = pick_track(items_for_tracks(ctrls), title)
                    if ti is not None:
                        got = _uia_start_track(auto, win, ctrls[ti], title, part, cfg.get("uia_method"))
                        if got:
                            if got != cfg.get("uia_method"):
                                cfg["uia_method"] = got  # remember: next time this way goes first (much faster)
                                try:
                                    save_config_values({"uia_method": got})
                                except Exception:
                                    pass
                            return True
                        log("Could not start the song's row; trying the page's Play button")
                    elif time.time() - start < fallback_after:
                        time.sleep(0.4)  # the new song page may still be loading: wait for the row
                        continue
                idx = pick_play_button(items)
                if idx is not None:
                    ctrl = ctrls[idx]
                    try:
                        ctrl.GetInvokePattern().Invoke()
                        log('Pressed the "%s" button in Apple Music' % ctrl.Name)
                        return True
                    except Exception as e:
                        log("Found the Play button but could not press it: %s" % e)
                        return False
            time.sleep(0.4)
    log("Could not find the song or a Play button in the Apple Music window")
    return False


def items_for_tracks(ctrls):
    return [(c.Name, c.ControlTypeName) for c in ctrls]


def uia_dump(path, cfg):
    """Write every button/control of the Apple Music window to a text file (for troubleshooting)."""
    auto = uia_module()
    if auto is None:
        return None
    with auto.UIAutomationInitializerInThread():
        win = uia_find_window(auto, cfg.get("window_title", "apple music"))
        if win is None:
            return False
        lines = ["Window: %s" % win.Name]
        for ctrl, depth in uia_walk(auto, win):
            try:
                lines.append("%s%s | name=%r | id=%r | class=%r" % (
                    "  " * min(depth, 20), ctrl.ControlTypeName, ctrl.Name, ctrl.AutomationId, ctrl.ClassName))
            except Exception:
                continue
        Path(path).write_text("\n".join(lines), encoding="utf-8")
        return len(lines)


def wait_for_window(title_part, timeout, poll=0.25):
    """True once the window in front has title_part in its title."""
    if not IS_WINDOWS:
        return True
    want = (title_part or "").lower()
    end = time.time() + timeout
    while True:
        if title_is_app(foreground_title(), want):
            return True
        if time.time() >= end:
            return False
        time.sleep(poll)


def send_after_open(cfg, smtc, keys, prev_hwnd, current=lambda: True, wait=6.0, title=None):
    """After a song link opened in the app: give it a moment, make sure Apple Music is the window in front
    (so no key ever reaches your game), press the keys, then hand the screen back."""
    if not keys:
        return False
    delay = float(cfg.get("after_open_delay", 2.5))
    time.sleep(min(delay, 1.0) if keys == ["uia"] else delay)  # the uia step waits for the page by itself
    if not current():
        return False
    if any(k not in NO_FOCUS_KEYS for k in keys):
        if not wait_for_window(cfg.get("window_title", "apple music"), wait):
            log('Apple Music is not the window in front (it is "%s"); not sending keys' % foreground_title())
            return False
    for k in keys:
        if not current():
            return False
        if k == "play":
            play_command(smtc)
        elif k == "uia":
            uia_press_play(cfg, title)
        elif k == "playpause":
            press_key("playpause")
        else:
            press_vk(k)
        time.sleep(0.35)
    if cfg.get("restore_focus", True) and prev_hwnd and current():
        time.sleep(0.3)
        set_foreground(prev_hwnd)
    return True


def run_after_open(*args, **kwargs):
    try:
        send_after_open(*args, **kwargs)
    except Exception as e:  # never let a helper thread crash anything
        log("after-open step failed: %r" % e)


def start_apple_music_app(cfg):
    """Start the Apple Music app (if it is not running) and give the screen back to what you were in (your game)."""
    prev = get_foreground()
    if not IS_WINDOWS:
        log("[dry-run] start the Apple Music app")
        return True
    try:
        os.startfile("music://")
    except OSError as e:
        log("could not start the Apple Music app: %s" % e)
        return False
    if cfg.get("restore_focus", True) and prev:
        def back():
            time.sleep(2.5)
            set_foreground(prev)
        threading.Thread(target=back, daemon=True).start()
    return True


MUSIC_WEB_URL = "https://music.apple.com/"


def brave_path(env=os.environ.get):
    for root in (env("ProgramFiles"), env("ProgramFiles(x86)"), env("LocalAppData")):
        if root:
            p = os.path.join(root, "BraveSoftware", "Brave-Browser", "Application", "brave.exe")
            if os.path.isfile(p):
                return p
    return ""


def brave_args(exe, cfg):
    """The command that opens Apple Music in Brave. With "dedicated_profile" Brave gets its own profile folder and the
    helper extension is loaded for it, so nothing has to be added by hand (the Apple ID is typed once in that window)."""
    args = [exe, "--autoplay-policy=no-user-gesture-required"]
    if cfg.get("dedicated_profile"):
        args += ["--user-data-dir=" + str(DATA_DIR / "brave-profile"), "--load-extension=" + str(EXT_DIR),
                 "--no-first-run", "--no-default-browser-check"]
    return args + ["--app=" + MUSIC_WEB_URL]


def launch_music_web(cfg):
    """Open Apple Music in Brave as its own app-style window (the helper extension then connects),
    and give the screen back to what you were in (your game)."""
    prev = get_foreground()
    if not IS_WINDOWS:
        log("[dry-run] open Apple Music in Brave")
        return True
    exe = brave_path()
    before = browser_windows()
    try:
        if exe:
            subprocess.Popen(brave_args(exe, cfg), close_fds=True)
        else:
            os.startfile(MUSIC_WEB_URL)  # Brave not found: the default browser
    except OSError as e:
        log("could not open Apple Music in the browser: %s" % e)
        return False
    def background():
        found = hide_new_window(before, prev if cfg.get("restore_focus", True) else 0)
        if not found and cfg.get("restore_focus", True) and prev:
            time.sleep(2.0)  # could not see the new window: at least hand the screen back
            set_foreground(prev)
    threading.Thread(target=background, daemon=True).start()
    return True


def valid_apple_url(u):
    if not isinstance(u, str) or len(u) > 500 or len(u) < 20:
        return False
    if any(ord(c) < 33 or ord(c) > 126 for c in u) or '"' in u or "<" in u or ">" in u:
        return False
    try:
        p = urllib.parse.urlparse(u)
    except ValueError:
        return False
    return p.scheme == "https" and (p.hostname or "").lower() in ALLOWED_HOSTS


def open_on_pc(url, mode):
    """Open an Apple Music link on this PC. Returns how it was opened."""
    if not valid_apple_url(url):
        raise ValueError("not an Apple Music link")
    host = urllib.parse.urlparse(url).hostname.lower()
    use_app = mode == "music" and host == "music.apple.com"
    app_url = "music://" + url[len("https://"):]
    if not IS_WINDOWS:
        log("[dry-run] open %s" % (app_url if use_app else url))
        return "music" if use_app else "https"
    if use_app:
        try:
            os.startfile(app_url)
            return "music"
        except OSError as e:
            log("music:// failed (%s), opening in browser" % e)
    os.startfile(url)
    return "https"


# --------------------------------------------------------------------------- search
CACHE = collections.OrderedDict()  # trackId -> song info + link, so the phone never supplies a link to open
CACHE_LOCK = threading.Lock()


def remember(track_id, song):
    with CACHE_LOCK:
        CACHE[track_id] = song
        CACHE.move_to_end(track_id)
        while len(CACHE) > 500:
            CACHE.popitem(last=False)


def recall(track_id):
    with CACHE_LOCK:
        song = CACHE.get(str(track_id))
        return dict(song) if song else None


def itunes_search(term, country, limit=25):
    qs = urllib.parse.urlencode(
        {"term": term, "media": "music", "entity": "song", "limit": limit, "country": country}
    )
    req = urllib.request.Request(
        ITUNES_SEARCH_URL + "?" + qs, headers={"User-Agent": "AppleMusicRemote/1.0"}
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise RuntimeError("Apple search is rate-limiting, wait a few seconds")
        raise RuntimeError("Apple search error %s" % e.code)
    except (urllib.error.URLError, socket.timeout, TimeoutError):
        raise RuntimeError("Could not reach Apple search (is the PC online?)")
    out = []
    for it in data.get("results", []):
        url = it.get("trackViewUrl") or ""
        tid = it.get("trackId")
        if it.get("kind") != "song" or tid is None or not valid_apple_url(url):
            continue
        tid = str(tid)
        art = it.get("artworkUrl100") or ""
        song = {
            "id": tid,
            "title": it.get("trackName") or "",
            "artist": it.get("artistName") or "",
            "album": it.get("collectionName") or "",
            "album_id": str(it.get("collectionId") or ""),
            "artist_id": str(it.get("artistId") or ""),
            "art": art if art.startswith("https://") else "",
        }
        remember(tid, dict(song, url=url))
        out.append(song)
    return out


# --------------------------------------------------------------------------- albums
def fetch_json(url, what="Apple"):
    req = urllib.request.Request(url, headers={"User-Agent": "AppleMusicRemote/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise RuntimeError("%s is rate-limiting, wait a few seconds" % what)
        raise RuntimeError("%s error %s" % (what, e.code))
    except (urllib.error.URLError, socket.timeout, TimeoutError, ValueError):
        raise RuntimeError("Could not reach %s (is the PC online?)" % what)


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def album_from_itunes(it):
    """An album dict from an iTunes 'collection' result, or None when it is not a normal music album."""
    cid, url = it.get("collectionId"), it.get("collectionViewUrl") or ""
    if cid is None or it.get("wrapperType") != "collection" or not valid_apple_url(url):
        return None
    art = it.get("artworkUrl100") or ""
    return {"id": str(cid), "title": it.get("collectionName") or "", "artist": it.get("artistName") or "",
            "artist_id": str(it.get("artistId") or ""), "art": art if art.startswith("https://") else "",
            "year": str(it.get("releaseDate") or "")[:4], "genre": it.get("primaryGenreName") or "",
            "count": int(it.get("trackCount") or 0), "url": url}


def search_albums(term, country, limit=25):
    qs = urllib.parse.urlencode({"term": term, "media": "music", "entity": "album", "limit": limit, "country": country})
    data = fetch_json(ITUNES_SEARCH_URL + "?" + qs, "Apple search")
    out, seen = [], set()
    for it in data.get("results", []):
        a = album_from_itunes(it)
        if a and a["id"] not in seen:
            seen.add(a["id"])
            out.append(a)
    return out


def _track_from_itunes(it, album):
    url, tid = it.get("trackViewUrl") or "", it.get("trackId")
    if it.get("kind") != "song" or tid is None or not valid_apple_url(url):
        return None
    art = it.get("artworkUrl100") or ""
    return {"id": str(tid), "title": it.get("trackName") or "", "artist": it.get("artistName") or "",
            "art": art if art.startswith("https://") else album.get("art", ""), "url": url,
            "n": int(it.get("trackNumber") or 0), "disc": int(it.get("discNumber") or 1),
            "ms": int(it.get("trackTimeMillis") or 0), "album": album["title"], "album_id": album["id"],
            "artist_id": str(it.get("artistId") or "")}


ALBUM_CACHE = collections.OrderedDict()  # (country, album id) -> (time, album, songs)


def lookup_album(cid, country, now=time.time):
    """(album, songs) for an Apple Music album id: the album's details and its tracks in order."""
    key = (country, str(cid))
    with CACHE_LOCK:
        hit = ALBUM_CACHE.get(key)
        if hit and now() - hit[0] < ALBUM_TTL:
            ALBUM_CACHE.move_to_end(key)
            return dict(hit[1]), [dict(x) for x in hit[2]]
    qs = urllib.parse.urlencode({"id": cid, "entity": "song", "country": country, "limit": 200})
    data = fetch_json(ITUNES_LOOKUP_URL + "?" + qs, "Apple")
    items = data.get("results", [])
    album = next((album_from_itunes(i) for i in items if i.get("wrapperType") == "collection"), None)
    if album is None:
        raise KeyError("That album could not be found")
    head = next(i for i in items if i.get("wrapperType") == "collection")
    album["date"] = str(head.get("releaseDate") or "")[:10]
    album["copyright"] = str(head.get("copyright") or "")[:200]
    songs = [t for t in (_track_from_itunes(i, album) for i in items) if t]
    songs.sort(key=lambda t: (t["disc"], t["n"]))
    album["count"] = len(songs) or album["count"]
    album["ms"] = sum(t["ms"] for t in songs)
    for t in songs:
        remember(t["id"], dict(t))
    with CACHE_LOCK:
        ALBUM_CACHE[key] = (now(), album, songs)
        while len(ALBUM_CACHE) > 60:
            ALBUM_CACHE.popitem(last=False)
    return dict(album), [dict(x) for x in songs]


def cached_album(aid):
    """An album opened earlier (any country), for playing it without asking Apple again."""
    with CACHE_LOCK:
        for (_, cid), (_, album, songs) in ALBUM_CACHE.items():
            if cid == str(aid):
                return dict(album), [dict(x) for x in songs]
    return None


def lookup_artist(aid, country):
    """An artist's albums (newest first) and a few of their top songs."""
    qs = urllib.parse.urlencode({"id": aid, "entity": "album", "country": country, "limit": 60})
    data = fetch_json(ITUNES_LOOKUP_URL + "?" + qs, "Apple")
    items = data.get("results", [])
    head = next((i for i in items if i.get("wrapperType") == "artist"), None)
    if head is None:
        raise KeyError("That artist could not be found")
    albums = [a for a in (album_from_itunes(i) for i in items) if a]
    albums.sort(key=lambda a: a["year"], reverse=True)
    songs = []
    try:
        qs = urllib.parse.urlencode({"id": aid, "entity": "song", "country": country, "limit": 10})
        for i in fetch_json(ITUNES_LOOKUP_URL + "?" + qs, "Apple").get("results", []):
            if i.get("wrapperType") == "track" and i.get("kind") == "song" and valid_apple_url(i.get("trackViewUrl") or ""):
                art = i.get("artworkUrl100") or ""
                sg = {"id": str(i["trackId"]), "title": i.get("trackName") or "", "artist": i.get("artistName") or "",
                      "album": i.get("collectionName") or "", "album_id": str(i.get("collectionId") or ""),
                      "artist_id": str(aid), "art": art if art.startswith("https://") else ""}
                remember(sg["id"], dict(sg, url=i["trackViewUrl"]))
                songs.append(sg)
    except RuntimeError:
        pass  # the albums are enough
    return {"id": str(aid), "name": head.get("artistName") or "", "genre": head.get("primaryGenreName") or ""}, albums, songs


ALBUM_CHART_CACHE = {}


def album_charts(country, limit=25, now=time.time):
    """Apple's 'most played' albums for a country."""
    hit = ALBUM_CHART_CACHE.get(country)
    if hit and now() - hit[0] < GENRE_TTL:
        return [dict(x) for x in hit[1]]
    data = fetch_json(ALBUM_CHARTS_URL.format(country=country, n=limit), "Apple charts")
    out = []
    for it in (data.get("feed") or {}).get("results", []):
        url, aid = it.get("url") or "", str(it.get("id") or "")
        if not aid.isdigit() or not valid_apple_url(url):
            continue
        art = it.get("artworkUrl100") or ""
        out.append({"id": aid, "title": it.get("name") or "", "artist": it.get("artistName") or "", "artist_id": "",
                    "art": art if art.startswith("https://") else "", "year": str(it.get("releaseDate") or "")[:4],
                    "genre": "", "count": 0, "url": url})
    ALBUM_CHART_CACHE[country] = (now(), [dict(x) for x in out])
    return out


def genre_albums(country, gid, limit=20, now=time.time):
    """Apple's top albums in one genre."""
    if gid not in {g for _, g in GENRES}:
        raise KeyError("Unknown genre")
    key = ("albums", country, gid)
    hit = GENRE_CACHE.get(key)
    if hit and now() - hit[0] < GENRE_TTL:
        return [dict(x) for x in hit[1]]
    data = fetch_json(GENRE_ALBUMS_URL.format(country=country, n=limit, gid=gid), "Apple charts")
    entries = (data.get("feed") or {}).get("entry") or []
    if isinstance(entries, dict):
        entries = [entries]
    out = []
    for e in entries:
        try:
            aid = str(e["id"]["attributes"]["im:id"])
            url = e["id"]["label"]
            imgs = [i.get("label", "") for i in e.get("im:image", [])]
            art = re.sub(r"/\d+x\d+bb\.(png|jpg)$", "/100x100bb.jpg", imgs[-1]) if imgs else ""
            alb = {"id": aid, "title": e["im:name"]["label"], "artist": e["im:artist"]["label"], "artist_id": "",
                   "art": art if art.startswith("https://") else "", "year": "", "genre": "", "count": 0, "url": url}
        except (KeyError, TypeError, AttributeError):
            continue
        if aid.isdigit() and valid_apple_url(url):
            out.append(alb)
    GENRE_CACHE[key] = (now(), [dict(x) for x in out])
    return out


ALBUM_RECS_CACHE = {}


def album_recommendations(country, liked, played, owned, force=False, now=time.time, rng=random):
    """Albums by the artists you like and play most (not ones already in your library). Returns (albums, reason)."""
    weight = {}
    for sg, w in [(x, 2) for x in liked] + [(x, 1) for x in played]:
        a = (sg.get("artist") or "").strip()
        if a:
            weight[a] = weight.get(a, 0) + w
    top = sorted(weight, key=lambda a: -weight[a])[:6]
    if not top:
        return [], ""
    key = (country, tuple(top), tuple(sorted(owned)))
    hit = ALBUM_RECS_CACHE.get(key)
    if hit and not force and now() - hit[0] < RECS_TTL:
        return hit[1], hit[2]
    pick = top[:2] + rng.sample(top[2:], min(1, len(top[2:])))
    lists = []
    for a in pick:
        try:
            lists.append([x for x in search_albums(a, country, 10) if x["id"] not in owned and _norm(a) in _norm(x["artist"])])
        except RuntimeError:
            continue
    out, seen = [], set()
    for i in range(10):
        for lst in lists:
            if i < len(lst) and lst[i]["id"] not in seen:
                seen.add(lst[i]["id"])
                out.append(lst[i])
    out = out[:12]
    reason = "More from " + ", ".join(pick[:3]) if out else ""
    ALBUM_RECS_CACHE[key] = (now(), out, reason)
    return out, reason


SONG_LOOKUPS = {}  # (title, artist) -> (expires, song or None): songs Apple Music started by itself, found by search
SONG_PENDING = set()


def find_song_for(title, artist, country):
    """The song (id + artwork) behind a title Apple Music is playing that we did not start ourselves, for example the next
    song of an album. The first call starts a background search and returns None; later calls return the answer."""
    key = (_norm(title), _norm(artist))
    now = time.time()
    with CACHE_LOCK:
        hit = SONG_LOOKUPS.get(key)
        if hit and hit[0] > now:
            return hit[1]
        if key in SONG_PENDING or not key[0]:
            return None
        SONG_PENDING.add(key)

    def work():
        found, ttl = None, 600
        try:
            for sg in itunes_search("%s %s" % (title, artist), country, limit=8):
                same_artist = not key[1] or key[1] in _norm(sg["artist"]) or _norm(sg["artist"]) in key[1]
                if title_matches(sg["title"], title) and same_artist:
                    found = sg
                    break
        except Exception as e:  # noqa: BLE001 - offline or rate-limited: try again in a minute
            log("artwork lookup failed: %s" % e)
            ttl = 60
        with CACHE_LOCK:
            SONG_LOOKUPS[key] = (time.time() + ttl, found)
            SONG_PENDING.discard(key)
            while len(SONG_LOOKUPS) > 300:
                SONG_LOOKUPS.pop(next(iter(SONG_LOOKUPS)))
    threading.Thread(target=work, daemon=True).start()
    return None


# --------------------------------------------------------------------------- auth
class Auth:
    def __init__(self, pin):
        self.pin = pin.encode("utf-8")
        self.fails = []
        self.lock = threading.Lock()
        self.last_phone = 0.0  # when a phone or tablet last gave the right PIN (the control panel does not count)

    def check(self, supplied, phone=True):
        now = time.time()
        with self.lock:
            self.fails = [t for t in self.fails if now - t < 60]
            if len(self.fails) >= 8:
                return 429
            if hmac.compare_digest(supplied.encode("utf-8", "ignore"), self.pin):
                if phone:
                    self.last_phone = now
                return 200
            self.fails.append(now)
            return 401


# --------------------------------------------------------------------------- queue
class SongQueue:
    """The remote's own play queue (Apple Music for Windows exposes no queue of its own)."""

    def __init__(self, limit=QUEUE_MAX):
        self.items = []
        self.limit = limit
        self.counter = 0
        self.lock = threading.Lock()

    def __len__(self):
        with self.lock:
            return len(self.items)

    def add(self, song, front=False):
        """song: dict with id/title/artist/art/url. Returns (position starting at 1, new length)."""
        with self.lock:
            if len(self.items) >= self.limit:
                raise ValueError("Queue is full (%d songs)" % self.limit)
            self.counter += 1
            item = dict(song, qid=self.counter)
            if front:
                self.items.insert(0, item)
                return 1, len(self.items)
            self.items.append(item)
            return len(self.items), len(self.items)

    def pop_first(self):
        with self.lock:
            return self.items.pop(0) if self.items else None

    def take(self, qid):
        """Remove and return (index, item) for qid, or None."""
        with self.lock:
            for i, it in enumerate(self.items):
                if it["qid"] == qid:
                    return i, self.items.pop(i)
        return None

    def restore(self, index, item):
        with self.lock:
            self.items.insert(min(index, len(self.items)), item)

    def remove(self, qid):
        return self.take(qid) is not None

    def clear(self):
        with self.lock:
            n = len(self.items)
            self.items.clear()
            return n

    def snapshot(self):
        with self.lock:
            return [
                {k: it.get(k, "") for k in ("qid", "id", "title", "artist", "art")}
                for it in self.items
            ]


class Playlists:
    """Named song lists saved in playlists.json next to the script (so they survive restarts)."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.lock = threading.RLock()
        self.items = []  # [{"id": int, "name": str, "songs": [song dicts]}]
        self.next_id = 1
        self._load()
        self._ensure_liked()

    def _ensure_liked(self):
        liked = [pl for pl in self.items if pl["id"] == LIKED_ID]
        if liked:
            liked[0]["name"] = LIKED_NAME
            self.items.remove(liked[0])
            self.items.insert(0, liked[0])
        else:
            self.items.insert(0, {"id": LIKED_ID, "name": LIKED_NAME, "songs": []})
        for pl in self.items:
            for sg in pl["songs"]:
                remember(sg["id"], dict(sg))

    # -- storage
    def _load(self):
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            items = []
            for pl in data["playlists"]:
                songs = []
                for sg in pl["songs"]:
                    if str(sg.get("id") or "") and valid_apple_url(sg.get("url") or ""):
                        songs.append({k: str(sg.get(k) or "") for k in SONG_KEYS})
                items.append({"id": int(pl["id"]), "name": str(pl["name"])[:60], "songs": songs[:PLAYLIST_SONGS]})
            self.items = items[:PLAYLIST_MAX + 1]
            self.next_id = max([int(data.get("next_id") or 1)] + [i["id"] + 1 for i in items])
        except Exception as e:
            log("playlists.json could not be read (%r); starting with no playlists" % (e,))
            try:
                self.path.replace(self.path.with_name(self.path.name + ".bad"))
            except OSError:
                pass
            self.items, self.next_id = [], 1

    def _save(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps({"next_id": self.next_id, "playlists": self.items}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log("could not save playlists: %r" % (e,))

    # -- helpers
    def _find(self, pid):
        for pl in self.items:
            if pl["id"] == pid:
                return pl
        raise KeyError("That playlist no longer exists")

    @staticmethod
    def clean_name(name):
        name = " ".join(str(name or "").split())
        if not name or len(name) > 60 or any(ord(c) < 32 for c in name):
            raise ValueError("Give the playlist a name (up to 60 characters)")
        return name

    def _unique(self, name, skip=None):
        for pl in self.items:
            if pl["id"] != skip and pl["name"].lower() == name.lower():
                raise ValueError("You already have a playlist called “%s”" % pl["name"])

    # -- reading
    def summaries(self):
        with self.lock:
            return [{"id": pl["id"], "name": pl["name"], "count": len(pl["songs"]), "special": pl["id"] == LIKED_ID,
                     "art": [sg["art"] for sg in pl["songs"] if sg["art"]][:4]} for pl in self.items]

    def get(self, pid):
        """A copy of one playlist, or None."""
        with self.lock:
            try:
                pl = self._find(pid)
            except KeyError:
                return None
            return {"id": pl["id"], "name": pl["name"], "songs": [dict(sg) for sg in pl["songs"]]}

    # -- changing
    def create(self, name):
        name = self.clean_name(name)
        with self.lock:
            if len(self.items) - 1 >= PLAYLIST_MAX:
                raise ValueError("You have %d playlists, delete one first" % PLAYLIST_MAX)
            self._unique(name)
            pl = {"id": self.next_id, "name": name, "songs": []}
            self.next_id += 1
            self.items.append(pl)
            self._save()
            return {"id": pl["id"], "name": name, "count": 0}

    def rename(self, pid, name):
        name = self.clean_name(name)
        if pid == LIKED_ID:
            raise ValueError("Liked Songs can't be renamed")
        with self.lock:
            pl = self._find(pid)
            self._unique(name, skip=pid)
            pl["name"] = name
            self._save()

    def delete(self, pid):
        if pid == LIKED_ID:
            raise ValueError("Liked Songs can't be deleted")
        with self.lock:
            pl = self._find(pid)
            self.items.remove(pl)
            self._save()

    def add(self, pid, song):
        """Returns True when added, False when the song was already in it."""
        with self.lock:
            pl = self._find(pid)
            if any(sg["id"] == song["id"] for sg in pl["songs"]):
                return False
            if len(pl["songs"]) >= PLAYLIST_SONGS:
                raise ValueError("That playlist is full (%d songs)" % PLAYLIST_SONGS)
            entry = {k: str(song.get(k) or "") for k in SONG_KEYS}
            if pid == LIKED_ID:  # newest like first, like Apple Music's favorites
                pl["songs"].insert(0, entry)
            else:
                pl["songs"].append(entry)
            remember(entry["id"], dict(entry))
            self._save()
            return True

    def liked_ids(self):
        with self.lock:
            return [sg["id"] for sg in self._find(LIKED_ID)["songs"]]

    def toggle_like(self, song):
        """Like the song, or unlike it if it is already liked. Returns True when it is liked afterwards."""
        sid = str(song["id"])
        with self.lock:
            if sid in self.liked_ids():
                self.remove(LIKED_ID, sid)
                return False
            self.add(LIKED_ID, song)
            return True

    def remove(self, pid, song_id):
        with self.lock:
            pl = self._find(pid)
            for i, sg in enumerate(pl["songs"]):
                if sg["id"] == str(song_id):
                    del pl["songs"][i]
                    self._save()
                    return
            raise KeyError("That song is already gone")

    def move(self, pid, song_id, delta):
        with self.lock:
            pl = self._find(pid)
            songs = pl["songs"]
            for i, sg in enumerate(songs):
                if sg["id"] == str(song_id):
                    j = max(0, min(len(songs) - 1, i + delta))
                    songs.insert(j, songs.pop(i))
                    self._save()
                    return j
            raise KeyError("That song is already gone")


class History:
    """Songs you chose from search results (the 'Recently Searched' list) and songs you played (used for Home).
    Saved in history.json."""

    KEYS = SONG_KEYS

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.lock = threading.Lock()
        self.picks = []
        self.played = []
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.picks = self._clean(data.get("picks", []))[:HISTORY_PICKS]
                self.played = self._clean(data.get("played", []))[:HISTORY_PLAYED]
            except Exception as e:
                log("history.json could not be read (%r); starting empty" % (e,))
        for sg in self.picks + self.played:
            remember(sg["id"], dict(sg))  # so they can be played by id after a restart

    @classmethod
    def _clean(cls, songs):
        out = []
        for sg in songs:
            if isinstance(sg, dict) and str(sg.get("id") or "") and valid_apple_url(sg.get("url") or ""):
                out.append({k: str(sg.get(k) or "") for k in cls.KEYS})
        return out

    def _save(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps({"picks": self.picks, "played": self.played}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log("could not save history: %r" % (e,))

    def _add(self, lst, song, limit):
        entry = {k: str(song.get(k) or "") for k in self.KEYS}
        if not entry["id"]:
            return
        with self.lock:
            lst[:] = [x for x in lst if x["id"] != entry["id"]]
            lst.insert(0, entry)
            del lst[limit:]
            self._save()

    def add_pick(self, song):
        self._add(self.picks, song, HISTORY_PICKS)

    def remove_pick(self, song_id):
        with self.lock:
            self.picks[:] = [x for x in self.picks if x["id"] != str(song_id)]
            self._save()

    def clear_picks(self):
        with self.lock:
            self.picks.clear()
            self._save()

    def recent_picks(self):
        with self.lock:
            return [dict(x) for x in self.picks]

    def add_played(self, song):
        self._add(self.played, song, HISTORY_PLAYED)

    def recent_played(self, n=10):
        with self.lock:
            return [dict(x) for x in self.played[:n]]


def country_code(cfg):
    c = str(cfg.get("country") or "").lower()
    return c if len(c) == 2 and c.isalpha() else "us"


def charts(country, limit=25):
    """Apple's public 'most played' chart for a country, as song dicts."""
    req = urllib.request.Request(CHARTS_URL.format(country=country, n=limit), headers={"User-Agent": "AppleMusicRemote/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError("Apple charts error %s" % e.code)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ValueError):
        raise RuntimeError("Could not reach Apple charts (is the PC online?)")
    out = []
    for it in (data.get("feed") or {}).get("results", []):
        url, tid = it.get("url") or "", str(it.get("id") or "")
        if not tid or not valid_apple_url(url):
            continue
        art = it.get("artworkUrl100") or ""
        song = {"id": tid, "title": it.get("name") or "", "artist": it.get("artistName") or "", "album": "",
                "art": art if art.startswith("https://") else ""}
        remember(tid, dict(song, url=url))
        out.append(song)
    return out


def genre_list(country):
    """The genres in the order to show them: the one most local to the country first."""
    first = GENRE_FIRST.get(country)
    items = [{"id": gid, "name": name} for name, gid in GENRES]
    items.sort(key=lambda g: g["name"] != first)  # stable: only moves the local genre to the front
    return items


GENRE_CACHE = {}


def genre_songs(country, gid, limit=20, now=time.time):
    """Apple's top songs in one genre, as song dicts."""
    if gid not in {g for _, g in GENRES}:
        raise KeyError("Unknown genre")
    key = (country, gid)
    hit = GENRE_CACHE.get(key)
    if hit and now() - hit[0] < GENRE_TTL:
        return [dict(x) for x in hit[1]]
    req = urllib.request.Request(GENRE_URL.format(country=country, n=limit, gid=gid), headers={"User-Agent": "AppleMusicRemote/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError("Apple charts error %s" % e.code)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ValueError):
        raise RuntimeError("Could not reach Apple charts (is the PC online?)")
    entries = (data.get("feed") or {}).get("entry") or []
    if isinstance(entries, dict):
        entries = [entries]
    out = []
    for e in entries:
        try:
            links = e["link"] if isinstance(e["link"], list) else [e["link"]]
            href = next(l["attributes"]["href"] for l in links if l["attributes"].get("rel") == "alternate")
            tid = (urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("i") or [""])[0]
            if not tid.isdigit() or not valid_apple_url(href):
                continue
            imgs = [i.get("label", "") for i in e.get("im:image", [])]
            art = re.sub(r"/\d+x\d+bb\.(png|jpg)$", "/100x100bb.jpg", imgs[-1]) if imgs else ""
            song = {"id": tid, "title": e["im:name"]["label"], "artist": e["im:artist"]["label"], "album": "",
                    "art": art if art.startswith("https://") else ""}
        except (KeyError, StopIteration, TypeError, AttributeError):
            continue
        remember(tid, dict(song, url=href))
        out.append(song)
    GENRE_CACHE[key] = (now(), [dict(x) for x in out])
    return out


RECS_CACHE = {}


def recommendations(country, liked, played, force=False, now=time.time, rng=random):
    """Songs to try: more by the artists you like and play most, else Apple's chart. Returns (songs, reason)."""
    weight = {}
    for sg, w in [(x, 2) for x in liked] + [(x, 1) for x in played]:
        a = (sg.get("artist") or "").strip()
        if a:
            weight[a] = weight.get(a, 0) + w
    top = sorted(weight, key=lambda a: -weight[a])[:6]
    key = (country, tuple(top))
    hit = RECS_CACHE.get(key)
    if hit and not force and now() - hit[0] < RECS_TTL:
        return hit[1], hit[2]
    known = {x["id"] for x in liked} | {x["id"] for x in played[:HISTORY_PLAYED]}
    pick = top[:2] + rng.sample(top[2:], min(1, len(top[2:])))
    lists = []
    for a in pick:
        try:
            lists.append([x for x in itunes_search(a, country, 10) if x["id"] not in known])
        except RuntimeError:
            continue
    out, seen = [], set()
    for i in range(10):  # take turns between artists so one does not fill the whole list
        for lst in lists:
            if i < len(lst) and lst[i]["id"] not in seen:
                seen.add(lst[i]["id"])
                out.append(lst[i])
    if out:
        reason = "Because you like " + ", ".join(pick[:3])
    else:
        out = [x for x in charts(country, 25) if x["id"] not in known]
        reason = "Popular right now"
    out = out[:20]
    RECS_CACHE[key] = (now(), out, reason)
    return out, reason


class Albums:
    """Albums added to the library, saved in albums.json with their tracks (so they open and play without internet)."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.lock = threading.RLock()
        self.items = []  # newest first: {"id", "title", "artist", ..., "songs": [...]}
        self._load()

    @staticmethod
    def _clean_song(sg):
        out = {k: str(sg.get(k) or "") for k in ("id", "title", "artist", "art", "url", "album", "album_id", "artist_id")}
        for k in ("n", "disc", "ms"):
            out[k] = _int(sg.get(k))
        return out

    def _load(self):
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            items = []
            for al in data["albums"]:
                songs = [self._clean_song(sg) for sg in al["songs"] if str(sg.get("id") or "") and valid_apple_url(sg.get("url") or "")]
                meta = {k: str(al.get(k) or "") for k in ALBUM_KEYS}
                meta.update(count=len(songs), ms=_int(al.get("ms")), added=float(al.get("added") or 0), songs=songs)
                if meta["id"]:
                    items.append(meta)
            self.items = items[:ALBUMS_MAX]
        except Exception as e:  # noqa: BLE001
            log("albums.json could not be read (%r); starting with no albums" % (e,))
            try:
                self.path.replace(self.path.with_name(self.path.name + ".bad"))
            except OSError:
                pass
            self.items = []
        for al in self.items:
            for sg in al["songs"]:
                remember(sg["id"], dict(sg))

    def _save(self):
        if not self.path:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"albums": self.items}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            log("could not save albums: %r" % (e,))

    def ids(self):
        with self.lock:
            return [a["id"] for a in self.items]

    def get(self, aid):
        """(album meta, songs) or None."""
        with self.lock:
            for a in self.items:
                if a["id"] == str(aid):
                    meta = {k: v for k, v in a.items() if k != "songs"}
                    return meta, [dict(sg) for sg in a["songs"]]
        return None

    def add(self, album, songs):
        """Returns False when it was already there."""
        with self.lock:
            if str(album["id"]) in self.ids():
                return False
            if len(self.items) >= ALBUMS_MAX:
                raise ValueError("Your library is full (%d albums)" % ALBUMS_MAX)
            meta = {k: str(album.get(k) or "") for k in ALBUM_KEYS}
            clean = [self._clean_song(sg) for sg in songs]
            meta.update(count=len(clean), ms=_int(album.get("ms")), added=time.time(), songs=clean)
            self.items.insert(0, meta)
            self._save()
            return True

    def remove(self, aid):
        with self.lock:
            before = len(self.items)
            self.items = [a for a in self.items if a["id"] != str(aid)]
            changed = len(self.items) != before
            if changed:
                self._save()
            return changed

    def summaries(self):
        with self.lock:
            return [{k: v for k, v in a.items() if k != "songs"} for a in self.items]


class UserError(Exception):
    """A problem whose text is meant for the person holding the phone."""


class WebBridge:
    """Talks to the browser extension. The extension asks for commands (long poll) and reports what is playing.
    Songs then play inside a music.apple.com tab, so no Apple Music window ever comes to the front."""
    STALE = 30.0
    ENDED = ("ended", "completed", "stopped")

    def __init__(self, token=""):
        self.token = str(token or "")
        self.cond = threading.Condition()
        self.cmds = collections.deque()
        self.state = {}
        self.last_seen = 0.0
        self.was_connected = False
        self.seq = 0
        self.results = {}  # command number -> what the extension answered

    @property
    def connected(self):
        return (time.time() - self.last_seen) < self.STALE and bool(self.state.get("tab"))

    def send(self, cmd):
        with self.cond:
            self.seq += 1
            item = dict(cmd, n=self.seq)
            self.cmds.append(item)
            while len(self.cmds) > 20:
                self.cmds.popleft()
            self.cond.notify_all()
            return self.seq

    def set_result(self, n, body):
        if not isinstance(n, int) or isinstance(n, bool):
            return
        with self.cond:
            self.results[n] = body
            while len(self.results) > 50:
                self.results.pop(next(iter(self.results)))
            self.cond.notify_all()

    def wait_result(self, n, timeout=10.0):
        """The extension's answer to command n, or None if it did not answer in time."""
        end = time.time() + timeout
        with self.cond:
            while n not in self.results:
                left = end - time.time()
                if left <= 0:
                    return None
                self.cond.wait(left)
            return self.results[n]

    def poll(self, timeout=20.0):
        """Called by the extension: wait for commands (up to timeout seconds) and hand them over."""
        self.last_seen = time.time()
        end = time.time() + max(0.0, min(float(timeout), 25.0))
        with self.cond:
            while not self.cmds:
                left = end - time.time()
                if left <= 0:
                    break
                self.cond.wait(left)
            out = list(self.cmds)
            self.cmds.clear()
        self.last_seen = time.time()
        return out

    def set_state(self, d):
        keep = {}
        for k in ("title", "artist", "album"):
            keep[k] = str(d.get(k) or "")[:200]
        keep["art"] = safe_art(d.get("art"))
        keep["state"] = str(d.get("state") or "")[:20]
        keep["playing"] = bool(d.get("playing"))
        keep["tab"] = bool(d.get("tab"))
        keep["authorized"] = d.get("authorized") is not False
        self.state = keep
        self.last_seen = time.time()
        now_ok = self.connected
        if now_ok != self.was_connected:
            self.was_connected = now_ok
            log("Browser extension %s" % ("connected: songs now play in your browser tab" if now_ok
                                          else "has no music.apple.com tab open"))

    def now(self):
        st = self.state
        if not st.get("title"):
            return None
        return {"title": st["title"], "artist": st.get("artist", ""), "album": st.get("album", ""), "art": st.get("art", ""),
                "playing": bool(st.get("playing")), "state": st.get("state", ""), "via": "browser"}


class Player:
    """Opens songs on the PC and runs the queue, including starting the next queued song
    when Apple Music moves to a different track (needs the optional song-info package)."""

    def __init__(self, cfg, smtc, bridge=None, playlists=None, history=None, albums=None):
        self.cfg = cfg
        self.albums = albums if albums is not None else Albums()
        self.smtc = smtc
        self.bridge = bridge
        self.last_state = ""
        self.queue = SongQueue()
        self.playlists = playlists if playlists is not None else Playlists()
        self.history = history if history is not None else History()
        self.current = None  # the song we started last (so the phone can like it)
        self.session = None  # the playlist being played: {"pid", "order": [song ids], "pos"}
        self.shuffle = False
        self.repeat = "off"  # off | all | one
        self.slock = threading.Lock()
        self.quiet_until = 0.0
        self.launching_until = 0.0  # right after opening the browser window, do not open another while it loads
        self.last_key = None
        self.gen = 0  # counts song openings, so a newer one cancels an older one's pending key presses
        self.lock = threading.Lock()

    @property
    def auto_active(self):
        if not self.cfg.get("auto_advance"):
            return False
        return bool((self.smtc is not None and self.smtc.ok) or self.in_browser())

    def in_browser(self):
        return bool(self.cfg.get("browser_mode", True)) and self.bridge is not None and self.bridge.connected

    def active_bridge(self):
        """The browser link when songs should play in the browser right now, else None."""
        return self.bridge if self.in_browser() else None

    def open(self, url, title=None, song_id=None):
        if song_id and self.in_browser():  # play it inside the browser tab: nothing comes to the front
            with self.lock:
                self.quiet_until = time.time() + AUTO_GRACE
                self.last_key = None
                self.last_state = ""
                self.gen += 1
            n = self.bridge.send({"type": "play", "id": str(song_id)})
            res = self.bridge.wait_result(n, BROWSER_WAIT)
            if res is None:
                raise UserError("The browser did not answer. Is the Apple Music window open, with the helper extension on?")
            if not res.get("ok"):
                raise UserError(res.get("err") or "The browser could not play that song")
            self._started(url, title, song_id)
            return "browser"
        prev = get_foreground()  # remember what you were in (your game), to go back afterwards
        via = open_on_pc(url, self.cfg["open"])
        self._started(url, title, song_id)
        with self.lock:  # our own song change must not look like a natural one
            self.quiet_until = time.time() + AUTO_GRACE
            self.last_key = None
            self.gen += 1
            gen = self.gen
        keys = list(self.cfg.get("after_open") or [])
        if via == "music" and keys:
            threading.Thread(
                target=run_after_open,
                args=(self.cfg, self.smtc, keys, prev),
                kwargs={"current": lambda: self.gen == gen, "title": title},
                daemon=True,
            ).start()
        return via

    def _started(self, url, title, song_id):
        song = recall(song_id) if song_id else None
        if song:
            self.history.add_played(song)
        self.current = song or ({"id": str(song_id), "title": title or "", "artist": "", "art": "", "url": url} if song_id else None)

    def current_for(self, title):
        """The song we started, if its title matches what the player says is playing."""
        cur = self.current
        if not cur or not title or not cur.get("title"):
            return None
        return cur if title_matches(cur["title"], title) else None

    def set_browser_mode(self, browser):
        """Switch between the browser tab (256 kbps) and the Apple Music app (lossless). Returns the new state."""
        browser = bool(browser)
        was = bool(self.cfg.get("browser_mode", True))
        self.cfg["browser_mode"] = browser
        with self.lock:
            self.quiet_until = time.time() + AUTO_GRACE  # the change of player must not look like a song ending
            self.last_key = None
            self.last_state = ""
            self.gen += 1
        if not browser and was and self.bridge is not None and self.bridge.connected:
            self.bridge.send({"type": "pause"})  # the tab must not keep playing next to the app
        return browser

    def open_player(self):
        """Open whichever player is selected (browser window or the Apple Music app). Never opens a second one."""
        if self.cfg.get("browser_mode", True):
            if self.bridge is not None and self.bridge.connected:
                return {"target": "browser", "already": True}
            if time.time() < self.launching_until:
                return {"target": "browser", "already": True, "loading": True}
            if music_web_windows():
                return {"target": "browser", "already": True}
            if not launch_music_web(self.cfg):
                raise UserError("Could not open the browser on the PC")
            self.launching_until = time.time() + 15
            return {"target": "browser", "already": False}
        if find_app_windows():
            return {"target": "pc", "already": True}
        if not start_apple_music_app(self.cfg):
            raise UserError("Could not start the Apple Music app on the PC")
        return {"target": "pc", "already": False}

    def close_player(self):
        """Close whichever player is selected."""
        self.launching_until = 0.0
        if self.cfg.get("browser_mode", True):
            closed = False
            if self.bridge is not None and self.bridge.connected:
                n = self.bridge.send({"type": "close"})
                res = self.bridge.wait_result(n, 5)
                closed = bool(res and res.get("ok"))
            if not closed:  # the extension is not there: close its app-style window directly
                wins = music_web_windows()
                for h in wins:
                    close_window(h)
                closed = bool(wins)
            return {"target": "browser", "closed": closed}
        wins = find_app_windows()
        for h in wins:
            close_window(h)
        return {"target": "pc", "closed": bool(wins)}

    # -- playlists
    @staticmethod
    def _order(ids, shuffle, first=None):
        """(order, position) for playing ids. Shuffled: first (or a random song) goes first, the rest are mixed."""
        if not shuffle:
            return list(ids), (ids.index(first) if first in ids else 0)
        rest = [i for i in ids if i != first]
        random.shuffle(rest)
        if first is None and rest:
            first = rest.pop()
        return ([first] if first is not None else []) + rest, 0

    def _sync(self, sess, ids):
        """Make the session follow edits made to the playlist while it plays."""
        keep = set(ids)
        cur = sess["order"][sess["pos"]] if 0 <= sess["pos"] < len(sess["order"]) else None
        before = sum(1 for i in sess["order"][:sess["pos"]] if i in keep)
        order = [i for i in sess["order"] if i in keep] + [i for i in ids if i not in sess["order"]]
        sess["order"] = order
        sess["pos"] = order.index(cur) if cur in keep else before - 1

    def get_album(self, aid, country):
        """(album, songs) for an album in the library, one opened recently, or fetched from Apple now."""
        aid = str(aid)
        if not aid.isdigit():
            raise ValueError("Bad request")
        hit = self.albums.get(aid) or cached_album(aid)
        if hit is None:
            hit = lookup_album(aid, country)
        for sg in hit[1]:
            remember(sg["id"], dict(sg))
        return hit

    def _pl(self, pid):
        """A playlist, or an album ("album:<id>", from the library or one just opened) shaped like a playlist."""
        if isinstance(pid, str) and pid.startswith("album:"):
            aid = pid[len("album:"):]
            hit = self.albums.get(aid) or cached_album(aid)
            if hit is None:
                return None
            return {"id": pid, "name": hit[0]["title"], "songs": hit[1]}
        return self.playlists.get(pid)

    def start_playlist(self, pid, start_id=None):
        """Play a playlist from its first song (or from start_id), following the shuffle/repeat settings."""
        pl = self._pl(pid)
        if pl is None:
            raise KeyError("That playlist no longer exists")
        songs = {sg["id"]: sg for sg in pl["songs"]}
        if not songs:
            raise ValueError("That playlist has no songs yet")
        ids = [sg["id"] for sg in pl["songs"]]
        if start_id is not None and str(start_id) not in songs:
            raise KeyError("That song is not in the playlist any more")
        order, pos = self._order(ids, self.shuffle, str(start_id) if start_id is not None else None)
        song = songs[order[pos]]
        via = self.open(song["url"], song["title"], song["id"])
        with self.slock:
            self.session = {"pid": pid, "order": order, "pos": pos}
        return song, via, pl["name"]

    def playlist_step(self, direction, auto=False):
        """Play the next (direction 1) or previous (-1) song of the running playlist.
        Returns (song, via, playlist name) or None when there is no playlist playing (or it just ended)."""
        with self.slock:
            sess = self.session
            if sess is None:
                return None
            sess = dict(sess, order=list(sess["order"]))
        pl = self._pl(sess["pid"])
        if pl is None or not pl["songs"]:
            self.end_session()
            return None
        songs = {sg["id"]: sg for sg in pl["songs"]}
        ids = [sg["id"] for sg in pl["songs"]]
        self._sync(sess, ids)
        order, pos = sess["order"], sess["pos"]
        if direction > 0:
            new = pos if (auto and self.repeat == "one" and pos >= 0) else pos + 1
            if new >= len(order):
                if self.repeat == "off":
                    self.end_session()
                    log("playlist \"%s\" finished" % pl["name"])
                    return None
                last = order[-1]
                order, new = self._order(ids, self.shuffle)
                if self.shuffle and len(order) > 1 and order[0] == last:  # do not repeat the song that just played
                    order[0], order[1] = order[1], order[0]
        else:
            new = max(pos - 1, 0)
        song = songs[order[new]]
        via = self.open(song["url"], song["title"], song["id"])
        with self.slock:
            if self.session is not None and self.session["pid"] == sess["pid"]:
                self.session["order"], self.session["pos"] = order, new
        return song, via, pl["name"]

    def end_session(self):
        with self.slock:
            self.session = None

    def can_step_back(self):
        with self.slock:
            return self.session is not None and self.session["pos"] > 0

    def set_playlist_mode(self, shuffle=None, repeat=None):
        if repeat is not None:
            if repeat not in REPEATS:
                raise ValueError("repeat must be off, all or one")
            self.repeat = repeat
        if shuffle is not None and bool(shuffle) != self.shuffle:
            self.shuffle = bool(shuffle)
            with self.slock:
                sess = self.session
            pl = self._pl(sess["pid"]) if sess else None
            if sess and pl:
                ids = [sg["id"] for sg in pl["songs"]]
                with self.slock:
                    if self.session is sess:
                        self._sync(sess, ids)
                        cur = sess["order"][sess["pos"]] if 0 <= sess["pos"] < len(sess["order"]) else None
                        sess["order"], sess["pos"] = self._order(ids, self.shuffle, cur)

    def playlist_status(self):
        with self.slock:
            sess = self.session
            cur = sess["order"][sess["pos"]] if sess and 0 <= sess["pos"] < len(sess["order"]) else None
            pid = sess["pid"] if sess else None
            left = len(sess["order"]) - sess["pos"] - 1 if sess else 0
        name = None
        if pid is not None:
            pl = self._pl(pid)
            name = pl["name"] if pl else None
        return {"shuffle": self.shuffle, "repeat": self.repeat,
                "playing": ({"pid": pid, "name": name, "song": cur, "left": left} if pid is not None and name else None)}

    def play_next_from_queue(self):
        """Start the first queued song. Returns (song, via) or None if the queue is empty."""
        item = self.queue.pop_first()
        if item is None:
            return None
        try:
            via = self.open(item["url"], item.get("title"), item.get("id"))
        except Exception:
            self.queue.restore(0, item)
            raise
        return item, via

    def play_queue_item(self, qid):
        taken = self.queue.take(qid)
        if taken is None:
            return None
        index, item = taken
        try:
            via = self.open(item["url"], item.get("title"), item.get("id"))
        except Exception:
            self.queue.restore(index, item)
            raise
        return item, via

    def decide(self, info, now):
        """True when Apple Music has just changed to a different song on its own."""
        if not info or not info.get("title"):
            return False
        key = (info["title"], info.get("artist", ""))
        with self.lock:
            if now < self.quiet_until:
                self.last_key = None
                return False
            prev = self.last_key
            self.last_key = key
        return prev is not None and prev != key

    def decide_end(self, info, now):
        """Browser mode: True when the song that was playing has just finished (or stopped) on its own."""
        st = (info or {}).get("state") or ""
        with self.lock:
            if now < self.quiet_until:
                self.last_state = ""
                return False
            prev = self.last_state
            self.last_state = st
        return prev == "playing" and st in WebBridge.ENDED

    def tick(self, now=None):
        now = time.time() if now is None else now
        try:
            if self.in_browser():
                info = self.bridge.now()
                changed = self.decide(info, now) or self.decide_end(info, now)
            elif self.smtc is not None and self.smtc.ok:
                info = self.smtc.now()
                changed = self.decide(info, now)
            else:
                return False
        except Exception as e:
            log("queue watcher: %r" % e)
            return False
        if changed and len(self.queue):
            res = self.play_next_from_queue()
            if res:
                log("queue -> %s (%s)" % (res[0]["title"], res[1]))
                return True
        elif changed:
            res = self.playlist_step(1, auto=True)
            if res:
                log("playlist %s -> %s (%s)" % (res[2], res[0]["title"], res[1]))
                return True
        return False

    def run(self):
        while True:
            time.sleep(1.5)
            try:
                self.tick()
            except Exception as e:
                log("queue watcher error: %r" % e)

    def start(self):
        if self.cfg.get("auto_advance") and ((self.smtc is not None and self.smtc.ok) or (self.bridge is not None and self.cfg.get("browser_mode", True))):
            threading.Thread(target=self.run, daemon=True).start()
            return True
        return False


def make_ctx(cfg, smtc):
    bridge = WebBridge(cfg.get("ext_token"))
    player = Player(cfg, smtc, bridge, Playlists(PLAYLIST_PATH), History(HISTORY_PATH), Albums(ALBUMS_PATH))
    return {"auth": Auth(cfg["pin"]), "smtc": smtc, "cfg": cfg, "player": player, "bridge": bridge}


# --------------------------------------------------------------------------- web page
HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#000000">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" type="image/png" href="/icon-192.png">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<meta name="mobile-web-app-capable" content="yes">
<title>Apple Music Remote</title>
<style>
:root{color-scheme:dark;--bg:#000;--card:#1c1c1e;--card2:#2c2c2e;--fg:#fff;--mut:#8e8e93;--acc:#fa2d48;--sep:#2c2c2e}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0}
body{background:var(--bg);color:var(--fg);font:16px -apple-system,"SF Pro Text",system-ui,Roboto,sans-serif;padding-bottom:calc(150px + env(safe-area-inset-bottom));-webkit-font-smoothing:antialiased}
button{font:inherit;color:inherit;border:0;background:none;cursor:pointer;padding:0}
svg{display:block;width:100%;height:100%}
.ic{display:inline-block;width:24px;height:24px;flex:none}
.pane{display:none;padding:0 16px}
#pane-home .hrow .ib{background:none}
.pane.on{display:block}
h1{font-size:32px;font-weight:700;letter-spacing:-.4px;margin:0;padding:calc(18px + env(safe-area-inset-top)) 0 12px}
.hrow{display:flex;align-items:flex-end;justify-content:space-between}
.hrow .ib{margin-bottom:10px}
.ib{width:36px;height:36px;border-radius:50%;background:var(--card);color:var(--acc);display:flex;align-items:center;justify-content:center}
.ib .ic{width:20px;height:20px}
.ib:active,.row:active,.tabs button:active{opacity:.6}
.link{color:var(--acc);font-size:17px;display:flex;align-items:center;gap:2px;padding:calc(14px + env(safe-area-inset-top)) 0 0}
.link .ic{width:18px;height:18px}
.field{display:flex;align-items:center;gap:8px;background:var(--card);border-radius:12px;padding:0 12px;height:40px;color:var(--mut)}
.field .ic{width:18px;height:18px}
.field input{flex:1;min-width:0;border:0;outline:0;background:none;color:var(--fg);font-size:17px;height:100%}
.field input::placeholder{color:var(--mut)}
.vh{position:absolute;width:1px;height:1px;opacity:0;overflow:hidden}
#sf{margin:0}
#msg{padding:46px 24px;text-align:center;color:var(--mut);font-size:15px;line-height:1.4}
.srow,.qrow,.prow{display:flex;align-items:center;gap:12px;padding:8px 0;position:relative}
.srow+.srow:before,.qrow+.qrow:before,.prow+.prow:before{content:"";position:absolute;left:64px;right:0;top:0;border-top:.5px solid var(--sep)}
.song{display:flex;align-items:center;gap:12px;flex:1;min-width:0;text-align:left}
.song:active{opacity:.6}
.thumb,.ph{width:52px;height:52px;border-radius:6px;flex:none;background:var(--card2);object-fit:cover;overflow:hidden}
.ph{display:flex;align-items:center;justify-content:center;color:var(--mut)}
.ph .ic{width:22px;height:22px}
.mos{display:grid;grid-template-columns:1fr 1fr;gap:0}
.mos img{width:100%;height:100%;object-fit:cover}
.t{min-width:0;flex:1}
.t div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.n{font-size:16px;font-weight:500}
.a{color:var(--mut);font-size:14px;margin-top:1px}
.cur .n{color:var(--acc)}
.more,.mini-b{width:36px;height:36px;display:flex;align-items:center;justify-content:center;color:var(--mut);border-radius:50%;flex:none}
.more:active{background:var(--card)}
.more .ic{width:20px;height:20px}
.idx{width:18px;text-align:center;color:var(--mut);font-size:13px;flex:none}
.chev{color:var(--mut);flex:none}.chev .ic{width:16px;height:16px}
.sub{color:var(--mut);font-size:15px;margin:-6px 0 14px}
.btns{display:flex;gap:10px;margin:0 0 8px}
.btns button{flex:1;height:44px;border-radius:12px;background:var(--card);color:var(--acc);font-weight:600;display:flex;align-items:center;justify-content:center;gap:8px}
.btns button.p{background:var(--acc);color:#fff}
.btns button:active{opacity:.7}
.btns .ic{width:18px;height:18px}
.card{background:var(--card);border-radius:12px;padding:12px;margin:0 0 10px}
.card .l{font-size:13px;color:var(--mut);margin-bottom:2px}
.card .v{font-size:16px;font-weight:600}
.chk{display:flex;gap:10px;align-items:flex-start;padding:9px 0;border-top:1px solid var(--sep,#2c2c2e)}
.chk:first-of-type{border-top:0}
.chk i{width:10px;height:10px;border-radius:50%;margin-top:6px;flex:none;background:#636366}
.chk.ok i{background:#30d158}.chk.warn i{background:#ffd60a}.chk.info i{background:#0a84ff}
.chk b{display:block;font-size:15px}.chk span{font-size:13px;color:var(--mut)}
#chkbtn,#nstest{margin-top:8px;padding:8px 14px;border-radius:10px;background:var(--card2,#2c2c2e);font-weight:600}
.chips{display:flex;gap:8px;margin-top:10px}
.chip{flex:1;height:38px;border-radius:10px;background:var(--card2);color:var(--mut);font-size:14px;font-weight:600;display:flex;align-items:center;justify-content:center;gap:6px}
.chip.on{background:#fa2d4826;color:var(--acc)}
.chip .ic{width:18px;height:18px}
#qhead{display:flex;justify-content:flex-end;min-height:20px}
#qhead button{color:var(--acc);font-size:16px;padding:4px 0}
.qact{display:flex;gap:2px;flex:none}
.qact button{width:38px;height:38px;border-radius:50%;display:flex;align-items:center;justify-content:center;color:var(--fg)}
.qact button:active{background:var(--card)}
.qact .ic{width:18px;height:18px}
#seg{display:flex;background:var(--card);border-radius:10px;padding:2px}
#seg button{flex:1;padding:7px 4px;border-radius:8px;color:var(--mut);font-size:14px;font-weight:600}
#seg button small{display:block;font-weight:400;font-size:11px;opacity:.85}
#seg button.on{background:var(--card2);color:var(--fg)}
#oc{display:flex;gap:10px;margin-top:12px}
#oc button{flex:1;height:44px;border-radius:12px;background:var(--card);font-weight:600}
#ob{background:var(--acc)!important;color:#fff}
#oc button:disabled{opacity:.45}
#st{margin-top:12px;background:var(--card);border-radius:12px}
#st>div{display:flex;align-items:center;gap:10px;padding:13px 14px;color:var(--mut);font-size:15px}
#st>div+div{border-top:.5px solid var(--sep)}
#st i{width:9px;height:9px;border-radius:50%;background:#636366;flex:none}
#st .open i{background:#30d158}
#st .open{color:var(--fg)}
.cap{color:var(--mut);font-size:13px;text-align:center;margin:16px 6px;line-height:1.4}
.setrow{display:flex;align-items:center;justify-content:space-between;gap:14px;margin-top:12px;padding:13px 14px}
.setrow .l{margin:2px 0 0;line-height:1.3}
.sw{width:51px;height:31px;border-radius:16px;background:#39393d;position:relative;flex:none;transition:background .2s}
.sw i{position:absolute;top:2px;left:2px;width:27px;height:27px;border-radius:50%;background:#fff;transition:left .2s;box-shadow:0 1px 3px #0006}
.sw.on{background:#30d158}
.sw.on i{left:22px}
#mini{position:fixed;left:8px;right:8px;bottom:calc(60px + env(safe-area-inset-bottom));background:#2a2a2df2;backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);border-radius:14px;z-index:6;box-shadow:0 2px 14px #0009}
#mrow{display:flex;align-items:center;gap:2px;padding:7px 6px 7px 8px}
.nt{font-size:15px;font-weight:600}.na{font-size:13px;color:var(--mut)}
.mini-b{color:var(--fg);width:42px;height:42px}
.mini-b .ic{width:26px;height:26px}
.mini-b.big .ic{width:30px;height:30px}
.mini-b:active{opacity:.5}
.tabs{position:fixed;left:0;right:0;bottom:0;display:flex;background:#0c0c0ef2;backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);border-top:.5px solid var(--sep);padding:6px 4px calc(6px + env(safe-area-inset-bottom));z-index:7}
.tabs button{flex:1;display:flex;flex-direction:column;align-items:center;gap:2px;color:var(--mut);font-size:10.5px;font-weight:500;position:relative}
.tabs button .ic{width:24px;height:24px}
.tabs button.on{color:var(--acc)}
#qn{position:absolute;top:-2px;left:calc(50% + 6px);min-width:16px;height:16px;border-radius:8px;background:var(--acc);color:#fff;font-size:10px;line-height:16px;padding:0 4px;display:none}
#qn.on{display:block}
#toast{position:fixed;left:50%;bottom:calc(138px + env(safe-area-inset-bottom));transform:translateX(-50%) translateY(10px);background:#3a3a3cf2;color:#fff;padding:10px 16px;border-radius:20px;font-size:14px;opacity:0;pointer-events:none;transition:.2s;z-index:20;max-width:88%;text-align:center}
#toast.on{opacity:1;transform:translateX(-50%)}
#sheet{position:fixed;inset:0;display:none;z-index:40}
#sheet.on{display:block}
.sh-bg{position:absolute;inset:0;background:#0009}
.sh-card{position:absolute;left:8px;right:8px;bottom:calc(8px + env(safe-area-inset-bottom));background:#1c1c1e;border-radius:16px;padding:6px 0 0;max-height:80vh;overflow:auto}
.sh-title{padding:12px 18px 8px;color:var(--mut);font-size:13px;text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sh-item{display:block;width:100%;text-align:left;padding:15px 20px;font-size:17px;border-top:.5px solid var(--sep)}
.sh-item:active{background:var(--card2)}
.sh-item.danger{color:#ff453a}
.sh-item small{color:var(--mut);font-size:14px;margin-left:6px}
.sh-cancel{color:var(--acc);font-weight:600;text-align:center}
.sh-in{padding:6px 16px 12px}
.sh-in input{width:100%;height:44px;border-radius:10px;border:0;background:var(--card2);color:#fff;font-size:17px;padding:0 12px;outline:0}
.sec{display:flex;align-items:baseline;justify-content:space-between;margin:20px 0 10px;padding-top:14px;border-top:.5px solid var(--sep)}
.sec:first-child{border-top:0;padding-top:0;margin-top:6px}
#genrebar{margin-bottom:2px}
.pills{display:flex;gap:8px;overflow-x:auto;margin:0 -16px 6px;padding:0 16px 6px;scrollbar-width:none}
.pills::-webkit-scrollbar{display:none}
.pill{flex:none;height:34px;padding:0 15px;border-radius:17px;background:var(--card);color:var(--fg);font-size:15px;font-weight:500}
.pill:active,.pill.on{background:var(--acc);color:#fff}
.gshelf .sec{border-top:0;padding-top:0;margin-top:14px}
.gload{color:var(--mut);font-size:14px;padding:10px 0 20px}
#results .sec{margin-top:18px;padding-top:0;border-top:0}
.sec h2{font-size:22px;font-weight:700;margin:0;letter-spacing:-.3px}
.sec button{color:var(--acc);font-size:16px}
.reason{color:var(--mut);font-size:14px;margin:-4px 0 12px}
.car{display:flex;gap:14px;overflow-x:auto;margin:0 -16px;padding:0 16px 6px;scrollbar-width:none}
.car::-webkit-scrollbar{display:none}
.tile{flex:none;width:148px;position:relative;text-align:left}
.tile .tp{display:block;width:100%;text-align:left}
.tile .art{width:148px;height:148px;border-radius:8px;background:var(--card2);object-fit:cover;display:flex;align-items:center;justify-content:center;color:var(--mut);overflow:hidden}
.tile .n{font-size:15px;margin-top:7px;font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tile .a{font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tile .more{position:absolute;right:6px;top:112px;width:30px;height:30px;background:#000b;color:#fff}
.tile .more .ic{width:16px;height:16px}
.rs{display:flex;align-items:center;gap:12px;padding:0;border-bottom:.5px solid var(--sep);color:var(--fg)}
.rs .tx{flex:1;text-align:left;padding:13px 0;font-size:17px;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rs .ic{width:20px;height:20px;color:var(--mut)}
.rs .more{width:30px;height:30px}
.likedart{background:linear-gradient(135deg,#ff6a7b,#fa2d48 60%,#c4122b);color:#fff;display:flex;align-items:center;justify-content:center}
.likedart .ic{width:46%;height:46%}
#nart img,.npart img{width:100%;height:100%;object-fit:cover}
#now{display:flex;align-items:center;gap:12px;flex:1;min-width:0;text-align:left}
#now .mt{min-width:0;flex:1}
#now .mt div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#nart{width:44px;height:44px;border-radius:6px;background:var(--card2);flex:none;overflow:hidden;display:flex;align-items:center;justify-content:center;color:var(--mut)}
#nart .ic{width:20px;height:20px}
#np{position:fixed;inset:0;z-index:25;display:none;background:#0a0a0c;overflow:auto}
#np.on{display:block}
#npbg{position:absolute;inset:-40px;background-size:cover;background-position:center;filter:blur(60px) brightness(.45) saturate(1.4);opacity:.9}
.npin{position:relative;min-height:100%;display:flex;flex-direction:column;align-items:center;padding:calc(10px + env(safe-area-inset-top)) 26px calc(22px + env(safe-area-inset-bottom))}
#npclose{align-self:center;width:60px;height:28px;color:#ffffffb0}
#npclose .ic{width:34px;height:20px;margin:auto}
.npart{width:min(78vw,340px);height:min(78vw,340px);border-radius:12px;background:var(--card2);margin:14px 0 28px;overflow:hidden;box-shadow:0 18px 40px #0008;display:flex;align-items:center;justify-content:center;color:var(--mut)}
.npart .ic{width:30%;height:30%}
.npmeta{display:flex;align-items:center;gap:12px;width:100%}
.npt{flex:1;min-width:0}
.npn{font-size:22px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.npa{font-size:20px;color:#ffffffb0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-height:26px}
#nplike{background:#ffffff26;color:#fff;width:34px;height:34px}
#nplike.on{color:var(--acc);background:#fff}
.npctl{display:flex;align-items:center;justify-content:center;gap:40px;margin:26px 0 20px;width:100%}
.npctl button{color:#fff;width:64px;height:64px;display:flex;align-items:center;justify-content:center}
.npctl button .ic{width:34px;height:34px}
.npctl button.big .ic{width:52px;height:52px}
.npctl button:active{opacity:.5;transform:scale(.94)}
.npvol{display:flex;align-items:center;justify-content:space-between;gap:14px;width:100%;color:#ffffffb0;margin-bottom:22px}
.npvol button{flex:1;height:42px;border-radius:12px;background:#ffffff1f;color:#fff;display:flex;align-items:center;justify-content:center}
.npvol button:active{opacity:.5}
.npvol .ic{width:22px;height:22px}
.npvolbar{display:flex;align-items:center;gap:10px;width:100%;color:#ffffffb0;margin:-4px 0 14px;font-size:13px;font-variant-numeric:tabular-nums}
.npvolbar[hidden]{display:none}
.npvolbar .ic{width:18px;height:18px}
.vtrack{flex:1;height:5px;border-radius:3px;background:#ffffff26;overflow:hidden}
.vtrack i{display:block;height:100%;width:0;border-radius:3px;background:#fff;transition:width .25s}
.npvolbar.muted .vtrack i{background:#8e8e93}
.npvolbar.muted #voltxt{color:var(--acc)}
#voltxt{min-width:42px;text-align:right}
.npfoot{display:flex;gap:10px;width:100%;margin-top:auto}
.npfoot .chip{background:#ffffff1f;color:#ffffffc0;flex:1}
.npfoot .chip.on{background:#fff;color:var(--acc)}
#lock{position:fixed;inset:0;background:var(--bg);display:none;align-items:center;justify-content:center;z-index:50;padding:24px}
#lock.on{display:flex}
#lock form{flex-direction:column;width:100%;max-width:320px;gap:12px;display:flex}
#lock h1{font-size:24px;margin:0 0 4px;text-align:center;padding:0}
#lock input{height:48px;border-radius:12px;border:0;background:var(--card);color:#fff;font-size:18px;padding:0 14px;text-align:center;outline:0}
#lock .go{height:48px;border-radius:12px;background:var(--acc);color:#fff;font-weight:600}
#lock p{margin:0;color:var(--mut);text-align:center;font-size:14px;min-height:20px}

/* ---- full screen button, always visible */
#fsbtn{position:fixed;top:calc(12px + env(safe-area-inset-top));right:calc(14px + env(safe-area-inset-right));z-index:26;background:#1c1c1ee6;backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);box-shadow:0 1px 6px #0006}
#fsbtn:active{opacity:.6}
.hrow{padding-right:46px}
.npside{display:contents}

/* ---- tablets (Galaxy Tab S9 11": about 800 wide portrait, 1280 wide landscape) */
@media (min-width:700px){
 body{font-size:17px;padding-left:calc(96px + env(safe-area-inset-left));padding-bottom:calc(120px + env(safe-area-inset-bottom))}
 h1{font-size:38px;padding-top:calc(26px + env(safe-area-inset-top))}
 .pane{padding:0 32px}
 .tabs{top:0;bottom:0;right:auto;width:calc(96px + env(safe-area-inset-left));flex-direction:column;justify-content:flex-start;gap:6px;
  padding:calc(20px + env(safe-area-inset-top)) 10px 20px calc(10px + env(safe-area-inset-left));background:#0c0c0e;backdrop-filter:none;-webkit-backdrop-filter:none;border-top:0;border-right:.5px solid var(--sep)}
 .tabs button{flex:none;height:70px;justify-content:center;border-radius:14px;font-size:11.5px}
 .tabs button .ic{width:26px;height:26px}
 .tabs button.on{background:#fa2d4822}
 .tabs button:hover{background:#ffffff0d}.tabs button.on:hover{background:#fa2d4822}
 #qn{top:6px;left:calc(50% + 8px)}
 #mini{left:calc(112px + env(safe-area-inset-left));right:16px;bottom:calc(16px + env(safe-area-inset-bottom));max-width:820px;margin:0 auto;border-radius:16px}
 #mrow{padding:9px 10px 9px 12px;gap:6px}
 #nart{width:50px;height:50px;border-radius:8px}
 .nt{font-size:16px}.na{font-size:14px}
 .mini-b{width:48px;height:48px}.mini-b .ic{width:28px;height:28px}.mini-b.big .ic{width:34px;height:34px}
 #toast{bottom:calc(100px + env(safe-area-inset-bottom));left:calc(50% + 48px);font-size:15px}
 .thumb,.ph{width:58px;height:58px;border-radius:7px}
 .srow+.srow:before,.qrow+.qrow:before,.prow+.prow:before{left:70px}
 .srow,.qrow,.prow{padding:9px 0;gap:14px}
 .n{font-size:17px}.a{font-size:15px}
 .more,.mini-b.more{width:40px;height:40px}
 .sec h2{font-size:25px}
 .sec button{font-size:17px}
 .tile,.tile .art{width:176px}.tile .art{height:176px}
 .tile .n{font-size:16px}.tile .a{font-size:14.5px}
 .tile .more{top:138px;right:8px;width:34px;height:34px}
 .car{gap:18px;margin:0 -32px;padding:0 32px 8px}
 .pills{margin:0 -32px 8px;padding:0 32px 6px}
 .pill{height:38px;padding:0 18px;font-size:16px}
 .field{height:46px;border-radius:14px}
 .field input{font-size:18px}
 #sf{max-width:760px}
 #pane-pc,#pane-playlists>#plnow{max-width:720px}
 #pane-pc{margin:0 auto}
 .btns{max-width:520px}
 .btns button,#oc button{height:50px;font-size:17px}
 .sh-card{left:50%;right:auto;width:min(460px,92vw);bottom:auto;top:50%;transform:translate(-50%,-50%);max-height:84vh;border-radius:18px}
 #sheet .sh-bg{background:#000a}
 /* Now Playing: bigger art, centred column */
 .npin{max-width:680px;margin:0 auto;padding-left:44px;padding-right:44px;justify-content:center}
 .npfoot{margin-top:32px}
 #npclose{position:absolute;top:calc(10px + env(safe-area-inset-top));left:50%;margin-left:-30px}
 .npart{width:min(64vw,500px);height:min(64vw,500px);border-radius:16px;margin:18px 0 34px}
 .npn{font-size:26px}.npa{font-size:22px}
 #nplike{width:40px;height:40px}
 .npctl{gap:56px;margin:30px 0 24px}
 .npctl button{width:76px;height:76px}.npctl button .ic{width:40px;height:40px}.npctl button.big .ic{width:62px;height:62px}
 .npvol button{height:48px}
 .npfoot .chip{height:44px;font-size:15px}
 .chip:hover,.npvol button:hover{filter:brightness(1.2)}
 #lock form{max-width:380px}
}

/* ---- wide tablets (landscape): labelled sidebar and two-column lists */
@media (min-width:1000px){
 body{padding-left:calc(236px + env(safe-area-inset-left))}
 .tabs{width:calc(236px + env(safe-area-inset-left));padding:calc(28px + env(safe-area-inset-top)) 14px 20px calc(14px + env(safe-area-inset-left));gap:4px}
 .tabs button{flex-direction:row;justify-content:flex-start;gap:14px;height:50px;padding:0 16px;font-size:17px;font-weight:600;border-radius:12px}
 #qn{position:static;margin-left:auto;display:none;text-align:center}
 #qn.on{display:block}
 #mini{left:calc(252px + env(safe-area-inset-left))}
 #toast{left:calc(50% + 118px)}
 .pane{padding:0 40px}
 .car{margin:0 -40px;padding:0 40px 8px}
 .pills{margin:0 -40px 8px;padding:0 40px 6px}
 .tile,.tile .art{width:192px}.tile .art{height:192px}.tile .more{top:154px}
 #results,#queue,#pl{display:grid;grid-template-columns:1fr 1fr;column-gap:48px;align-content:start}
 #results>.sec,#results>#msg,#queue>#qhead,#queue>#msg,#queue>.cap,#pl>.btns,#pl>#msg,#pl>.cap{grid-column:1/-1}
 .srow+.srow:before,.qrow+.qrow:before,.prow+.prow:before{display:none}
 .srow,.qrow,.prow{border-bottom:.5px solid var(--sep)}
 #pane-pc{max-width:760px}
}

/* ---- landscape Now Playing: artwork left, controls right (tablet and phone) */
@media (orientation:landscape) and (min-width:640px){
 .npin{display:grid;grid-template-columns:auto minmax(0,1fr);grid-template-rows:auto 1fr;column-gap:clamp(28px,6vw,80px);align-items:center;max-width:1200px;margin:0 auto;
  padding:calc(8px + env(safe-area-inset-top)) max(36px,env(safe-area-inset-right)) calc(16px + env(safe-area-inset-bottom)) max(36px,env(safe-area-inset-left))}
 #npclose{grid-column:1/-1;grid-row:1;justify-self:center}
 .npart{grid-column:1;grid-row:2;margin:0;width:min(44vw,calc(100vh - 120px),560px);height:min(44vw,calc(100vh - 120px),560px)}
 .npside{display:flex;flex-direction:column;grid-column:2;grid-row:2;min-width:0;align-self:center}
 .npfoot{margin-top:8px}
}
@supports (height:100dvh){
 @media (orientation:landscape) and (min-width:640px){
  .npart{width:min(44vw,calc(100dvh - 120px),560px);height:min(44vw,calc(100dvh - 120px),560px)}
 }
}

/* ---- short landscape screens (phones turned sideways): keep everything reachable */
@media (orientation:landscape) and (max-height:520px){
 h1{font-size:30px;padding-top:calc(12px + env(safe-area-inset-top))}
 body{padding-bottom:calc(92px + env(safe-area-inset-bottom))}
 .tabs button{height:50px;font-size:10.5px}
 .tabs{gap:2px;padding-top:calc(10px + env(safe-area-inset-top))}
 #mini{bottom:calc(8px + env(safe-area-inset-bottom))}
 #mrow{padding:5px 8px}
 .npctl{margin:12px 0 10px}.npctl button{width:60px;height:56px}.npctl button .ic{width:32px;height:32px}.npctl button.big .ic{width:48px;height:48px}
 .npvol{margin-bottom:10px}.npvol button{height:38px}
 .npfoot .chip{height:36px}
 .npn{font-size:21px}.npa{font-size:18px;min-height:22px}
 #toast{bottom:calc(84px + env(safe-area-inset-bottom))}
}

/* ---- albums, artists and detail pages */
#detail{display:none;padding:0 16px}
body.dv #detail{display:block}
body.dv .pane.on{display:none}
.seg2{display:flex;background:var(--card);border-radius:9px;padding:2px;margin:12px 0 4px}
.seg2 button{flex:1;height:32px;border-radius:7px;font-size:14px;font-weight:600;color:var(--mut)}
.seg2 button.on{background:var(--card2);color:var(--fg)}
.agrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:18px 14px;margin-top:8px}
.agrid .tile{width:auto}
.agrid .tile .art{width:100%;height:auto;aspect-ratio:1}
.agrid .tile .more{top:auto;bottom:54px}
.tile .art.cov{border-radius:8px}
.subh{font-size:15px;font-weight:600;color:var(--mut);margin:6px 0 8px}
.ahead{display:flex;flex-direction:column;align-items:center;text-align:center;padding-top:8px}
.ahead .cover{width:min(62vw,260px);aspect-ratio:1;border-radius:10px;object-fit:cover;background:var(--card2);box-shadow:0 12px 32px #0008;display:flex;align-items:center;justify-content:center;color:var(--mut)}
.ahead .cover .ic{width:48px;height:48px}
.ahead h1{font-size:23px;margin:16px 0 2px;padding:0;letter-spacing:-.3px}
.ahead .by{color:var(--acc);font-size:19px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ahead .meta{color:var(--mut);font-size:13px;margin-top:3px;text-transform:uppercase;letter-spacing:.3px}
.adetail .btns{margin-top:14px;width:100%;max-width:420px;align-self:center}
.btns button.sq{flex:none;width:44px}
.btns button.on{color:#fff;background:var(--card2)}
.arow .idx{width:22px}
.arow .dur{color:var(--mut);font-size:14px;flex:none;font-variant-numeric:tabular-nums}
.arow.cur .idx,.arow.cur .dur{color:var(--acc)}
.dischead{color:var(--mut);font-size:13px;font-weight:600;text-transform:uppercase;letter-spacing:.4px;padding:14px 0 2px}
.afoot{color:var(--mut);font-size:13px;line-height:1.5;padding:16px 0 4px}
.arow2{display:flex;align-items:center;gap:6px}
.arow2 .more.on{color:var(--acc)}
.cap.sm{padding:6px 0}
#npmore{margin-left:4px}
@media (min-width:700px){
 #detail{padding:0 32px}
 .ahead .cover{width:min(44vw,320px)}
 .ahead h1{font-size:28px}.ahead .by{font-size:21px}
 .agrid{grid-template-columns:repeat(auto-fill,minmax(176px,1fr));gap:22px 18px}
 .adetail{max-width:820px}
 .seg2{max-width:360px}
}
@media (min-width:1000px){
 #detail{padding:0 40px}
 .adetail{max-width:none;display:grid;grid-template-columns:minmax(280px,380px) minmax(0,1fr);column-gap:56px;align-items:start}
 .adetail .ahead{position:static}
 .adetail .ahead .cover{width:100%}
 #pl>.agrid,#results>.agrid{grid-column:1/-1}
}
@media (min-width:1000px) and (min-height:720px){
 .adetail .ahead{position:sticky;top:12px}
}
@media (orientation:landscape) and (max-height:520px) and (max-width:999px){
 .ahead .cover{width:130px}
 .ahead h1{font-size:19px;margin-top:10px}.ahead .by{font-size:16px}
 .adetail{display:grid;grid-template-columns:220px minmax(0,1fr);column-gap:24px;align-items:start}
 .adetail .btns{margin-top:10px}.adetail .btns button{height:38px}
}
</style></head><body>

<button type="button" id="fsbtn" class="ib" aria-label="Full screen"><span class="ic" data-i="expand"></span></button>

<div id="pane-home" class="pane on">
  <div class="hrow"><h1>Home</h1><button type="button" class="ib" id="homere" aria-label="Refresh"><span class="ic" data-i="refresh"></span></button></div>
  <div id="home"><div id="msg">Loading…</div></div>
</div>

<div id="pane-results" class="pane">
  <h1>Search</h1>
  <form id="sf"><label class="field"><span class="ic" data-i="search"></span><input id="q" type="search" placeholder="Songs, albums, artists or an Apple Music link" autocomplete="off" enterkeyhint="search"></label><button id="go" class="vh" type="submit">Search</button></form>
  <div class="seg2" id="skind"><button type="button" data-k="songs" class="on">Songs</button><button type="button" data-k="albums">Albums</button></div>
  <div id="results"><div id="msg">Search for a song, then tap it to play on your PC.</div></div>
</div>

<div id="pane-playlists" class="pane">
  <div id="plhead"></div>
  <div id="plnow"></div>
  <div id="pl"></div>
</div>

<div id="detail"></div>

<div id="pane-queue" class="pane">
  <h1>Up Next</h1>
  <div id="queue"></div>
</div>

<div id="pane-pc" class="pane">
  <h1>PC</h1>
  <div id="mq">
    <div id="seg"><button type="button" data-m="browser">Browser<small>256 kbps</small></button><button type="button" data-m="pc">PC app<small>Lossless</small></button></div>
    <div id="oc"><button type="button" id="ob">Open</button><button type="button" id="cb">Close</button></div>
    <div id="st"><div id="sb"><i></i><span>Browser: checking</span></div><div id="sp"><i></i><span>PC app: checking</span></div></div>
  </div>
  <div class="card setrow" id="fsrow"><div><div class="v">Full screen</div><div class="l">Hides the browser's address bar and toolbar. Tap anywhere once to enter it.</div></div><button type="button" class="sw on" id="fssw" role="switch" aria-checked="true" aria-label="Full screen"><i></i></button></div>
  <div class="card setrow" id="nsrow"><div><div class="v">Notification controls</div><div class="l">Shows the song, artwork and previous, play and next in your phone's notification shade and lock screen. Keep this page open in the background.</div><div class="l" id="nsst" style="color:var(--acc)"></div><div class="l" id="nsdbg" style="font-size:11px;word-break:break-word"></div><button type="button" id="nstest">Send a test notification</button></div><button type="button" class="sw" id="nssw" role="switch" aria-checked="false" aria-label="Notification controls"><i></i></button></div>
  <div class="card setrow" id="nsqrow"><div><div class="v">Don't interrupt other phone audio</div><div class="l">Experimental. Android usually only shows the notification when the page really plays sound, so this is off. With it off, other phone audio is paused only while your PC is playing. Turn it on to keep the page silent and muted; the notification may not appear.</div></div><button type="button" class="sw" id="nsqsw" role="switch" aria-checked="false" aria-label="Don't interrupt other phone audio"><i></i></button></div>
  <div class="card setrow" id="nsvrow"><div><div class="v">Volume on the seek buttons</div><div class="l">Uses the rewind and fast-forward buttons in the notification to turn the PC volume down and up.</div></div><button type="button" class="sw" id="nsvsw" role="switch" aria-checked="false" aria-label="Volume on the seek buttons"><i></i></button></div>
  <div class="cap">Choose where songs play. Browser plays in Brave in the background; PC app uses the Apple Music app for lossless sound.</div>
  <div class="card" id="chkcard"><div class="v">Setup check</div><div class="l">What this phone needs, with a fix for anything missing.</div><div id="chklist"></div><button type="button" id="chkbtn">Check again</button></div>
</div>

<div id="mini">
  <div id="mrow">
    <button id="now" type="button" aria-label="Now playing"><span id="nart"><span class="ic" data-i="note"></span></span><span class="mt"><div class="nt">Not playing</div><div class="na"></div></span></button>
    <button class="mini-b big" data-a="playpause" aria-label="Play or pause"><span class="ic" data-i="play"></span></button>
    <button class="mini-b" data-a="next" aria-label="Next"><span class="ic" data-i="next"></span></button>
  </div>
</div>

<div id="np"><div id="npbg"></div><div class="npin">
  <button id="npclose" type="button" aria-label="Close"><span class="ic" data-i="down"></span></button>
  <div class="npart" id="npart"><span class="ic" data-i="note"></span></div>
  <div class="npside">
  <div class="npmeta"><div class="npt"><div class="npn" id="npt">Not playing</div><div class="npa" id="npa"></div></div>
    <div class="arow2"><button id="nplike" class="ib" type="button" aria-label="Like"><span class="ic" data-i="heart"></span></button>
    <button id="npmore" class="ib" type="button" aria-label="More"><span class="ic" data-i="more"></span></button></div></div>
  <div class="npctl">
    <button data-a="prev" aria-label="Previous"><span class="ic" data-i="prev"></span></button>
    <button class="big" data-a="playpause" aria-label="Play or pause"><span class="ic" data-i="play"></span></button>
    <button data-a="next" aria-label="Next"><span class="ic" data-i="next"></span></button>
  </div>
  <div class="npvolbar" id="volbar" hidden><span class="ic" id="volic"></span><div class="vtrack" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-label="PC volume"><i id="volfill"></i></div><span id="voltxt">0%</span></div>
  <div class="npvol">
    <button data-a="voldown" aria-label="Volume down"><span class="ic" data-i="voldown"></span></button>
    <button data-a="mute" aria-label="Mute"><span class="ic" data-i="mute"></span></button>
    <button data-a="volup" aria-label="Volume up"><span class="ic" data-i="volup"></span></button>
  </div>
  <div class="npfoot">
    <button class="chip" id="npshuf" type="button"><span class="ic" data-i="shuffle"></span>Shuffle</button>
    <button class="chip" id="nprep" type="button"><span class="ic" data-i="repeat"></span>Repeat</button>
    <button class="chip" id="npq" type="button"><span class="ic" data-i="queue"></span>Up Next</button>
  </div>
  </div>
</div></div>

<nav id="tabs" class="tabs">
  <button type="button" data-tab="home" class="on"><span class="ic" data-i="home"></span>Home</button>
  <button type="button" data-tab="results"><span class="ic" data-i="search"></span>Search</button>
  <button type="button" data-tab="playlists"><span class="ic" data-i="list"></span>Library</button>
  <button type="button" data-tab="queue"><span class="ic" data-i="queue"></span>Up Next<span id="qn">0</span></button>
  <button type="button" data-tab="pc"><span class="ic" data-i="pc"></span>PC</button>
</nav>

<div id="toast"></div>
<div id="sheet"><div class="sh-bg"></div><div class="sh-card"><div class="sh-title"></div><div class="sh-body"></div></div></div>
<div id="lock"><form id="pf"><h1>Apple Music Remote</h1><input id="pin" type="password" inputmode="numeric" autocomplete="off" placeholder="PIN shown on your PC"><button id="go2" class="go" type="submit">Connect</button><p id="perr"></p></form></div>

<script>
"use strict";
var $=function(s){return document.querySelector(s)};
var S='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">';
var F='<svg viewBox="0 0 24 24" fill="currentColor">';
var ICON={
 search:S+'<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/></svg>',
 list:S+'<path d="M4 6h13M4 11h13M4 16h6"/><circle cx="16.5" cy="17.5" r="2.5"/><path d="M19 17.5V9"/></svg>',
 queue:S+'<path d="M4 6h16M4 11h16M4 16h7"/><path d="M15 14.5l5 3-5 3z" fill="currentColor"/></svg>',
 pc:S+'<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg>',
 play:F+'<path d="M7 4.5v15l13-7.5z"/></svg>',
 pause:F+'<rect x="6" y="4.5" width="4" height="15" rx="1"/><rect x="14" y="4.5" width="4" height="15" rx="1"/></svg>',
 prev:F+'<rect x="4.5" y="5" width="2.5" height="14" rx="1"/><path d="M20 5v14L8.5 12z"/></svg>',
 next:F+'<rect x="17" y="5" width="2.5" height="14" rx="1"/><path d="M4 5v14l11.5-7z"/></svg>',
 more:F+'<circle cx="5" cy="12" r="1.9"/><circle cx="12" cy="12" r="1.9"/><circle cx="19" cy="12" r="1.9"/></svg>',
 plus:S+'<path d="M12 5v14M5 12h14"/></svg>',
 x:S+'<path d="M6 6l12 12M18 6L6 18"/></svg>',
 chev:S+'<path d="M9 5l7 7-7 7"/></svg>',
 back:S+'<path d="M15 5l-7 7 7 7"/></svg>',
 note:S+'<path d="M9 17V6l10-2v11"/><circle cx="7" cy="17" r="2.5"/><circle cx="17" cy="15" r="2.5"/></svg>',
 shuffle:S+'<path d="M3 7h3c5 0 5 10 10 10h4M3 17h3c1.6 0 2.8-.8 3.8-2M13.6 9C14.6 7.8 15.8 7 17.5 7H21"/><path d="M18 4.5L20.5 7 18 9.5M18 14.5l2.5 2.5-2.5 2.5"/></svg>',
 repeat:S+'<path d="M4 11V9a3 3 0 0 1 3-3h12M16 3l3 3-3 3M20 13v2a3 3 0 0 1-3 3H5M8 21l-3-3 3-3"/></svg>',
 voldown:S+'<path d="M3 9.5h3.5L11 6v12l-4.5-3.5H3z" fill="currentColor"/><path d="M15 12h6"/></svg>',
 volup:S+'<path d="M3 9.5h3.5L11 6v12l-4.5-3.5H3z" fill="currentColor"/><path d="M15 12h6M18 9v6"/></svg>',
 home:S+'<path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4.5v-6h-5v6H5a1 1 0 0 1-1-1z"/></svg>',
 heart:S+'<path d="M12 20s-7.5-4.6-7.5-10.3A4.2 4.2 0 0 1 12 7.2a4.2 4.2 0 0 1 7.5 2.5C19.5 15.4 12 20 12 20z"/></svg>',
 hearton:F+'<path d="M12 20s-7.5-4.6-7.5-10.3A4.2 4.2 0 0 1 12 7.2a4.2 4.2 0 0 1 7.5 2.5C19.5 15.4 12 20 12 20z"/></svg>',
 down:S+'<path d="M4 9l8 7 8-7"/></svg>',
 clock:S+'<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>',
 refresh:S+'<path d="M20 12a8 8 0 1 1-2.6-5.9M20 4v4.5h-4.5"/></svg>',
 expand:S+'<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>',
 collapse:S+'<path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/></svg>',
 mute:S+'<path d="M4 9.5h3.5L12 6v12l-4.5-3.5H4z" fill="currentColor"/><path d="M16 9.5l5 5M21 9.5l-5 5"/></svg>',
 check:S+'<path d="M5 12.5l4.5 4.5L19 7.5"/></svg>'
};
function icon(n){var s=document.createElement("span");s.className="ic";s.innerHTML=ICON[n];return s}
function fillIcons(root){(root||document).querySelectorAll("[data-i]").forEach(function(e){e.innerHTML=ICON[e.getAttribute("data-i")]||""})}
fillIcons();
function el(t,c,x){var e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e}
var pin="";
try{pin=localStorage.getItem("amr_pin")||""}catch(e){}
var toastTimer=null;
function toast(t){var e=$("#toast");e.textContent=t;e.classList.add("on");clearTimeout(toastTimer);toastTimer=setTimeout(function(){e.classList.remove("on")},2400)}
function buzz(){try{if(navigator.vibrate)navigator.vibrate(15)}catch(e){}}
function lock(on,err){$("#lock").classList.toggle("on",on);$("#perr").textContent=err||"";if(on)setTimeout(function(){$("#pin").focus()},50)}
function api(path,body){
  var opt={headers:{"X-PIN":pin,"Content-Type":"application/json"}};
  if(body!==undefined){opt.method="POST";opt.body=JSON.stringify(body)}
  return fetch(path,opt).then(function(r){
    return r.json().catch(function(){return {}}).then(function(j){
      if(r.status===401){lock(true,pin?"Wrong PIN":"");throw new Error("PIN needed")}
      if(r.status===429){throw new Error("Too many wrong PINs, wait a minute")}
      if(!r.ok||j.ok===false){throw new Error(j.error||("Error "+r.status))}
      return j});
  });
}
function fail(e){toast(e.message)}

/* ---- sheet (action menu / name box) */
function closeSheet(){$("#sheet").classList.remove("on")}
$("#sheet .sh-bg").addEventListener("click",closeSheet);
function openSheet(title,items){
  var body=$("#sheet .sh-body");body.textContent="";$("#sheet .sh-title").textContent=title||"";
  items.forEach(function(it){
    var b=el("button","sh-item"+(it.danger?" danger":""),it.label);b.type="button";
    if(it.sub){b.appendChild(el("small","",it.sub))}
    b.addEventListener("click",function(){closeSheet();if(it.fn)it.fn()});body.appendChild(b)});
  var c=el("button","sh-item sh-cancel","Cancel");c.type="button";c.addEventListener("click",closeSheet);body.appendChild(c);
  $("#sheet").classList.add("on");
}
function askName(title,value,label,fn){
  var body=$("#sheet .sh-body");body.textContent="";$("#sheet .sh-title").textContent=title;
  var w=el("div","sh-in");var i=el("input");i.type="text";i.maxLength=60;i.value=value||"";i.placeholder="Playlist name";w.appendChild(i);body.appendChild(w);
  function done(){var v=i.value.trim();if(!v){return}closeSheet();fn(v)}
  var ok=el("button","sh-item sh-cancel",label);ok.type="button";ok.addEventListener("click",done);
  var c=el("button","sh-item","Cancel");c.type="button";c.style.textAlign="center";c.addEventListener("click",closeSheet);
  i.addEventListener("keydown",function(e){if(e.key==="Enter"){e.preventDefault();done()}});
  body.appendChild(ok);body.appendChild(c);$("#sheet").classList.add("on");setTimeout(function(){i.focus();i.select()},60);
}

/* ---- transport */
function cmd(a){buzz();api("/api/"+a,{}).then(function(j){
  if(j.via==="queue")toast("Playing from queue: "+j.title);
  else if(j.via==="playlist")toast(j.playlist+": "+j.title);
  setTimeout(poll,600)}).catch(fail)}
document.querySelectorAll("[data-a]").forEach(function(b){b.addEventListener("click",function(){cmd(b.getAttribute("data-a"))})});
$("#now").addEventListener("click",function(){$("#np").classList.add("on");document.body.style.overflow="hidden";refreshPlMode()});
$("#npclose").addEventListener("click",closeNp);
function closeNp(){$("#np").classList.remove("on");document.body.style.overflow=""}
var cur={};
$("#nplike").addEventListener("click",function(){if(!cur.id){toast("Start a song from this page to like it");return}toggleLike({id:cur.id,title:cur.title})});
$("#npshuf").addEventListener("click",function(){setMode({shuffle:!plSt.shuffle})});
$("#nprep").addEventListener("click",function(){setMode({repeat:{off:"all",all:"one",one:"off"}[plSt.repeat]||"off"})});
$("#npq").addEventListener("click",function(){closeNp();setTab("queue")});
function refreshPlMode(){api("/api/playlists").then(function(j){plSt=j;setLiked(j.liked||[]);paintMode()}).catch(function(){})}
function paintMode(){
  $("#npshuf").classList.toggle("on",!!plSt.shuffle);
  var r=$("#nprep");r.classList.toggle("on",plSt.repeat!=="off");
  r.lastChild.textContent=plSt.repeat==="one"?"Repeat 1":"Repeat"}

/* ---- likes */
var liked={};
function setLiked(ids){liked={};(ids||[]).forEach(function(i){liked[i]=1})}
function toggleLike(s){buzz();api("/api/like",{id:s.id}).then(function(j){
  if(j.liked)liked[j.id]=1;else delete liked[j.id];
  toast(j.liked?"Added to Liked Songs":"Removed from Liked Songs");
  if(cur.id===j.id){cur.liked=j.liked;paintLike()}plSig=null;if(tab==="playlists")loadPlaylists(true)}).catch(fail)}
function paintLike(){var b=$("#nplike");b.classList.toggle("on",!!cur.liked);b.querySelector(".ic").innerHTML=ICON[cur.liked?"hearton":"heart"];b.style.opacity=cur.id?"1":".4"}

/* ---- songs */
function thumb(src){var im;if(src){im=el("img","thumb");im.src=src;im.alt="";im.loading="lazy"}else{im=el("div","ph");im.appendChild(icon("note"))}return im}
function mosaic(arts){
  if(arts.length<4)return thumb(arts[0]||"");
  var g=el("div","thumb mos");arts.slice(0,4).forEach(function(a){var im=el("img");im.src=a;im.alt="";im.loading="lazy";g.appendChild(im)});return g}
function songRow(s,cls,onTap,onMore,sub){
  var row=el("div",cls||"srow");
  var b=el("button","song");b.type="button";b.appendChild(thumb(s.art));
  var t=el("div","t");t.appendChild(el("div","n",s.title));t.appendChild(el("div","a",sub||s.artist));b.appendChild(t);
  b.addEventListener("click",onTap);
  var m=el("button","more");m.type="button";m.setAttribute("aria-label","More");m.appendChild(icon("more"));m.addEventListener("click",onMore);
  row.appendChild(b);row.appendChild(m);return row}
function songMenu(s,extra,fromSearch){
  var items=[{label:liked[s.id]?"Unlike":"Like",fn:function(){toggleLike(s)}},
    {label:"Play now",fn:function(){play(s)}},
    {label:"Play next",fn:function(){queueAdd(s,true)}},
    {label:"Add to queue",fn:function(){queueAdd(s,false)}},
    {label:"Add to playlist…",fn:function(){addToPlaylist(s)}}];
  if(fromSearch)items=items.map(function(it){var f=it.fn;return {label:it.label,fn:function(){pick(s);f()}}});
  var d=dstack.length?dstack[dstack.length-1]:null;
  if(s.album_id&&!(d&&d.k==="album"&&d.id===s.album_id))items.push({label:"Go to Album",fn:function(){openAlbum(s.album_id)}});
  if(s.artist_id&&!(d&&d.k==="artist"&&d.id===s.artist_id))items.push({label:"Go to Artist",fn:function(){openArtist(s.artist_id)}});
  openSheet(s.title+" — "+s.artist,items.concat(extra||[]));
}
var resMode="recents",skind="songs";
function emptyState(){
  if(skind==="songs"){showRecents();return}
  resMode="albums-empty";var box=$("#results");box.textContent="";
  var m=el("div","","Search for an album or an artist to find albums. Open one to see its songs, play it or add it to your library.");m.id="msg";box.appendChild(m)}
function showRecents(){
  resMode="recents";
  api("/api/history").then(function(j){
    if(resMode!=="recents")return;
    var box=$("#results");box.textContent="";var q=j.picks||[];
    if(!q.length){var m=el("div","","Search for a song, then tap it to play on your PC. Songs you pick show up here.");m.id="msg";box.appendChild(m);return}
    var h=el("div","sec");h.appendChild(el("h2","","Recently Searched"));
    var c=el("button","","Clear");c.type="button";c.addEventListener("click",function(){api("/api/history/clear",{}).then(showRecents).catch(fail)});h.appendChild(c);box.appendChild(h);
    q.forEach(function(s){
      box.appendChild(songRow(s,"srow",function(){pick(s);play(s)},function(){
        songMenu(s,[{label:"Remove from recent searches",danger:true,fn:function(){api("/api/history/remove",{id:s.id}).then(showRecents).catch(fail)}}],true)}))})}).catch(function(){})}
function pick(s){api("/api/history/pick",{id:s.id}).catch(function(){})}
$("#q").addEventListener("input",function(){if(!$("#q").value.trim())emptyState()});
$("#q").addEventListener("focus",function(){if(!$("#q").value.trim()&&resMode!=="recents"&&resMode!=="albums-empty")emptyState()});
$("#skind").addEventListener("click",function(e){var b=e.target.closest("button");if(!b)return;var k=b.getAttribute("data-k");if(k===skind)return;
  skind=k;document.querySelectorAll("#skind button").forEach(function(x){x.classList.toggle("on",x===b)});
  $("#q").placeholder=k==="albums"?"Albums or artists":"Songs, albums, artists or an Apple Music link";
  var q=$("#q").value.trim();if(q&&!/^https?:\/\//i.test(q))search(q);else emptyState()});
function show(list){
  resMode="results";
  var box=$("#results");box.textContent="";
  if(!list.length){box.appendChild(el("div","","")).id="msg";$("#msg").textContent="No songs found.";return}
  list.forEach(function(s){
    box.appendChild(songRow(s,"srow",function(){pick(s);play(s)},function(){songMenu(s,null,true)},s.artist+(s.album?" · "+s.album:"")));
  });
}
function search(q){
  resMode="results";var kind=skind;
  var box=$("#results");box.textContent="";var m=el("div","","Searching...");m.id="msg";box.appendChild(m);
  if(kind==="albums"){
    api("/api/albums/search?q="+encodeURIComponent(q)).then(function(j){if(skind!==kind||resMode!=="results")return;showAlbums(j.albums||[])}).catch(function(e){m.textContent=e.message});return}
  api("/api/search?q="+encodeURIComponent(q)).then(function(j){if(skind!==kind||resMode!=="results")return;show(j.results||[])}).catch(function(e){m.textContent=e.message})
}
function play(s){
  buzz();toast("Sending “"+s.title+"” to your PC...");
  api("/api/play",{id:s.id}).then(function(j){
    toast(j.via==="https"?"Opened in the PC's browser (see README: --open)":j.via==="browser"?"Playing in the browser on your PC":"Opened in Apple Music on your PC");
    setTimeout(poll,2500);
  }).catch(fail)
}
$("#sf").addEventListener("submit",function(e){e.preventDefault();var q=$("#q").value.trim();if(!q)return;$("#q").blur();
  if(/^https?:\/\//i.test(q)&&skind==="songs"){
    buzz();api("/api/play",{link:q}).then(function(){toast("Opened on your PC")}).catch(fail);return}
  search(q)});

/* ---- tabs */
var tab="home";
function setTab(t){tab=t;closeNp();closeDetail();
  ["home","results","playlists","queue","pc"].forEach(function(n){$("#pane-"+n).classList.toggle("on",n===t)});
  document.querySelectorAll("#tabs button").forEach(function(b){b.classList.toggle("on",b.getAttribute("data-tab")===t)});
  window.scrollTo(0,0);
  if(t==="queue")loadQueue(true);if(t==="playlists")loadPlaylists(true);if(t==="home")loadHome(false);if(t==="results"&&(resMode==="recents"||resMode==="albums-empty"))emptyState();if(t==="pc")loadCheck()}
document.querySelectorAll("#tabs button").forEach(function(b){b.addEventListener("click",function(){setTab(b.getAttribute("data-tab"))})});

/* ---- home */
function tile(s){
  var w=el("div","tile");var b=el("button","tp");b.type="button";
  var a;if(s.art){a=el("img","art");a.src=s.art.replace("100x100bb","300x300bb");a.alt="";a.loading="lazy"}else{a=el("div","art");a.appendChild(icon("note"))}
  b.appendChild(a);b.appendChild(el("div","n",s.title));b.appendChild(el("div","a",s.artist));
  b.addEventListener("click",function(){play(s)});
  var m=el("button","more");m.type="button";m.setAttribute("aria-label","More");m.appendChild(icon("more"));m.addEventListener("click",function(){songMenu(s)});
  w.appendChild(b);w.appendChild(m);return w}
function shelf(box,title,songs,reason){
  var h=el("div","sec");h.appendChild(el("h2","",title));box.appendChild(h);
  if(reason)box.appendChild(el("div","reason",reason));
  var c=el("div","car");songs.forEach(function(s){c.appendChild(tile(s))});box.appendChild(c)}
var homeLoaded=false;
function loadHome(refresh){
  if(homeLoaded&&!refresh)return;
  if(refresh)toast("Finding new songs…");
  api("/api/home"+(refresh?"?refresh=1":"")).then(function(j){
    homeLoaded=true;setLiked(j.liked||[]);
    var box=$("#home");box.textContent="";
    if(j.recent&&j.recent.length)shelf(box,"Recently Played",j.recent);
    if(j.recs&&j.recs.length)shelf(box,j.reason==="Popular right now"?"Top Songs":"Made for You",j.recs,j.reason);
    noteLib(j.albums);noteLib(j.top_albums);(j.library_albums||[]).forEach(function(a){libAlbums[a.id]=true});
    if(j.albums&&j.albums.length)albumShelf(box,"Albums for You",j.albums,j.albums_reason);
    if(j.top_albums&&j.top_albums.length)albumShelf(box,"Top Albums",j.top_albums);
    if(j.library_albums&&j.library_albums.length)albumShelf(box,"From Your Library",j.library_albums);
    if(j.error&&!(j.recs||[]).length&&!(j.top_albums||[]).length){var e=el("div","cap",j.error);box.appendChild(e)}
    genreSection(box)
  }).catch(function(e){var box=$("#home");box.textContent="";var m=el("div","",e.message);m.id="msg";box.appendChild(m)})}
/* genre shelves under Home */
var genres=[],genreBox=null;
function genreSection(box){
  var h=el("div","sec");h.appendChild(el("h2","","Browse by Genre"));box.appendChild(h);
  var pills=el("div","pills");pills.id="genrebar";box.appendChild(pills);
  genreBox=el("div");genreBox.id="genres";box.appendChild(genreBox);
  api("/api/genres").then(function(j){
    genres=j.genres||[];
    genres.forEach(function(g){var b=el("button","pill",g.name);b.type="button";b.addEventListener("click",function(){showGenre(g,true)});pills.appendChild(b)});
    genres.slice(0,3).forEach(function(g){showGenre(g,false)})}).catch(function(){})}
function showGenre(g,jump){
  var id="gs-"+g.id,old=document.getElementById(id);
  if(old){if(jump)old.scrollIntoView({behavior:"smooth",block:"start"});return}
  var w=el("div","gshelf");w.id=id;
  var h=el("div","sec");h.appendChild(el("h2","",g.name));w.appendChild(h);
  var ld=el("div","gload","Loading…");w.appendChild(ld);
  if(jump)genreBox.insertBefore(w,genreBox.firstChild);else genreBox.appendChild(w);
  if(jump)w.scrollIntoView({behavior:"smooth",block:"start"});
  api("/api/genre?id="+g.id).then(function(j){
    ld.remove();
    if(!(j.songs||[]).length){w.appendChild(el("div","gload","Nothing to show right now."))}
    else{var c=el("div","car");j.songs.forEach(function(s){c.appendChild(tile(s))});w.appendChild(c)}
    api("/api/genre/albums?id="+g.id).then(function(r){
      if(!(r.albums||[]).length||!w.isConnected)return;noteLib(r.albums);
      w.appendChild(el("div","subh","Top Albums"));
      var c2=el("div","car");r.albums.forEach(function(a){c2.appendChild(albumTile(a))});w.appendChild(c2)}).catch(function(){})})
  .catch(function(e){ld.textContent=e.message})}
$("#homere").addEventListener("click",function(){loadHome(true)});

/* ---- queue */
var lastQ=null;
function badge(n){var b=$("#qn");b.textContent=n;b.classList.toggle("on",n>0)}
function loadQueue(force){return api("/api/queue").then(function(j){
  var q=j.queue||[];badge(q.length);
  var sig=JSON.stringify([q,j.auto]);if(!force&&sig===lastQ)return;lastQ=sig;renderQueue(q,j.auto)}).catch(function(){})}
function renderQueue(q,auto){
  var box=$("#queue");box.textContent="";
  var head=el("div");head.id="qhead";
  if(q.length){var c=el("button","","Clear all");c.type="button";
    c.addEventListener("click",function(){openSheet("Remove all "+q.length+" songs from the queue?",[{label:"Clear queue",danger:true,fn:function(){api("/api/queue/clear",{}).then(function(){loadQueue(true)}).catch(fail)}}])});head.appendChild(c)}
  box.appendChild(head);
  if(!q.length){var m=el("div","","Nothing queued. Open “…” on a song and choose Play next or Add to queue.");m.id="msg";box.appendChild(m)}
  q.forEach(function(s,i){
    var r=el("div","qrow");
    r.appendChild(el("div","idx",String(i+1)));r.appendChild(thumb(s.art));
    var t=el("div","t");t.appendChild(el("div","n",s.title));t.appendChild(el("div","a",s.artist));r.appendChild(t);
    var act=el("div","qact");
    var pl=el("button");pl.type="button";pl.appendChild(icon("play"));pl.setAttribute("aria-label","Play now");
    pl.addEventListener("click",function(){buzz();api("/api/queue/play",{qid:s.qid}).then(function(j){toast("Playing: "+j.title);loadQueue(true)}).catch(function(e){toast(e.message);loadQueue(true)})});
    var rm=el("button");rm.type="button";rm.appendChild(icon("x"));rm.setAttribute("aria-label","Remove");
    rm.addEventListener("click",function(){api("/api/queue/remove",{qid:s.qid}).then(function(){loadQueue(true)}).catch(function(e){toast(e.message);loadQueue(true)})});
    act.appendChild(pl);act.appendChild(rm);r.appendChild(act);box.appendChild(r);
  });
  if(q.length){var tip=el("div","cap",auto?"The next song starts by itself when the current one ends, or when you press next.":"Press next to play the queued songs. For automatic start, see the README.");box.appendChild(tip)}
}
function queueAdd(s,front){
  buzz();api("/api/queue/add",{id:s.id,front:front}).then(function(j){
    toast(front?"Will play next: "+s.title:"Added to queue (#"+j.position+"): "+s.title);
    badge(j.count);lastQ=null;if(tab==="queue")loadQueue(true)}).catch(fail)
}

/* ---- playlists */
var plView=null,plSig=null,plSt={shuffle:false,repeat:"off",playing:null},plLists=[],plDetail=null;
function addToPlaylist(s){
  api("/api/playlists").then(function(j){
    var items=(j.playlists||[]).map(function(p){return {label:p.name,sub:p.count+(p.count===1?" song":" songs"),fn:function(){
      api("/api/playlists/add",{pid:p.id,id:s.id}).then(function(r){toast(r.added?"Added to “"+p.name+"”":"Already in “"+p.name+"”");plSig=null}).catch(fail)}}});
    items.unshift({label:"New playlist…",fn:function(){askName("New playlist","","Create",function(name){
      api("/api/playlists/create",{name:name,id:s.id}).then(function(r){toast("Added to new playlist “"+name+"”");plSig=null}).catch(fail)})}});
    openSheet("Add “"+s.title+"” to…",items)}).catch(fail)
}
var libKind="playlists",libList=[];
function loadPlaylists(force){
  var calls=[api("/api/playlists"),plView!==null?api("/api/playlists/"+plView).catch(function(){plView=null;return null}):Promise.resolve(null),
    api("/api/library/albums").catch(function(){return {albums:libList}})];
  return Promise.all(calls).then(function(r){
    var st=r[0],d=r[1]||null;if(plView!==null&&!d)plView=null;
    var sig=JSON.stringify([st,d,plView,r[2].albums,libKind]);if(!force&&sig===plSig)return;plSig=sig;
    libList=r[2].albums||[];libAlbums={};libList.forEach(function(a){libAlbums[a.id]=true});
    plSt=st;setLiked(st.liked||[]);plLists=st.playlists||[];plDetail=d&&d.playlist;renderPlaylists();paintMode()}).catch(function(){})}
function setMode(p){api("/api/playlists/mode",p).then(function(j){plSt=j;plSig=null;paintMode();
  toast(p.shuffle!==undefined?(j.shuffle?"Shuffle on":"Shuffle off"):(j.repeat==="one"?"Repeat this song":j.repeat==="all"?"Repeat playlist":"Repeat off"));
  if(tab==="playlists")loadPlaylists(true)}).catch(fail)}
function nowCard(){
  var box=$("#plnow");box.textContent="";
  var pl=plSt.playing;
  if(!pl)return;
  var c=el("div","card");
  c.appendChild(el("div","l",String(pl.pid).indexOf("album:")===0?"Playing from album":"Playing from playlist"));
  c.appendChild(el("div","v",pl.name));
  var ch=el("div","chips");
  var sh=el("button","chip"+(plSt.shuffle?" on":""));sh.type="button";sh.appendChild(icon("shuffle"));sh.appendChild(document.createTextNode("Shuffle"));
  sh.addEventListener("click",function(){setMode({shuffle:!plSt.shuffle})});
  var nx={off:"all",all:"one",one:"off"}[plSt.repeat]||"off";
  var rp=el("button","chip"+(plSt.repeat!=="off"?" on":""));rp.type="button";rp.appendChild(icon("repeat"));
  rp.appendChild(document.createTextNode(plSt.repeat==="one"?"Repeat 1":plSt.repeat==="all"?"Repeat all":"Repeat"));
  rp.addEventListener("click",function(){setMode({repeat:nx})});
  ch.appendChild(sh);ch.appendChild(rp);
  if(pl){var st=el("button","chip");st.type="button";st.textContent="Stop";st.addEventListener("click",function(){api("/api/playlists/stop",{}).then(function(){plSig=null;loadPlaylists(true)}).catch(fail)});ch.appendChild(st)}
  c.appendChild(ch);box.appendChild(c);
}
function renderPlaylists(){
  var head=$("#plhead"),list=$("#pl");head.textContent="";list.textContent="";
  nowCard();
  if(plView===null){
    var h=el("div","hrow");h.appendChild(el("h1","","Library"));
    var nb=el("button","ib");nb.type="button";nb.id="plnew";nb.setAttribute("aria-label","New playlist");nb.appendChild(icon("plus"));
    nb.addEventListener("click",function(){askName("New playlist","","Create",function(name){
      api("/api/playlists/create",{name:name}).then(function(r){toast("Created “"+name+"”");plView=r.playlist.id;loadPlaylists(true)}).catch(fail)})});
    h.appendChild(nb);head.appendChild(h);
    var sg=el("div","seg2");sg.id="libkind";
    [["playlists","Playlists"],["albums","Albums"]].forEach(function(k){var b=el("button",libKind===k[0]?"on":"",k[1]);b.type="button";
      b.addEventListener("click",function(){libKind=k[0];plSig=null;renderPlaylists()});sg.appendChild(b)});
    head.appendChild(sg);
    if(libKind==="albums"){nb.style.visibility="hidden";
      if(!libList.length){var ma=el("div","","No albums yet. Find one in Search → Albums, or on Home, and tap Add to Library.");ma.id="msg";list.appendChild(ma);return}
      var g=el("div","agrid");libList.forEach(function(a){g.appendChild(albumTile(a))});list.appendChild(g);return}
    if(plLists.length<2){var m=el("div","cap","Tap + to make a playlist, then add songs with “…” → Add to playlist. Like songs with the heart to fill Liked Songs.");list.appendChild(m)}
    plLists.forEach(function(p){
      var r=el("div","prow");var b=el("button","song");b.type="button";
      if(p.special){var la=el("div","thumb likedart");la.appendChild(icon("hearton"));b.appendChild(la)}else b.appendChild(mosaic(p.art||[]));
      var t=el("div","t");t.appendChild(el("div","n",p.name));t.appendChild(el("div","a",p.count+(p.count===1?" song":" songs")));b.appendChild(t);
      var ch=el("span","chev");ch.appendChild(icon("chev"));b.appendChild(ch);
      b.addEventListener("click",function(){plView=p.id;plSig=null;loadPlaylists(true)});
      r.appendChild(b);list.appendChild(r)});
    return}
  var d=plDetail,songs=d.songs||[],cur=plSt.playing&&plSt.playing.pid===d.id?plSt.playing.song:null;
  var bk=el("button","link");bk.type="button";bk.appendChild(icon("back"));bk.appendChild(document.createTextNode("Library"));
  bk.addEventListener("click",function(){plView=null;plSig=null;loadPlaylists(true)});head.appendChild(bk);
  var hr=el("div","hrow");hr.appendChild(el("h1","",d.name));
  var mb=el("button","ib");mb.type="button";mb.setAttribute("aria-label","Playlist options");mb.appendChild(icon("more"));
  mb.addEventListener("click",function(){openSheet(d.name,[
    {label:"Rename",fn:function(){askName("Rename playlist",d.name,"Save",function(n){api("/api/playlists/rename",{pid:d.id,name:n}).then(function(){plSig=null;loadPlaylists(true)}).catch(fail)})}},
    {label:"Delete playlist",danger:true,fn:function(){openSheet("Delete “"+d.name+"”?",[{label:"Delete",danger:true,fn:function(){api("/api/playlists/delete",{pid:d.id}).then(function(){plView=null;plSig=null;loadPlaylists(true)}).catch(fail)}}])}}])});
  if(d.id!==0)hr.appendChild(mb);head.appendChild(hr);
  head.appendChild(el("div","sub",songs.length+(songs.length===1?" song":" songs")));
  if(songs.length){
    var bt=el("div","btns");
    var pb=el("button","p");pb.type="button";pb.id="plplay";pb.appendChild(icon("play"));pb.appendChild(document.createTextNode("Play"));
    pb.addEventListener("click",function(){playPlaylist(d.id,null,false)});
    var sb=el("button");sb.type="button";sb.id="plshuf";sb.appendChild(icon("shuffle"));sb.appendChild(document.createTextNode("Shuffle"));
    sb.addEventListener("click",function(){playPlaylist(d.id,null,true)});
    bt.appendChild(pb);bt.appendChild(sb);list.appendChild(bt)}
  else{var m2=el("div","",d.id===0?"Songs you like show up here. Tap the heart on the Now Playing screen, or “…” → Like on any song.":"This playlist is empty. In Search, open “…” on a song and choose Add to playlist.");m2.id="msg";list.appendChild(m2)}
  songs.forEach(function(s,i){
    var row=songRow(s,"prow"+(s.id===cur?" cur":""),function(){playPlaylist(d.id,s.id,null)},function(){
      var ex=d.id===0?[]:[{label:"Move up",fn:function(){movePl(d.id,s.id,-1)}},{label:"Move down",fn:function(){movePl(d.id,s.id,1)}},
        {label:"Remove from playlist",danger:true,fn:function(){api("/api/playlists/remove",{pid:d.id,id:s.id}).then(function(){plSig=null;loadPlaylists(true)}).catch(fail)}}];
      songMenu(s,ex)});
    list.appendChild(row)});
}
function movePl(pid,id,delta){api("/api/playlists/move",{pid:pid,id:id,delta:delta}).then(function(){plSig=null;loadPlaylists(true)}).catch(fail)}
function playPlaylist(pid,id,shuffle){
  buzz();var body={pid:pid};if(id)body.id=id;if(shuffle!==null)body.shuffle=shuffle;
  toast("Starting playlist…");
  api("/api/playlists/play",body).then(function(j){plSt=j;toast("Playing: "+j.title);plSig=null;loadPlaylists(true);setTimeout(poll,2500)}).catch(fail)}


/* ---- albums and artists */
var libAlbums={},dstack=[],dtoken=0;
function inLib(a){return libAlbums[a.id]!==undefined?libAlbums[a.id]:!!a.in_library}
function noteLib(list){(list||[]).forEach(function(a){if(a.in_library!==undefined)libAlbums[a.id]=!!a.in_library})}
function bigArt(src,n){return src?src.replace("100x100bb",n+"x"+n+"bb"):""}
function fmtDur(ms){if(!ms)return"";var m=Math.floor(ms/60000),s=Math.floor(ms/1000)%60;return m+":"+(s<10?"0":"")+s}
function albumSub(a){return [a.artist,a.year].filter(Boolean).join(" · ")}
function albumTile(a){
  var w=el("div","tile");var b=el("button","tp");b.type="button";
  var im;if(a.art){im=el("img","art cov");im.src=bigArt(a.art,300);im.alt="";im.loading="lazy"}else{im=el("div","art cov");im.appendChild(icon("note"))}
  b.appendChild(im);b.appendChild(el("div","n",a.title));b.appendChild(el("div","a",a.artist));
  b.addEventListener("click",function(){openAlbum(a.id)});
  var m=el("button","more");m.type="button";m.setAttribute("aria-label","More");m.appendChild(icon("more"));m.addEventListener("click",function(){albumMenu(a)});
  w.appendChild(b);w.appendChild(m);return w}
function albumShelf(box,title,albums,reason){
  var h=el("div","sec");h.appendChild(el("h2","",title));box.appendChild(h);
  if(reason)box.appendChild(el("div","reason",reason));
  var c=el("div","car");albums.forEach(function(a){c.appendChild(albumTile(a))});box.appendChild(c)}
function showAlbums(list){
  resMode="results";var box=$("#results");box.textContent="";
  if(!list.length){var m=el("div","","No albums found.");m.id="msg";box.appendChild(m);return}
  noteLib(list);
  list.forEach(function(a){
    var row=el("div","srow");var b=el("button","song");b.type="button";b.appendChild(thumb(a.art));
    var t=el("div","t");t.appendChild(el("div","n",a.title));t.appendChild(el("div","a",albumSub(a)));b.appendChild(t);
    b.addEventListener("click",function(){openAlbum(a.id)});
    var ad=el("button","more");ad.type="button";
    function paintAd(){var on=inLib(a);ad.classList.toggle("on",on);ad.setAttribute("aria-label",on?"In Library":"Add to Library");ad.innerHTML=ICON[on?"check":"plus"]}
    paintAd();ad.addEventListener("click",function(){toggleLib(a,paintAd)});
    var m=el("button","more");m.type="button";m.setAttribute("aria-label","More");m.appendChild(icon("more"));m.addEventListener("click",function(){albumMenu(a)});
    row.appendChild(b);row.appendChild(ad);row.appendChild(m);box.appendChild(row)})}
function toggleLib(a,after){
  buzz();
  function go(){var add=!inLib(a);
    api(add?"/api/library/albums/add":"/api/library/albums/remove",{id:a.id}).then(function(){
      libAlbums[a.id]=add;a.in_library=add;toast(add?"Added “"+a.title+"” to your Library":"Removed from your Library");
      plSig=null;if(tab==="playlists"&&!dstack.length)loadPlaylists(true);if(after)after()}).catch(fail)}
  if(inLib(a))openSheet("Remove “"+a.title+"” from your library?",[{label:"Remove",danger:true,fn:go}]);else go()}
function playAlbum(a,songId,shuffle){
  buzz();var body={id:a.id};if(songId)body.song_id=songId;if(shuffle!==null&&shuffle!==undefined)body.shuffle=shuffle;
  toast("Starting “"+a.title+"”…");
  api("/api/albums/play",body).then(function(j){plSt=j;toast("Playing: "+j.title);plSig=null;paintMode();setTimeout(poll,2500)}).catch(fail)}
function queueAlbum(a,front){
  buzz();api("/api/albums/queue",{id:a.id,front:front}).then(function(j){
    toast((front?"Playing next: ":"Added to queue: ")+a.title+" ("+j.added+(j.added===1?" song)":" songs)"));badge(j.count);lastQ=null;if(tab==="queue")loadQueue(true)}).catch(fail)}
function albumMenu(a){
  var items=[{label:"Play",fn:function(){playAlbum(a,null,false)}},{label:"Shuffle",fn:function(){playAlbum(a,null,true)}},
    {label:"Play next",fn:function(){queueAlbum(a,true)}},{label:"Add to queue",fn:function(){queueAlbum(a,false)}},
    {label:inLib(a)?"Remove from Library":"Add to Library",danger:inLib(a),fn:function(){toggleLib(a,paintDetailLib)}}];
  var d=dstack.length?dstack[dstack.length-1]:null;
  if(a.artist_id&&!(d&&d.k==="artist"&&d.id===a.artist_id))items.push({label:"Go to Artist",fn:function(){openArtist(a.artist_id)}});
  openSheet(a.title+" — "+a.artist,items)}
function openDetail(kind,id){dstack.push({k:kind,id:id});renderDetail()}
function openAlbum(id){closeNp();openDetail("album",String(id))}
function openArtist(id){closeNp();openDetail("artist",String(id))}
function backDetail(){dstack.pop();if(dstack.length)renderDetail();else closeDetail()}
function closeDetail(){dstack=[];dtoken++;document.body.classList.remove("dv");$("#detail").textContent="";dAlbum=null}
var dAlbum=null;
function renderDetail(){
  var d=dstack[dstack.length-1],box=$("#detail"),my=++dtoken;
  document.body.classList.add("dv");box.textContent="";dAlbum=null;window.scrollTo(0,0);
  var bk=el("button","link");bk.type="button";bk.id="dback";bk.appendChild(icon("back"));bk.appendChild(document.createTextNode("Back"));bk.addEventListener("click",backDetail);box.appendChild(bk);
  var m=el("div","","Loading…");m.id="msg";box.appendChild(m);
  api(d.k==="album"?"/api/album?id="+encodeURIComponent(d.id):"/api/artist?id="+encodeURIComponent(d.id)).then(function(j){
    if(my!==dtoken)return;m.remove();if(d.k==="album")paintAlbum(box,j);else paintArtist(box,j)})
  .catch(function(e){if(my!==dtoken)return;m.textContent=e.message})}
function paintDetailLib(){var b=$("#albib");if(!b||!dAlbum)return;var on=inLib(dAlbum.a);
  b.classList.toggle("on",on);b.textContent="";b.appendChild(icon(on?"check":"plus"));b.appendChild(document.createTextNode(on?"In Library":"Add to Library"))}
function markCur(){var id=cur.id||(plSt.playing&&plSt.playing.song)||"";
  document.querySelectorAll("#detail [data-id]").forEach(function(r){r.classList.toggle("cur",String(id)!==""&&r.getAttribute("data-id")===String(id))})}
function paintAlbum(box,j){
  var a=j.album,songs=j.songs||[];noteLib([a]);dAlbum={a:a,songs:songs};
  var wrap=el("div","adetail");
  var h=el("div","ahead");
  var cv;if(a.art){cv=el("img","cover");cv.src=bigArt(a.art,600);cv.alt=""}else{cv=el("div","cover");cv.appendChild(icon("note"))}
  h.appendChild(cv);h.appendChild(el("h1","",a.title));
  var by=el("button","by",a.artist);by.type="button";if(a.artist_id)by.addEventListener("click",function(){openArtist(a.artist_id)});h.appendChild(by);
  h.appendChild(el("div","meta",[a.genre,a.year].filter(Boolean).join(" · ")));
  var bt=el("div","btns");
  var pb=el("button","p");pb.type="button";pb.id="alplay";pb.appendChild(icon("play"));pb.appendChild(document.createTextNode("Play"));pb.addEventListener("click",function(){playAlbum(a,null,false)});
  var sb=el("button");sb.type="button";sb.id="alshuf";sb.appendChild(icon("shuffle"));sb.appendChild(document.createTextNode("Shuffle"));sb.addEventListener("click",function(){playAlbum(a,null,true)});
  bt.appendChild(pb);bt.appendChild(sb);h.appendChild(bt);
  var b2=el("div","btns");
  var lb=el("button");lb.type="button";lb.id="albib";lb.addEventListener("click",function(){toggleLib(a,paintDetailLib)});
  var mb=el("button","sq");mb.type="button";mb.id="almore";mb.setAttribute("aria-label","More");mb.appendChild(icon("more"));mb.addEventListener("click",function(){albumMenu(a)});
  b2.appendChild(lb);b2.appendChild(mb);h.appendChild(b2);
  wrap.appendChild(h);
  var list=el("div","alist");
  if(!songs.length){var e=el("div","","This album has no songs available here.");e.id="msg";list.appendChild(e)}
  var discs={};songs.forEach(function(s){discs[s.disc||1]=1});var multi=Object.keys(discs).length>1,lastDisc=null;
  songs.forEach(function(s,i){
    if(multi&&s.disc!==lastDisc){lastDisc=s.disc;list.appendChild(el("div","dischead","Disc "+s.disc))}
    var row=el("div","prow arow");row.setAttribute("data-id",s.id);
    var b=el("button","song");b.type="button";b.appendChild(el("div","idx",String(s.n||i+1)));
    var t=el("div","t");t.appendChild(el("div","n",s.title));if(s.artist&&s.artist!==a.artist)t.appendChild(el("div","a",s.artist));b.appendChild(t);
    b.appendChild(el("div","dur",fmtDur(s.ms)));
    b.addEventListener("click",function(){playAlbum(a,s.id,null)});
    var mo=el("button","more");mo.type="button";mo.setAttribute("aria-label","More");mo.appendChild(icon("more"));mo.addEventListener("click",function(){songMenu(s)});
    row.appendChild(b);row.appendChild(mo);list.appendChild(row)});
  if(songs.length){
    var mins=Math.round((a.ms||0)/60000),parts=[songs.length+(songs.length===1?" song":" songs")];
    if(mins)parts.push(mins+(mins===1?" minute":" minutes"));
    var f=el("div","afoot");f.appendChild(el("div","",parts.join(", ")));
    if(a.date){var p=a.date.split("-"),dt=new Date(+p[0],(+p[1]||1)-1,+p[2]||1);if(!isNaN(dt))f.appendChild(el("div","",dt.toLocaleDateString(undefined,{year:"numeric",month:"long",day:"numeric"})))}
    if(a.copyright)f.appendChild(el("div","",a.copyright));list.appendChild(f)}
  wrap.appendChild(list);box.appendChild(wrap);paintDetailLib();markCur()}
function paintArtist(box,j){
  var ar=j.artist,albums=j.albums||[],songs=j.songs||[];noteLib(albums);
  box.appendChild(el("h1","",ar.name));
  if(ar.genre)box.appendChild(el("div","sub",ar.genre));
  if(songs.length){
    var h=el("div","sec");h.appendChild(el("h2","","Top Songs"));box.appendChild(h);
    var l=el("div","alist");
    songs.slice(0,6).forEach(function(s){var row=songRow(s,"srow",function(){play(s)},function(){songMenu(s)},s.album||s.artist);row.setAttribute("data-id",s.id);l.appendChild(row)});
    box.appendChild(l)}
  var h2=el("div","sec");h2.appendChild(el("h2","","Albums"));box.appendChild(h2);
  if(!albums.length){box.appendChild(el("div","cap","No albums found for this artist."));return}
  var g=el("div","agrid");albums.forEach(function(a){g.appendChild(albumTile(a))});box.appendChild(g);markCur()}
$("#npmore").addEventListener("click",function(){
  if(!cur.id){toast("Start a song from this page first");return}
  var s={id:cur.id,title:cur.title||"",artist:$("#npa").textContent,album_id:cur.album_id,artist_id:cur.artist_id};
  var items=[];
  if(cur.album_id)items.push({label:"Go to Album",fn:function(){openAlbum(cur.album_id)}});
  if(cur.artist_id)items.push({label:"Go to Artist",fn:function(){openArtist(cur.artist_id)}});
  items.push({label:"Add to playlist…",fn:function(){addToPlaylist(s)}});
  items.push({label:"Add to queue",fn:function(){queueAdd(s,false)}});
  openSheet(s.title+(s.artist?" — "+s.artist:""),items)});

/* ---- PC tab */
$("#pf").addEventListener("submit",function(e){e.preventDefault();var v=$("#pin").value.trim();if(!v)return;pin=v;
  api("/api/ping").then(function(){try{localStorage.setItem("amr_pin",pin)}catch(e){}lock(false);start()}).catch(function(err){if(err.message!=="PIN needed")lock(true,err.message)})});
var mode="browser",busy=false;
function showMode(j){
  mode=j.mode==="pc"?"pc":"browser";
  var bs=document.querySelectorAll("#seg button");
  for(var i=0;i<bs.length;i++){var on=bs[i].getAttribute("data-m")===mode;bs[i].classList.toggle("on",on);bs[i].setAttribute("aria-pressed",on?"true":"false")}
  var name=mode==="pc"?"PC app":"Browser";
  $("#ob").textContent="Open "+name;$("#cb").textContent="Close "+name;
  function row(id,label,open,extra){var d=$(id);d.classList.toggle("open",!!open);d.querySelector("span").textContent=label+": "+(open?"open":"closed")+(open&&extra?" ("+extra+")":"")}
  row("#sb","Browser",j.browser_open,j.browser_ready?"":"helper not connected");
  row("#sp","PC app",j.pc_open,"");
}
function setBusy(b){busy=b;$("#ob").disabled=b;$("#cb").disabled=b}
$("#seg").addEventListener("click",function(e){var m=e.target.closest("button");if(!m||busy)return;buzz();
  api("/api/mode",{mode:m.getAttribute("data-m")}).then(function(j){showMode(j);toast(j.mode==="pc"?"PC app (lossless) selected":"Browser (256 kbps) selected")}).catch(fail)});
$("#ob").addEventListener("click",function(){if(busy)return;buzz();setBusy(true);
  api("/api/open",{}).then(function(j){toast(j.loading?"Still opening, give it a few seconds":j.already?"Already open":(j.target==="pc"?"Starting the Apple Music app":"Opening Apple Music in Brave"));return api("/api/mode")}).then(showMode).catch(fail).then(function(){setBusy(false)})});
$("#cb").addEventListener("click",function(){if(busy)return;buzz();setBusy(true);
  api("/api/close",{}).then(function(j){toast(j.closed?"Closed":"Nothing to close");return api("/api/mode")}).then(showMode).catch(fail).then(function(){setBusy(false)})});

/* ---- full screen: hides the browser's own bars (works on plain http, needs one tap) */
var fsOn=true;
try{fsOn=localStorage.getItem("amr_fs")!=="0"}catch(e){}
var rootEl=document.documentElement;
var canFs=!!(rootEl.requestFullscreen||rootEl.webkitRequestFullscreen);
/* ---- setup check for this phone: what is working and how to fix what is not */
function chkRow(st,t,d){return'<div class="chk '+st+'"><i></i><div><b>'+t+'</b><span>'+d+'</span></div></div>'}
function runCheck(j){
  var ua=navigator.userAgent||"",rows=[];
  rows.push(chkRow("ok","Connected to the PC","This phone found the PC and the PIN is right."));
  if(!j)rows[0]=chkRow("warn","Connection to the PC","Could not reach the PC just now. Is the remote running (open Apple Music Remote on the PC) and are both on the same Wi-Fi?");
  if(j){
    if(j.mode==="pc")rows.push(chkRow("ok","Player: Apple Music app (lossless)","Songs play in the Apple Music app on the PC."));
    else if(j.browser_ready)rows.push(chkRow("ok","Player: browser helper connected","Songs play in Brave on the PC without interrupting anything."));
    else rows.push(chkRow("warn","Player: browser helper not connected","On the PC open Apple Music Remote, find Setup check and press the button next to Browser helper extension. Then open Apple Music from here."));
  }
  var app=false;try{app=(window.matchMedia&&matchMedia("(display-mode: standalone)").matches)||navigator.standalone===true}catch(e){}
  rows.push(app?chkRow("ok","Opened as an app","This is the home-screen app."):chkRow("info","Add to Home screen","Chrome menu (three dots) > Add to Home screen. You get a one-tap icon that opens full screen."));
  if(/Firefox|SamsungBrowser/i.test(ua))rows.push(chkRow("info","Use Chrome","Chrome gives the best full-screen app and icon. Open this address in Chrome."));
  rows.push(chkRow("info","Keep it connected","If it stops responding after the screen was off: Android Settings > Apps > Chrome > Battery > Unrestricted."));
  rows.push(canFs?chkRow("ok","Full screen","Available. Turn it on or off with the switch above."):chkRow("info","Full screen","This browser does not allow it. Add to Home screen to get the same look."));
  $("#chklist").innerHTML=rows.join("");
}
function loadCheck(){api("/api/mode").then(function(j){showMode(j);runCheck(j)}).catch(function(){runCheck(null)})}
$("#chkbtn").addEventListener("click",function(){buzz();loadCheck()});
try{if(!localStorage.getItem("amr_chk")){localStorage.setItem("amr_chk","1");setTimeout(function(){toast("Tip: PC tab > Setup check")},2500)}}catch(e){}

function inFs(){return !!(document.fullscreenElement||document.webkitFullscreenElement)}
function enterFs(){if(!canFs||inFs())return;
  try{var f=rootEl.requestFullscreen||rootEl.webkitRequestFullscreen;var p=f.call(rootEl,{navigationUI:"hide"});if(p&&p.catch)p.catch(function(){})}catch(e){}}
function exitFs(){try{var f=document.exitFullscreen||document.webkitExitFullscreen;if(f&&inFs())f.call(document)}catch(e){}}
function paintFs(){var b=$("#fssw");b.classList.toggle("on",fsOn);b.setAttribute("aria-checked",fsOn?"true":"false");
  var f=$("#fsbtn"),on=inFs();f.querySelector(".ic").innerHTML=ICON[on?"collapse":"expand"];f.setAttribute("aria-label",on?"Exit full screen":"Full screen")}
if(!canFs){$("#fsrow").style.display="none";$("#fsbtn").style.display="none"}
paintFs();
function saveFs(){try{localStorage.setItem("amr_fs",fsOn?"1":"0")}catch(e){}}
document.addEventListener("click",function(e){if(fsOn&&!inFs()&&!e.target.closest("#fssw,#fsbtn"))enterFs()},true);
$("#fssw").addEventListener("click",function(){fsOn=!fsOn;saveFs();paintFs();if(fsOn)enterFs();else exitFs()});
$("#fsbtn").addEventListener("click",function(){buzz();if(inFs()){fsOn=false;saveFs();exitFs()}else{fsOn=true;saveFs();enterFs()}paintFs()});
["fullscreenchange","webkitfullscreenchange"].forEach(function(n){document.addEventListener(n,paintFs)});

/* ---- now playing + polling */
function setPlaying(p){document.querySelectorAll('[data-a="playpause"] .ic').forEach(function(b){b.innerHTML=ICON[p?"pause":"play"]})}
var lastArt=null;
function paintVol(j){
  var bar=$("#volbar");if(typeof j.volume!=="number"){bar.hidden=true;return}
  bar.hidden=false;bar.classList.toggle("muted",!!j.muted);
  $("#volfill").style.width=(j.muted?0:j.volume)+"%";
  $("#voltxt").textContent=j.muted?"Muted":j.volume+"%";
  bar.querySelector(".vtrack").setAttribute("aria-valuenow",String(j.volume));
  $("#volic").innerHTML=ICON[j.muted||j.volume===0?"mute":j.volume<50?"voldown":"volup"]}
function paintNow(j){
  paintVol(j);
  var title=j.title||"Not playing",artist=j.title?(j.artist||""):"";
  $("#now .nt").textContent=title;$("#now .na").textContent=artist;$("#npt").textContent=title;$("#npa").textContent=artist;
  cur={id:j.id||null,title:j.title,liked:!!j.liked,art:j.art||"",album_id:j.album_id||"",artist_id:j.artist_id||""};paintLike();markCur();
  if(cur.art!==lastArt){lastArt=cur.art;
    [$("#nart"),$("#npart")].forEach(function(b,i){b.textContent="";if(cur.art){var im=el("img");im.alt="";im.src=i?cur.art.replace("100x100bb","600x600bb"):cur.art;b.appendChild(im)}else b.appendChild(icon("note"))});
    $("#npbg").style.backgroundImage=cur.art?"url(\""+cur.art+"\")":""}
  setPlaying(!!j.playing);nsUpdate(j)}
function poll(){
  if(document.hidden||!pin)return;
  api("/api/mode").then(showMode).catch(function(){});
  loadQueue(false);
  if(tab==="playlists")loadPlaylists(false);
  if($("#np").classList.contains("on"))refreshPlMode();
  api("/api/now").then(paintNow).catch(function(){});
}
setInterval(function(){if(!document.hidden&&pin&&$("#np").classList.contains("on"))api("/api/now").then(paintNow).catch(function(){})},1200);
setInterval(poll,3000);document.addEventListener("visibilitychange",poll);
/* ---- notification and lock screen controls (Media Session).
   Chrome only shows a media notification for a page that is really playing media, so while this is on the page plays
   a silent loop. It is playing while the PC plays and paused while the PC is paused, so the notification shows the right button. */
var NS={on:false,vol:false,quiet:false,aud:null,started:false,key:"",st:"",hold:0};
try{NS.on=localStorage.getItem("amr_ns")==="1";NS.vol=localStorage.getItem("amr_nsv")==="1";NS.quiet=localStorage.getItem("amr_nsq2")==="1"}catch(e){}
var canNs=("mediaSession" in navigator)&&typeof MediaMetadata==="function"&&typeof Audio==="function"&&typeof Blob==="function";
function nsSave(){try{localStorage.setItem("amr_ns",NS.on?"1":"0");localStorage.setItem("amr_nsv",NS.vol?"1":"0");localStorage.setItem("amr_nsq2",NS.quiet?"1":"0")}catch(e){}}
function nsWav(){
  var n=80000,b=new Uint8Array(44+n),v=new DataView(b.buffer);
  function s(o,t){for(var i=0;i<t.length;i++)b[o+i]=t.charCodeAt(i)}
  s(0,"RIFF");v.setUint32(4,36+n,true);s(8,"WAVEfmt ");v.setUint32(16,16,true);v.setUint16(20,1,true);v.setUint16(22,1,true);
  v.setUint32(24,8000,true);v.setUint32(28,8000,true);v.setUint16(32,1,true);v.setUint16(34,8,true);s(36,"data");v.setUint32(40,n,true);
  for(var i=0;i<n;i++)b[44+i]=128;
  return URL.createObjectURL(new Blob([b],{type:"audio/wav"}))}
function nsAudio(){if(!NS.aud){var a=new Audio();a.src=nsWav();a.loop=true;a.preload="auto";NS.aud=a}NS.aud.muted=NS.quiet;return NS.aud}
function nsSay(t){NS.st=t;var e=$("#nsst");if(e)e.textContent=t}
function nsRefresh(){if(pin)api("/api/now").then(paintNow).catch(function(){})}
function ncmd(a){api("/api/"+a,{}).then(function(){setTimeout(nsRefresh,700)}).catch(function(){})}
function nsPlaying(p){
  var a=NS.aud;if(!a)return;
  try{navigator.mediaSession.playbackState=p?"playing":"paused"}catch(e){}
  if(p){var r=a.play();if(r&&r.catch)r.catch(function(){})}else a.pause()}
function nsHandlers(on){
  var ms=navigator.mediaSession;
  function set(n,f){try{ms.setActionHandler(n,on?f:null)}catch(e){}}
  set("play",function(){nsPlaying(true);ncmd("playpause")});
  set("pause",function(){nsPlaying(false);ncmd("playpause")});
  set("previoustrack",function(){ncmd("prev")});
  set("nexttrack",function(){ncmd("next")});
  var vd=on&&NS.vol;
  try{ms.setActionHandler("seekbackward",vd?function(){ncmd("voldown")}:null)}catch(e){}
  try{ms.setActionHandler("seekforward",vd?function(){ncmd("volup")}:null)}catch(e){}}
function nsArt(u){
  if(!u)return [];
  var t=/[.]png([?]|$)/i.test(u)?"image/png":/[.]jpe?g([?]|$)/i.test(u)?"image/jpeg":"";
  return [["96x96","100x100bb"],["256x256","256x256bb"],["512x512","512x512bb"]].map(function(p){
    var o={src:u.replace("100x100bb",p[1]),sizes:p[0]};if(t)o.type=t;return o})}
function nsUpdate(j){
  if(!NS.on||!canNs||!NS.started)return;
  var ms=navigator.mediaSession;
  if(Date.now()<NS.hold&&(!j||!j.title))return;
  if(!j||!j.title){NS.key="";try{ms.metadata=null}catch(e){}nsPlaying(false);return}
  var key=[j.title,j.artist||"",j.album||"",j.art||""].join("|");
  if(key!==NS.key){NS.key=key;
    try{ms.metadata=new MediaMetadata({title:j.title,artist:j.artist||"",album:j.album||"",artwork:nsArt(j.art||"")})}catch(e){}}
  nsPlaying(!!j.playing||Date.now()<NS.hold)}
function nsStart(){
  if(!NS.on||!canNs||NS.started)return;
  if(NS.starting)return;NS.starting=true;
  nsSay("Starting...");
  var r=nsAudio().play();
  function ok(){NS.starting=false;NS.started=true;NS.hold=Date.now()+30000;nsHandlers(true);nsSay("On. Look for it in your notifications while a song plays.");nsRefresh()}
  function blocked(){NS.starting=false;nsSay("Waiting for a tap. Tap anywhere on this page once.")}
  if(r&&r.then)r.then(ok).catch(blocked);else ok()}
function nsStop(){
  NS.started=false;NS.starting=false;NS.key="";nsSay("");
  if(NS.aud)NS.aud.pause();
  if(canNs){nsHandlers(false);try{navigator.mediaSession.metadata=null;navigator.mediaSession.playbackState="none"}catch(e){}}}
function nsDiag(){
  var a=NS.aud,ms=navigator.mediaSession;
  return "secure page: "+(window.isSecureContext?"yes":"no")+" | audio: "+(a?(a.paused?"paused":"playing")+" "+a.currentTime.toFixed(0)+"s"+(a.muted?", muted":""):"not started")+" | session: "+(ms?ms.playbackState:"-")+" | title: "+((ms&&ms.metadata&&ms.metadata.title)||"-")}
function nsTest(){
  if(!NS.on){toast("Turn on Notification controls first");return}
  NS.hold=Date.now()+30000;NS.key="";
  nsStart();
  try{navigator.mediaSession.metadata=new MediaMetadata({title:"Test notification",artist:"Apple Music Remote",album:"If you can see this, it works",artwork:[{src:"/icon-512.png",sizes:"512x512",type:"image/png"}]})}catch(e){}
  nsPlaying(true);toast("Pull down your notifications now")}
function paintNs(){
  var a=$("#nssw"),b=$("#nsvsw"),q=$("#nsqsw");
  q.classList.toggle("on",NS.quiet);q.setAttribute("aria-checked",NS.quiet?"true":"false");$("#nsqrow").style.display=NS.on?"":"none";
  a.classList.toggle("on",NS.on);a.setAttribute("aria-checked",NS.on?"true":"false");
  b.classList.toggle("on",NS.vol);b.setAttribute("aria-checked",NS.vol?"true":"false");
  $("#nsvrow").style.display=NS.on?"":"none"}
if(!canNs){$("#nsrow").style.display="none";$("#nsdbg").textContent="";$("#nsqrow").style.display="none";$("#nsvrow").style.display="none"}
else{
  paintNs();
  $("#nssw").addEventListener("click",function(){NS.on=!NS.on;nsSave();paintNs();if(NS.on){toast("Notification controls on");nsStart()}else nsStop()});
  $("#nsqsw").addEventListener("click",function(){NS.quiet=!NS.quiet;nsSave();paintNs();if(NS.aud){var was=!NS.aud.paused;NS.aud.pause();NS.aud.muted=NS.quiet;if(was)nsPlaying(true)}});
  $("#nsvsw").addEventListener("click",function(){NS.vol=!NS.vol;nsSave();paintNs();if(NS.started)nsHandlers(true)});
  $("#nstest").addEventListener("click",nsTest);
  setInterval(function(){var e=$("#nsdbg");if(e)e.textContent=NS.on?nsDiag():""},1000);
  /* Chrome only lets audio start from a real tap (click, touchend, pointerup or a key), not pointerdown */
  ["click","touchend","pointerup","keydown"].forEach(function(n){document.addEventListener(n,nsStart,{passive:true,capture:true})});
  /* poll() sleeps while the page is hidden; keep the notification's song and button right while the phone is locked */
  setInterval(function(){if(NS.on&&NS.started&&document.hidden&&pin)nsRefresh()},3000);
  nsStart()}
function start(){poll();loadHome(false);refreshPlMode();api("/api/library/albums").then(function(j){libList=j.albums||[];libList.forEach(function(a){libAlbums[a.id]=true})}).catch(function(){})}
if(pin){api("/api/ping").then(start).catch(function(){})}else{lock(true,"")}
</script></body></html>
"""


# --------------------------------------------------------------------------- http server
ASSETS_DIR = APP_DIR / "assets"
# What the phone fetches without a PIN to make a home-screen icon (fixed names only, nothing else is ever read from disk)
APP_ASSETS = {"/icon-192.png": "icon-192.png", "/icon-512.png": "icon-512.png", "/apple-touch-icon.png": "apple-touch-icon.png"}
MANIFEST = {
    "name": "Apple Music Remote", "short_name": "Music Remote", "description": "Control Apple Music on your PC",
    "start_url": "/", "scope": "/", "display": "standalone", "orientation": "any",
    "background_color": "#000000", "theme_color": "#000000",
    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"}],
}


class Handler(BaseHTTPRequestHandler):
    server_version = "AppleMusicRemote"
    protocol_version = "HTTP/1.0"
    ctx = None  # set in main(): dict with auth, smtc, cfg

    def log_message(self, fmt, *args):  # keep console quiet
        pass

    # -- helpers
    def _send(self, code, payload, ctype="application/json; charset=utf-8", cache="no-store"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def _fail(self, code, msg):
        self._send(code, {"ok": False, "error": msg})

    def _authed(self):
        status = self.ctx["auth"].check(self.headers.get("X-PIN", ""), phone=self.headers.get("X-From") != "panel")
        if status == 200:
            return True
        self._fail(status, "Wrong PIN" if status == 401 else "Too many wrong PINs, wait a minute")
        return False

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > 4096:
            raise ValueError("bad body size")
        if n == 0:
            return {}
        data = json.loads(self.rfile.read(n).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("body must be an object")
        return data

    # -- browser extension (only from this PC, and only with the secret token)
    def _ext_ok(self):
        host = self.client_address[0] if self.client_address else ""
        token = self.ctx["bridge"].token
        if host not in ("127.0.0.1", "::1", "::ffff:127.0.0.1") or not token or \
                not hmac.compare_digest(self.headers.get("X-Token", ""), token):
            self._fail(403, "Not allowed")
            return False
        return True

    def _ext(self, method, u):
        if not self._ext_ok():
            return
        bridge = self.ctx["bridge"]
        if method == "GET" and u.path == "/api/ext/poll":
            try:
                wait = float((urllib.parse.parse_qs(u.query).get("wait") or ["20"])[0])
            except ValueError:
                wait = 20.0
            return self._send(200, {"ok": True, "cmds": bridge.poll(wait)})
        if method == "POST" and u.path == "/api/ext/state":
            bridge.set_state(self._body())
            return self._send(200, {"ok": True})
        if method == "POST" and u.path == "/api/ext/result":
            body = self._body()
            if body.get("ok") is False:
                log("browser could not do that: %s" % str(body.get("err") or "unknown")[:200])
            bridge.set_result(body.get("n"), {"ok": body.get("ok") is not False, "err": str(body.get("err") or "")[:300]})
            return self._send(200, {"ok": True})
        self._fail(404, "Not found")

    # -- routes
    def do_GET(self):
        try:
            u = urllib.parse.urlparse(self.path)
            if u.path.startswith("/api/ext/"):
                return self._ext("GET", u)
            if u.path == "/":
                return self._send(200, HTML.encode("utf-8"), "text/html; charset=utf-8")
            if u.path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if u.path == "/manifest.webmanifest":
                return self._send(200, json.dumps(MANIFEST).encode("utf-8"), "application/manifest+json; charset=utf-8")
            if u.path in APP_ASSETS:
                try:
                    data = (ASSETS_DIR / APP_ASSETS[u.path]).read_bytes()
                except OSError:
                    return self._fail(404, "Not found")
                return self._send(200, data, "image/png", "public, max-age=86400")
            if u.path == "/api/ping":
                if self._authed():
                    self._send(200, {"ok": True})
                return
            if u.path == "/api/now":
                if not self._authed():
                    return
                return self._send(200, self._now())
            if u.path == "/api/mode":
                if not self._authed():
                    return
                return self._send(200, self._mode())
            if u.path == "/api/queue":
                if not self._authed():
                    return
                player = self.ctx["player"]
                return self._send(200, {"ok": True, "queue": player.queue.snapshot(), "auto": player.auto_active})
            if u.path == "/api/playlists":
                if not self._authed():
                    return
                player = self.ctx["player"]
                return self._send(200, dict(player.playlist_status(), ok=True, playlists=player.playlists.summaries(),
                                            liked=player.playlists.liked_ids()))
            if u.path.startswith("/api/playlists/"):
                if not self._authed():
                    return
                tail = u.path[len("/api/playlists/"):]
                pl = self.ctx["player"].playlists.get(int(tail)) if tail.isdigit() else None
                if pl is None:
                    return self._fail(404, "That playlist no longer exists")
                for sg in pl["songs"]:  # so "Play next" / "Add to queue" on these songs work after a restart
                    remember(sg["id"], dict(sg))
                return self._send(200, {"ok": True, "playlist": pl})
            if u.path == "/api/history":
                if not self._authed():
                    return
                return self._send(200, {"ok": True, "picks": self.ctx["player"].history.recent_picks()})
            if u.path == "/api/genres":
                if not self._authed():
                    return
                return self._send(200, {"ok": True, "genres": genre_list(country_code(self.ctx["cfg"]))})
            if u.path == "/api/genre":
                if not self._authed():
                    return
                gid = (urllib.parse.parse_qs(u.query).get("id") or [""])[0]
                if not gid.isdigit():
                    return self._fail(400, "Bad request")
                try:
                    songs = genre_songs(country_code(self.ctx["cfg"]), int(gid))
                except KeyError as e:
                    return self._fail(404, str(e.args[0]))
                return self._send(200, {"ok": True, "songs": songs})
            if u.path == "/api/genre/albums":  # separate, so the songs never wait for the albums
                if not self._authed():
                    return
                gid = (urllib.parse.parse_qs(u.query).get("id") or [""])[0]
                if not gid.isdigit():
                    return self._fail(400, "Bad request")
                try:
                    albums = genre_albums(country_code(self.ctx["cfg"]), int(gid))
                except KeyError as e:
                    return self._fail(404, str(e.args[0]))
                owned = set(self.ctx["player"].albums.ids())
                for a in albums:
                    a["in_library"] = a["id"] in owned
                return self._send(200, {"ok": True, "albums": albums})
            if u.path in ("/api/album", "/api/artist", "/api/albums/search", "/api/library/albums"):
                if not self._authed():
                    return
                return self._album_get(u)
            if u.path == "/api/home":
                if not self._authed():
                    return
                player = self.ctx["player"]
                force = (urllib.parse.parse_qs(u.query).get("refresh") or [""])[0] == "1"
                out = {"ok": True, "recent": player.history.recent_played(8), "recs": [], "reason": "",
                       "liked": player.playlists.liked_ids()}
                try:
                    liked = player.playlists.get(LIKED_ID)["songs"]
                    out["recs"], out["reason"] = recommendations(country_code(self.ctx["cfg"]), liked,
                                                                 player.history.recent_played(HISTORY_PLAYED), force)
                except RuntimeError as e:
                    out["error"] = str(e)
                country = country_code(self.ctx["cfg"])
                owned = set(player.albums.ids())
                out["albums"], out["albums_reason"], out["top_albums"] = [], "", []
                try:
                    out["albums"], out["albums_reason"] = album_recommendations(
                        country, player.playlists.get(LIKED_ID)["songs"], player.history.recent_played(HISTORY_PLAYED),
                        owned, force)
                except RuntimeError:
                    pass
                try:
                    out["top_albums"] = [a for a in album_charts(country, 20) if a["id"] not in owned][:12]
                except RuntimeError:
                    pass
                out["library_albums"] = player.albums.summaries()[:12]
                return self._send(200, out)
            if u.path == "/api/search":
                if not self._authed():
                    return
                q = (urllib.parse.parse_qs(u.query).get("q") or [""])[0].strip()
                if not q or len(q) > 100:
                    return self._fail(400, "Type something to search for")
                results = itunes_search(q, self.ctx["cfg"]["country"])
                return self._send(200, {"ok": True, "results": results})
            self._fail(404, "Not found")
        except RuntimeError as e:
            self._fail(502, str(e))
        except KeyError as e:
            self._fail(404, str(e.args[0]) if e.args else "Not found")
        except ValueError as e:
            self._fail(400, str(e))
        except Exception as e:  # never kill the server
            log("GET error: %r" % e)
            self._fail(500, "Server error")

    def do_POST(self):
        try:
            u = urllib.parse.urlparse(self.path)
            if not u.path.startswith("/api/"):
                return self._fail(404, "Not found")
            if u.path.startswith("/api/ext/"):
                return self._ext("POST", u)
            if not self._authed():
                return
            action = u.path[len("/api/"):]
            try:
                body = self._body()
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
                return self._fail(400, "Bad request")
            smtc = self.ctx["smtc"]
            player = self.ctx["player"]
            if action == "open":
                res = player.open_player()
                log("open -> %s" % res)
                return self._send(200, dict(res, ok=True))
            if action == "close":
                res = player.close_player()
                log("close -> %s" % res)
                return self._send(200, dict(res, ok=True))
            if action == "mode":
                want = body.get("mode")
                if want == "lossless":  # older name for the PC app
                    want = "pc"
                if want not in ("pc", "browser"):
                    return self._fail(400, "mode must be pc or browser")
                self.ctx["player"].set_browser_mode(want == "browser")
                log("mode -> %s" % ("browser (256 kbps)" if want == "browser" else "PC app (lossless)"))
                return self._send(200, self._mode())
            if action == "next":
                res = player.play_next_from_queue()  # a queued song beats a plain skip
                if res:
                    song, via = res
                    log("next -> queued %s (%s)" % (song["title"], via))
                    return self._send(200, {"ok": True, "via": "queue", "title": song["title"],
                                            "remaining": len(player.queue)})
                res = player.playlist_step(1)
                if res:
                    log("next -> playlist %s: %s (%s)" % (res[2], res[0]["title"], res[1]))
                    return self._send(200, {"ok": True, "via": "playlist", "title": res[0]["title"], "playlist": res[2]})
                return self._send(200, {"ok": True, "via": transport(smtc, "next", player.active_bridge())})
            if action == "prev" and player.can_step_back():
                res = player.playlist_step(-1)
                if res:
                    return self._send(200, {"ok": True, "via": "playlist", "title": res[0]["title"], "playlist": res[2]})
            if action in ("prev", "playpause"):
                via = transport(smtc, action, player.active_bridge())
                return self._send(200, {"ok": True, "via": via})
            if action.startswith("queue/"):
                return self._queue_action(action[len("queue/"):], body, player)
            if action == "like":
                song = recall(body.get("id")) if body.get("id") is not None else player.current
                if not song:
                    raise KeyError("Play a song first, then you can like it")
                liked = player.playlists.toggle_like(song)
                return self._send(200, {"ok": True, "liked": liked, "id": str(song["id"]), "title": song.get("title", "")})
            if action == "history/pick":  # a song chosen from search results
                song = recall(body.get("id")) if body.get("id") is not None else None
                if song is None:
                    raise KeyError("Song expired, search again")
                player.history.add_pick(song)
                return self._send(200, {"ok": True})
            if action == "history/remove":
                player.history.remove_pick(body.get("id") if body.get("id") is not None else "")
                return self._send(200, {"ok": True, "picks": player.history.recent_picks()})
            if action == "history/clear":
                player.history.clear_picks()
                return self._send(200, {"ok": True, "picks": []})
            if action.startswith("playlists/"):
                return self._playlist_action(action[len("playlists/"):], body, player)
            if action.startswith("albums/") or action.startswith("library/albums/"):
                return self._album_action(action, body, player)
            if action in ("volup", "voldown"):
                press_key(action, 2)  # each key press = 2% volume
                log("%s (the window in front is \"%s\")" % (action, foreground_title()))
                return self._send(200, {"ok": True})
            if action == "mute":
                press_key("mute")
                log("mute (the window in front is \"%s\")" % foreground_title())
                return self._send(200, {"ok": True})
            if action == "play":
                url = None
                title = None
                song_id = None
                if body.get("id") is not None:
                    song = recall(body["id"])
                    if song is None:
                        return self._fail(404, "Song expired, search again")
                    url = song["url"]
                    title = song.get("title")
                    song_id = song.get("id")
                elif body.get("link"):
                    url = str(body["link"]).strip()
                if not url or not valid_apple_url(url):
                    return self._fail(400, "That is not an Apple Music link")
                via = player.open(url, title, song_id)
                player.end_session()  # choosing a song yourself leaves the playlist
                log("play -> %s (%s)" % (url, via))
                return self._send(200, {"ok": True, "via": via})
            self._fail(404, "Unknown action")
        except UserError as e:
            log("could not do that: %s" % e)
            self._fail(502, str(e))
        except KeyError as e:
            self._fail(404, str(e.args[0]) if e.args else "Not found")
        except ValueError as e:
            self._fail(400, str(e))
        except Exception as e:
            log("POST error: %r" % e)
            self._fail(500, "Server error")

    def _album_get(self, u):
        player, q = self.ctx["player"], urllib.parse.parse_qs(u.query)
        country = country_code(self.ctx["cfg"])

        def arg(name):
            return (q.get(name) or [""])[0].strip()

        if u.path == "/api/albums/search":
            term = arg("q")
            if not term or len(term) > 100:
                return self._fail(400, "Type something to search for")
            owned = set(player.albums.ids())
            albums = search_albums(term, country)
            for a in albums:
                a["in_library"] = a["id"] in owned
            return self._send(200, {"ok": True, "albums": albums})
        if u.path == "/api/library/albums":
            return self._send(200, {"ok": True, "albums": player.albums.summaries()})
        if u.path == "/api/album":
            aid = arg("id")
            if not aid.isdigit():
                return self._fail(400, "Bad request")
            album, songs = player.get_album(aid, country)
            album = dict(album, in_library=aid in player.albums.ids())
            return self._send(200, {"ok": True, "album": album, "songs": songs})
        aid = arg("id")  # /api/artist
        if not aid.isdigit():
            return self._fail(400, "Bad request")
        artist, albums, songs = lookup_artist(aid, country)
        owned = set(player.albums.ids())
        for a in albums:
            a["in_library"] = a["id"] in owned
        return self._send(200, {"ok": True, "artist": artist, "albums": albums, "songs": songs})

    def _album_action(self, name, body, player):
        country = country_code(self.ctx["cfg"])
        aid = str(body.get("id") if body.get("id") is not None else "")
        if name == "library/albums/add":
            album, songs = player.get_album(aid, country)
            if not songs:
                raise ValueError("That album has no songs to add")
            added = player.albums.add(album, songs)
            return self._send(200, {"ok": True, "added": added, "count": len(player.albums.ids())})
        if name == "library/albums/remove":
            if player.session and player.session["pid"] == "album:" + aid:
                pass  # it keeps playing from the copy kept in memory
            return self._send(200, {"ok": True, "removed": player.albums.remove(aid)})
        album, songs = player.get_album(aid, country)
        if not songs:
            raise ValueError("That album has no songs")
        if name == "albums/play":
            if isinstance(body.get("shuffle"), bool) or body.get("repeat") is not None:
                player.set_playlist_mode(body.get("shuffle") if isinstance(body.get("shuffle"), bool) else None,
                                         body.get("repeat"))
            song, via, pname = player.start_playlist("album:" + aid, body.get("song_id"))
            log("album %s -> %s (%s, shuffle %s, repeat %s)" % (pname, song["title"], via, player.shuffle, player.repeat))
            return self._send(200, dict(player.playlist_status(), ok=True, via=via, title=song["title"]))
        if name == "albums/queue":
            front = body.get("front") is True
            added = 0
            try:
                for sg in (reversed(songs) if front else songs):
                    player.queue.add(sg, front=front)
                    added += 1
            except ValueError as e:
                if not added:
                    raise
                log("album queue stopped early: %s" % e)
            return self._send(200, {"ok": True, "added": added, "count": len(player.queue), "title": album["title"]})
        raise KeyError("Unknown action")

    def _queue_action(self, name, body, player):
        q = player.queue
        if name == "add":
            song = recall(body.get("id")) if body.get("id") is not None else None
            if song is None:
                return self._fail(404, "Song expired, search again")
            try:
                position, count = q.add(song, front=body.get("front") is True)
            except ValueError as e:
                return self._fail(400, str(e))
            return self._send(200, {"ok": True, "position": position, "count": count})
        if name == "clear":
            return self._send(200, {"ok": True, "removed": q.clear()})
        qid = body.get("qid")
        if not isinstance(qid, int) or isinstance(qid, bool):
            return self._fail(400, "Bad request")
        if name == "remove":
            if not q.remove(qid):
                return self._fail(404, "Already gone")
            return self._send(200, {"ok": True, "count": len(q)})
        if name == "play":
            res = player.play_queue_item(qid)
            if res is None:
                return self._fail(404, "Already gone")
            song, via = res
            log("queue play -> %s (%s)" % (song["title"], via))
            return self._send(200, {"ok": True, "via": via, "title": song["title"], "count": len(q)})
        return self._fail(404, "Unknown action")

    def _playlist_action(self, name, body, player):
        pls = player.playlists

        def num(key):
            v = body.get(key)
            if not isinstance(v, int) or isinstance(v, bool):
                raise ValueError("Bad request")
            return v

        if name == "create":
            pl = pls.create(body.get("name"))
            if body.get("id") is not None:  # create and add the song in one go
                song = recall(body["id"])
                if song is None:
                    raise KeyError("Song expired, search again")
                pls.add(pl["id"], song)
                pl["count"] = 1
            return self._send(200, {"ok": True, "playlist": pl})
        if name == "mode":
            player.set_playlist_mode(body.get("shuffle"), body.get("repeat"))
            return self._send(200, dict(player.playlist_status(), ok=True))
        if name == "stop":
            player.end_session()
            return self._send(200, dict(player.playlist_status(), ok=True))
        pid = num("pid")
        if name == "rename":
            pls.rename(pid, body.get("name"))
            return self._send(200, {"ok": True})
        if name == "delete":
            if player.session and player.session["pid"] == pid:
                player.end_session()
            pls.delete(pid)
            return self._send(200, {"ok": True})
        if name == "add":
            song = recall(body.get("id")) if body.get("id") is not None else None
            if song is None:
                raise KeyError("Song expired, search again")
            added = pls.add(pid, song)
            return self._send(200, {"ok": True, "added": added})
        if name == "remove":
            pls.remove(pid, body.get("id"))
            return self._send(200, {"ok": True})
        if name == "move":
            idx = pls.move(pid, body.get("id"), num("delta"))
            return self._send(200, {"ok": True, "index": idx})
        if name == "play":
            if isinstance(body.get("shuffle"), bool) or body.get("repeat") is not None:
                player.set_playlist_mode(body.get("shuffle") if isinstance(body.get("shuffle"), bool) else None,
                                         body.get("repeat"))
            song, via, pname = player.start_playlist(pid, body.get("id"))
            log("playlist %s -> %s (%s, shuffle %s, repeat %s)" % (pname, song["title"], via, player.shuffle, player.repeat))
            return self._send(200, dict(player.playlist_status(), ok=True, via=via, title=song["title"]))
        raise KeyError("Unknown action")

    def _mode(self):
        player = self.ctx["player"]
        browser = bool(self.ctx["cfg"].get("browser_mode", True))
        ready = bool(player.bridge is not None and player.bridge.connected)
        seen = self.ctx["auth"].last_phone
        return {"ok": True, "mode": "browser" if browser else "pc", "lossless": not browser, "browser_ready": ready,
                "browser_open": ready or bool(music_web_windows()),
                "pc_open": bool(find_app_windows()),
                "phone_seen_s": int(time.time() - seen) if seen else None}

    def _now(self):
        info = dict(self._now_info())  # a copy: the volume must not stick to a dict the player keeps
        info.pop("volume", None); info.pop("muted", None)
        vol = read_volume()
        if vol is not None:
            info["volume"], info["muted"] = vol
        if info.get("title"):
            player = self.ctx["player"]
            cur = player.current_for(info["title"])
            if not cur:  # started by Apple Music itself (next song of an album): find it so it gets artwork and a like button
                cur = find_song_for(info["title"], info.get("artist", ""), self.ctx["cfg"].get("country", "us"))
            if cur:
                info["id"] = str(cur["id"])
                info["liked"] = str(cur["id"]) in player.playlists.liked_ids()
                if cur.get("art"):
                    info["art"] = cur["art"]
                if cur.get("album") and not info.get("album"):  # the browser bridge does not report the album; the notification shows it
                    info["album"] = cur["album"]
                for k in ("album_id", "artist_id"):
                    if cur.get(k):
                        info[k] = str(cur[k])
        return info

    def _now_info(self):
        bridge = self.ctx["player"].active_bridge()
        if bridge is not None:
            info = bridge.now()
            if info is None:
                return {"ok": True, "available": True, "active": False}
            info.update({"ok": True, "available": True, "active": True})
            return info
        smtc = self.ctx["smtc"]
        if smtc is None or not smtc.ok:
            return {"ok": True, "available": False}
        try:
            info = smtc.now()
        except Exception as e:
            log("now-playing failed: %r" % e)
            return {"ok": True, "available": False}
        if info is None:
            return {"ok": True, "available": True, "active": False}
        info.update({"ok": True, "available": True, "active": True})
        return info


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # default is 5, which drops connections under bursts
    # On Windows this flag lets a SECOND copy bind the same port, and then an old copy keeps answering your phone.
    # Off there, a second copy refuses to start ("already running"). Elsewhere it only avoids "address in use".
    allow_reuse_address = os.name != "nt"


# --------------------------------------------------------------------------- startup helpers
def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packets are sent
        return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        s.close()


def load_config(args):
    migrate_data()
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            cfg.update({k: v for k, v in saved.items() if k in DEFAULTS})
        except (OSError, ValueError):
            log("config.json is unreadable, using defaults")
    if args.port:
        cfg["port"] = args.port
    if args.pin:
        cfg["pin"] = args.pin
    if args.country:
        cfg["country"] = args.country.lower()
    if args.open:
        cfg["open"] = args.open
    if args.match:
        cfg["match"] = args.match
    if not str(cfg["pin"]).strip():
        cfg["pin"] = "".join(secrets.choice("0123456789") for _ in range(6))
        try:
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        except OSError as e:
            log("could not save config.json: %s" % e)
    cfg["pin"] = str(cfg["pin"])
    cfg["port"] = int(cfg["port"])
    if not str(cfg.get("ext_token") or "").strip():
        cfg["ext_token"] = secrets.token_urlsafe(24)
        try:
            save_config_values({"ext_token": cfg["ext_token"]})
        except OSError as e:
            log("could not save config.json: %s" % e)
    cfg["ext_token"] = str(cfg["ext_token"])
    cfg["auto_advance"] = bool(cfg.get("auto_advance", True))
    keys = cfg.get("after_open")
    cfg["after_open"] = [k for k in keys if isinstance(k, str) and k in AFTER_OPEN_KEYS] if isinstance(keys, list) else []
    try:
        cfg["after_open_delay"] = min(15.0, max(0.5, float(cfg.get("after_open_delay", 2.5))))
    except (TypeError, ValueError):
        cfg["after_open_delay"] = 2.5
    cfg["restore_focus"] = bool(cfg.get("restore_focus", True))
    cfg["open_on_start"] = bool(cfg.get("open_on_start", False))
    cfg["start_remote_with_panel"] = bool(cfg.get("start_remote_with_panel", True))
    cfg["browser_mode"] = bool(cfg.get("browser_mode", True)) and not getattr(args, "lossless", False)
    cfg["uia_method"] = cfg.get("uia_method") if cfg.get("uia_method") in UIA_METHODS else ""
    cfg["window_title"] = str(cfg.get("window_title") or "apple music")
    cfg["country"] = str(cfg["country"]).lower()[:2] or "us"
    if cfg["open"] not in ("music", "https"):
        cfg["open"] = "music"
    return cfg


EXT_DIR = ROOT_DIR / "extension"


def write_extension_config(cfg):
    """Tell the browser extension which port and secret to use. Returns True when the extension folder exists."""
    if not EXT_DIR.is_dir():
        return False
    data = {"port": cfg["port"], "token": cfg["ext_token"]}
    path = EXT_DIR / "config.json"
    try:
        if path.exists() and json.loads(path.read_text(encoding="utf-8")) == data:
            return True
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except (OSError, ValueError) as e:
        log("could not write extension/config.json: %s" % e)
        return False
    return True


def cmd_list_sessions(cfg):
    smtc = Smtc(cfg["match"])
    if not smtc.ok:
        print("Song info / app targeting is not available: %s" % smtc.err)
        print("Install the optional packages (see README), then run this again.")
        return
    items = smtc.list_sessions()
    if not items:
        print("Windows reports no media sessions right now. Start playing a song in Apple Music and retry.")
    for aumid, title in items:
        mark = "  <-- matches Apple Music" if any(m in aumid.lower() for m in smtc.match) else ""
        print("%s   %s%s" % (aumid, title, mark))


def save_config_values(updates):
    data = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    data.update(updates)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def ask(question):
    try:
        return input(question).strip().lower()
    except EOFError:
        return "n"


TRIALS = [
    ("let the app start it by itself", []),
    ("press the song inside Apple Music (needs the helper)", ["uia"]),
    ("send a Play command", ["play"]),
    ("press Enter in the app", ["enter"]),
    ("press Space in the app", ["space"]),
    ("press Down, then Enter", ["down", "enter"]),
    ("press Tab, then Enter", ["tab", "enter"]),
    ("press Tab twice, then Enter", ["tab", "tab", "enter"]),
]


def cmd_test_open(cfg):
    """Find out what makes a song actually start playing in the Apple Music app on THIS PC."""
    smtc = Smtc(cfg["match"])
    player = Player(dict(cfg, after_open=[]), smtc)
    print("SETUP TEST: finding out how to make songs start playing in Apple Music on this PC.")
    print("It tries a few ways, one at a time, and asks you if the song started.")
    print("Keep Apple Music open and signed in. While it runs, don't touch the mouse or keyboard.")
    print("The test song is 'Killer Queen' by Queen.\n")
    ask("Press Enter here to start (nothing is playing yet is best) ")
    for i, (label, keys) in enumerate(TRIALS, 1):
        print("\nTrial %d of %d: %s" % (i, len(TRIALS), label))
        prev = get_foreground()
        via = player.open(TEST_SONG_URL, TEST_SONG_TITLE)
        if i == 1:
            time.sleep(cfg["after_open_delay"])
            title = foreground_title()
            if title:
                print('Window in front now: "%s"' % title)
            if via != "music" or ask("Did the Apple Music app come to the front (y/n)? ").startswith("n"):
                print("\nThe song link did not open in the Apple Music app.")
                print('Edit config.json: set "open" to "https" and tell Claude what you saw.')
                return
        else:
            if keys == ["uia"] and uia_module() is None:
                print("Skipped: this way needs  pip install uiautomation  (open the control panel: Tools, Fix autoplay).")
                continue
            send_after_open(cfg, smtc, keys, prev, title=TEST_SONG_TITLE)
        if ask("Is 'Killer Queen' by Queen playing now (y/n)? ").startswith("y"):
            save_config_values({"after_open": keys})
            print("\nDONE. Saved to config.json: after_open = %s" % (keys or "nothing needed"))
            print("Restart the remote and songs you tap on the phone will play.")
            return
        ask("Pause whatever is playing in Apple Music, then press Enter here to try the next way ")
    print("\nNone of the ways worked. Please tell Claude:")
    print("  - what the Apple Music window shows after a song link opens (a screenshot helps)")
    print('  - the window title shown above: "%s"' % foreground_title())


def _dump_tree(auto, root, path, header=""):
    lines = [header] if header else []
    for ctrl, depth in uia_walk(auto, root):
        try:
            lines.append("%s%s | name=%r | id=%r | class=%r" % (
                "  " * min(depth, 20), ctrl.ControlTypeName, ctrl.Name, ctrl.AutomationId, ctrl.ClassName))
        except Exception:
            continue
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    return len(lines)


def _dump_popups(auto, path):
    """Menus and flyouts are separate top-level windows: list every top-level window and dump the popup-like ones."""
    lines = []
    try:
        tops = auto.GetRootControl().GetChildren()
    except Exception:
        tops = []
    for w in tops:
        try:
            lines.append("TOP | name=%r | class=%r" % (w.Name, w.ClassName))
        except Exception:
            continue
    for w in tops:
        try:
            cls = (w.ClassName or "")
            if any(k in cls for k in ("Popup", "Flyout", "Menu")):
                lines.append("---- popup window class=%r name=%r" % (cls, w.Name))
                for ctrl, depth in uia_walk(auto, w, max_depth=12, limit=300):
                    lines.append("%s%s | name=%r | id=%r" % ("  " * min(depth, 12), ctrl.ControlTypeName, ctrl.Name, ctrl.AutomationId))
        except Exception:
            continue
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    return len(lines)


def cmd_probe(cfg):
    """Find out whether a song can be started WITHOUT Apple Music coming to the front: types a search into the
    app's own search box, opens a song's "More" menu, and saves what it sees to probe_*.txt. Touches no mouse/keys."""
    auto = uia_module()
    if auto is None:
        print("Needs:  pip install uiautomation   (open the control panel: Tools, Fix autoplay)")
        return 1
    here = Path(__file__).resolve().parent
    print("PROBE: reading the Apple Music window quietly. Apple Music must be open (it can stay behind your other windows).")
    with auto.UIAutomationInitializerInThread():
        win = uia_find_window(auto, cfg.get("window_title", "apple music"))
        if win is None:
            print("Could not find the Apple Music window. Open Apple Music (not minimised) and try again.")
            return 1
        edit = None
        for ctrl, _d in uia_walk(auto, win):
            if ctrl.AutomationId == "TextBox" and "edit" in ctrl.ControlTypeName.lower():
                edit = ctrl
                break
        if edit is None:
            print("Could not find the search box.")
            _dump_tree(auto, win, here / "probe_0_window.txt")
            return 1
        try:
            edit.GetValuePattern().SetValue(TEST_SEARCH)
            print("1. typed the search into the app's search box: ok")
        except Exception as e:
            print("1. typing into the search box FAILED: %s" % e)
        time.sleep(1.5)
        _dump_tree(auto, win, here / "probe_1_typed.txt", "after typing the search")
        for ctrl, _d in uia_walk(auto, win):
            if ctrl.AutomationId == "QueryButton":
                try:
                    ctrl.GetInvokePattern().Invoke()
                    print("2. pressed the search button: ok")
                except Exception as e:
                    print("2. pressing the search button FAILED: %s" % e)
                break
        time.sleep(4)
        n = _dump_tree(auto, win, here / "probe_2_results.txt", "after searching")
        print("   saved probe_2_results.txt (%d lines)" % n)
        row = None
        for ctrl, _d in uia_walk(auto, win):  # the "Songs" list: each row is a TrackLockupShelfTracklistContent
            if ctrl.AutomationId == "TrackLockupShelfTracklistContent" and _norm(ctrl.Name).startswith(TEST_SONG_TITLE.lower()):
                row = ctrl
                break
        if row is None:
            for ctrl, _d in uia_walk(auto, win):
                if "listitem" in ctrl.ControlTypeName.lower() and TEST_SONG_TITLE.lower() in (ctrl.Name or "").lower():
                    if any((c.Name or "").lower() == "more" for c, _x in uia_walk(auto, ctrl)):
                        row = ctrl
                        break
        if row is None:
            print("3. did not find the song's row in the search results (the dumps will show why)")
        else:
            more = None
            for c, _d in uia_walk(auto, row):
                if (c.Name or "").lower() == "more" and "button" in c.ControlTypeName.lower():
                    more = c
                    break
            if more is None:
                print("3. found the song's row but no More button (the dumps will show why)")
            else:
                try:
                    more.GetInvokePattern().Invoke()
                    print("3. opened the song's More menu: ok")
                except Exception as e:
                    print("3. opening the More menu FAILED: %s" % e)
                time.sleep(1.5)
                _dump_tree(auto, win, here / "probe_3_menu_in_window.txt", "after opening More")
                n = _dump_popups(auto, here / "probe_3_menu_popups.txt")
                print("   saved probe_3_menu_popups.txt (%d lines)" % n)
    print("Done. Tell Claude 'probe done'. (Press Escape in Apple Music to close the menu.)")
    return 0


WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x0200, 0x0201, 0x0202, 0x0203
MK_LBUTTON = 0x0001


class _Pt(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _user32_private():
    u = ctypes.WinDLL("user32")
    u.EnumChildWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    u.ScreenToClient.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Pt)]
    u.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    return u


def child_windows(u, hwnd):
    """[(hwnd, class name)] of a window and all windows inside it."""
    found = [(hwnd, "(top-level)")]
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(h, _l):
        buf = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(h, buf, 256)
        found.append((h, buf.value))
        return True
    u.EnumChildWindows(hwnd, proto(cb), 0)
    return found


def post_double_click(u, hwnd, sx, sy):
    """Post a left double-click at SCREEN position (sx, sy) straight to one window. The mouse does not move and the
    window does not need to be in front."""
    pt = _Pt(int(sx), int(sy))
    u.ScreenToClient(hwnd, ctypes.byref(pt))
    lp = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
    for msg, wp in ((WM_MOUSEMOVE, 0), (WM_LBUTTONDOWN, MK_LBUTTON), (WM_LBUTTONUP, 0),
                    (WM_LBUTTONDBLCLK, MK_LBUTTON), (WM_LBUTTONUP, 0)):
        u.PostMessageW(hwnd, msg, wp, lp)
        time.sleep(0.03)


def _find_songs_row(auto, win, title):
    for ctrl, _d in uia_walk(auto, win):
        if ctrl.AutomationId == "TrackLockupShelfTracklistContent" and _norm(ctrl.Name).startswith(_norm(title)):
            return ctrl
    return None


def cmd_probe_click(cfg):
    """Experiment: can a song be started by posting a click to Apple Music's window while it is NOT in front?"""
    auto = uia_module()
    if auto is None or not IS_WINDOWS:
        print("Needs Windows and:  pip install uiautomation   (open the control panel: Tools, Fix autoplay)")
        return 1
    print("CLICK PROBE: Apple Music must be open. Leave this black window IN FRONT of it (Apple Music behind), then press Enter.")
    print("(Don't touch the mouse or keyboard after that. It posts clicks to Apple Music without moving your mouse.)")
    ask("Press Enter here when Apple Music is behind this window ")
    try:
        u = _user32_private()
    except Exception as e:
        print("Could not use the Windows window functions: %s" % e)
        return 1
    with auto.UIAutomationInitializerInThread():
        win = uia_find_window(auto, cfg.get("window_title", "apple music"))
        if win is None:
            print("Could not find the Apple Music window.")
            return 1
        edit = next((c for c, _d in uia_walk(auto, win) if c.AutomationId == "TextBox" and "edit" in c.ControlTypeName.lower()), None)
        if edit is None:
            print("Could not find the search box.")
            return 1
        edit.GetValuePattern().SetValue(TEST_SEARCH)
        time.sleep(1.5)
        qb = next((c for c, _d in uia_walk(auto, win) if c.AutomationId == "QueryButton"), None)
        if qb is not None:
            qb.GetInvokePattern().Invoke()
        time.sleep(4)
        # aim at the "Top Results" tile for the song: it is on screen right after a search (the "Songs" list is further down)
        row = None
        for ctrl, _d in uia_walk(auto, win):
            if "listitem" in ctrl.ControlTypeName.lower() and _norm(ctrl.Name).startswith(_norm(TEST_SONG_TITLE) + " song"):
                row = ctrl
                break
        if row is None:
            row = _find_songs_row(auto, win, TEST_SONG_TITLE)
        if row is None:
            print("Could not find the 'Killer Queen' result in the search results.")
            return 1
        try:
            row.GetScrollItemPattern().ScrollIntoView()
            time.sleep(0.5)
        except Exception:
            pass
        r = row.BoundingRectangle
        cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        if r.right - r.left <= 0 or r.bottom - r.top <= 0:
            print("The result is not on screen (its position is empty), so the test can't aim. Make the Apple Music window larger/visible and try again.")
            return 1
        print("Result found at screen position (%d, %d)." % (cx, cy))
        if TEST_SONG_TITLE.lower() in _uia_now_playing(auto, win):
            print("Killer Queen is already playing. Pause it (and play something else), then run this again.")
            return 1
        hwnd = win.NativeWindowHandle
        kids = child_windows(u, hwnd)
        print("Apple Music has %d window parts: %s" % (len(kids), ", ".join(sorted({k[1] for k in kids}))))
        order = [k for k in kids if "InputSite" in k[1]] + [k for k in kids if "ChildSite" in k[1]] + [kids[0]]
        for h, cls in order:
            post_double_click(u, h, cx, cy)
            if _uia_confirm(auto, win, TEST_SONG_TITLE, wait=2.0):
                print("SUCCESS: a posted click on the '%s' part started the song. Apple Music stayed where it was." % cls)
                return 0
            still_search = any(c.AutomationId == "SearchPageStatus" for c, _x in uia_walk(auto, win))
            if not still_search:
                print("PARTLY: a posted click on the '%s' part was received (the page changed) but did not start the song." % cls)
                return 0
            print("   no effect from the '%s' part" % cls)
    print("RESULT: posted clicks do not start songs on this PC. (Tell Claude 'click probe done'.)")
    return 0


def cmd_ui_dump(cfg):
    """Open the test song, then save what the Apple Music window contains to ui_dump.txt."""
    player = Player(dict(cfg, after_open=[]), Smtc(cfg["match"]))
    print("Opening the test song in Apple Music and reading its window. Don't touch anything for ~10 seconds.")
    player.open(TEST_SONG_URL)
    time.sleep(7)
    out = DATA_DIR / "ui_dump.txt"
    n = uia_dump(out, cfg)
    if n is None:
        print("Needs:  pip install uiautomation   (open the control panel: Tools, Fix autoplay)")
    elif n is False:
        print("Could not find the Apple Music window. Make sure Apple Music is open (not minimised).")
    else:
        print("Saved %d lines to %s" % (n, out))
        print("Tell Claude it is done. Claude can read this file from the folder.")


def main():
    ap = argparse.ArgumentParser(description="Control Apple Music on this PC from your phone.")
    ap.add_argument("--port", type=int)
    ap.add_argument("--pin", help="set a PIN (otherwise a random one is created and saved)")
    ap.add_argument("--country", help="2-letter Apple Music store country, e.g. in, us, gb")
    ap.add_argument("--open", choices=["music", "https"], help="open songs in the app (music) or browser (https)")
    ap.add_argument("--match", help="text that identifies Apple Music in Windows' media list")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--lossless", action="store_true", help="this run only: always play in the Apple Music app (lossless), never the browser")
    ap.add_argument("--list-sessions", action="store_true", help="show what Windows sees as media players")
    ap.add_argument("--probe-click", action="store_true", help="experiment: start a song by posting a click while Apple Music is behind")
    ap.add_argument("--probe", action="store_true", help="check whether songs can be started without Apple Music coming to the front")
    ap.add_argument("--ui-dump", action="store_true", help="save the Apple Music window's buttons to ui_dump.txt")
    ap.add_argument("--test-open", action="store_true", help="test opening a song in the Apple Music app")
    args = ap.parse_args()
    cfg = load_config(args)

    if args.list_sessions:
        return cmd_list_sessions(cfg)
    if args.test_open:
        return cmd_test_open(cfg)
    if args.ui_dump:
        return cmd_ui_dump(cfg)
    if args.probe:
        return cmd_probe(cfg)
    if args.probe_click:
        return cmd_probe_click(cfg)

    smtc = Smtc(cfg["match"])
    Handler.ctx = make_ctx(cfg, smtc)
    has_ext = write_extension_config(cfg)
    try:
        server = Server((args.host, cfg["port"]), Handler)
    except OSError as e:
        log("Cannot start on port %d: %s" % (cfg["port"], e))
        log("Another copy of Apple Music Remote is probably still running (maybe hidden). Close it, or restart the PC, then start again.")
        return 1

    ip = lan_ip()
    log("Apple Music Remote is running.")
    log("On your phone (same Wi-Fi) open:  http://%s:%d" % (ip, cfg["port"]))
    log("PIN: %s" % cfg["pin"])
    if smtc.ok:
        log("Song info + Apple Music targeting: ON")
    else:
        log("Song info + Apple Music targeting: off (%s). Buttons and search still work." % smtc.err)
    if not cfg["browser_mode"]:
        log("Browser mode is OFF: songs play in the Apple Music app (lossless quality, the window shows for about 2 seconds).")
    elif has_ext:
        log("Browser mode: load the 'extension' folder in Brave once (see README), keep music.apple.com open, and songs play there without any window coming forward.")
    if Handler.ctx["player"].start():
        log("Queue: songs start automatically when the current song changes, or when you press next.")
    else:
        log("Queue: songs start when you press next on the phone (automatic start needs the song info package).")
    if not IS_WINDOWS:
        log("NOT running on Windows: key presses and song opening are only logged (dry-run).")
    if cfg["open_on_start"]:
        def first_open():
            time.sleep(3.0)  # lets the control panel's own window settle first
            try:
                Handler.ctx["player"].open_player()
            except Exception as e:  # noqa: BLE001 - never let this stop the remote
                log("could not open the player at start: %s" % e)
        threading.Thread(target=first_open, daemon=True).start()
    log("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("Stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
