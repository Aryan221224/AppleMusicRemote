#!/usr/bin/env python3
"""Apple Music Remote - control panel.

A small settings window for the PC side: start / stop the remote, open at Windows startup, open or close Apple Music,
change the PIN / port / country, install the optional helpers, and close every related process.

It runs quietly in the background (no console window) and shows its window in an app-style browser window
(Edge, Chrome or Brave). It only listens on this PC (127.0.0.1) and every action needs a random token that is
written to data/panel.token, so web pages you visit cannot control it.

Start it with "Apple Music Remote.exe" (or:  pythonw app/panel.py).  --background = no window (used at Windows startup).
"""
import argparse
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import apple_music_remote as amr  # noqa: E402
import setup_check as sc  # noqa: E402
import updater  # noqa: E402
import version as ver  # noqa: E402

PANEL_PORT = 8766
# The window title must NOT start with "Apple Music": the remote closes/hides windows with that title.
PANEL_TITLE = "Music Remote Control Panel"
TOKEN_PATH = amr.DATA_DIR / "panel.token"
REMOTE_PY = amr.APP_DIR / "apple_music_remote.py"
IS_WINDOWS = amr.IS_WINDOWS
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010
STARTUP_NAME = "Apple Music Remote.lnk"
PIP_SONGINFO = ["winrt-Windows.Media.Control"]
PIP_AUTOPLAY = ["uiautomation"]
# settings that only take effect when the remote (re)starts
RESTART_KEYS = ("pin", "port", "country", "open", "browser_mode", "restore_focus", "auto_advance", "open_on_start",
                "dedicated_profile")
EDITABLE = ("pin", "port", "country", "open", "browser_mode", "restore_focus", "auto_advance", "open_on_start",
            "start_remote_with_panel", "dedicated_profile", "setup_done", "check_updates", "auto_update")
COUNTRIES = [("in", "India"), ("us", "United States"), ("gb", "United Kingdom"), ("ca", "Canada"), ("au", "Australia"),
             ("nz", "New Zealand"), ("ie", "Ireland"), ("de", "Germany"), ("fr", "France"), ("es", "Spain"),
             ("it", "Italy"), ("nl", "Netherlands"), ("se", "Sweden"), ("no", "Norway"), ("dk", "Denmark"),
             ("fi", "Finland"), ("pt", "Portugal"), ("br", "Brazil"), ("mx", "Mexico"), ("ar", "Argentina"),
             ("co", "Colombia"), ("jp", "Japan"), ("kr", "South Korea"), ("sg", "Singapore"), ("ae", "UAE"),
             ("sa", "Saudi Arabia"), ("za", "South Africa"), ("ng", "Nigeria"), ("pk", "Pakistan"),
             ("bd", "Bangladesh"), ("lk", "Sri Lanka"), ("np", "Nepal"), ("id", "Indonesia"), ("ph", "Philippines"),
             ("th", "Thailand"), ("my", "Malaysia"), ("tr", "Turkey"), ("pl", "Poland"), ("ru", "Russia")]


def log(msg):
    amr.log("[panel] " + str(msg))


class PanelError(Exception):
    """A problem to show the user (HTTP 400)."""


def port_open(port, host="127.0.0.1", timeout=0.4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def python_for(console):
    """pythonw.exe (no window) or python.exe (with console) next to the running interpreter."""
    exe = Path(sys.executable)
    if IS_WINDOWS:
        want = "python.exe" if console else "pythonw.exe"
        alt = exe.with_name(want)
        if alt.exists():
            return str(alt)
    return str(exe)


def hidden_flags():
    return CREATE_NO_WINDOW if IS_WINDOWS else 0


# --------------------------------------------------------------------------- processes
def remote_pids(exclude=()):
    """Process ids of every running copy of the remote (matches 'apple_music_remote.py' in the command line)."""
    skip = set(exclude) | {os.getpid()}
    found = []
    if IS_WINDOWS:
        script = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*apple_music_remote.py*' "
                  "-and $_.ProcessId -ne $PID } | ForEach-Object { $_.ProcessId }")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                                 text=True, timeout=20, creationflags=CREATE_NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        for line in out.split():
            if line.isdigit():
                found.append(int(line))
    else:
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            if "apple_music_remote.py" in cmd and "panel.py" not in cmd:
                found.append(int(d.name))
    return [p for p in found if p not in skip]


def kill_pid(pid):
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15,
                           creationflags=CREATE_NO_WINDOW)
        else:
            os.kill(pid, 9)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


# --------------------------------------------------------------------------- Windows startup
def startup_dir():
    base = os.environ.get("APPDATA")
    if not base:
        return None
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def startup_link():
    d = startup_dir()
    return d / STARTUP_NAME if d else None


def startup_command():
    """(program, arguments, folder) that Windows should run at sign-in: the launcher exe if it is there."""
    exe = amr.ROOT_DIR / "Apple Music Remote.exe"
    if exe.is_file():
        return str(exe), "--background", str(amr.ROOT_DIR)
    return python_for(False), '"%s" --background' % Path(__file__).resolve(), str(amr.ROOT_DIR)


def startup_enabled():
    link = startup_link()
    return bool(link and link.exists())


def set_startup(enabled):
    link = startup_link()
    if link is None:
        raise PanelError("This only works on Windows.")
    if not enabled:
        try:
            link.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            raise PanelError("Could not remove the startup shortcut: %s" % e)
        return
    target, args, folder = startup_command()
    script = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AMR_LINK);"
              "$s.TargetPath=$env:AMR_TARGET;$s.Arguments=$env:AMR_ARGS;$s.WorkingDirectory=$env:AMR_DIR;"
              "$s.WindowStyle=7;$s.Description='Apple Music Remote (starts in the background)';"
              "if($env:AMR_ICON){$s.IconLocation=$env:AMR_ICON};$s.Save()")
    env = dict(os.environ, AMR_LINK=str(link), AMR_TARGET=target, AMR_ARGS=args, AMR_DIR=folder,
               AMR_ICON=target if target.lower().endswith(".exe") else "")
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env,
                           capture_output=True, text=True, timeout=30, creationflags=hidden_flags())
    except (OSError, subprocess.SubprocessError) as e:
        raise PanelError("Could not create the startup shortcut: %s" % e)
    if r.returncode != 0 or not link.exists():
        raise PanelError("Could not create the startup shortcut. %s" % (r.stderr or "").strip()[:200])


# --------------------------------------------------------------------------- browser window
def window_candidates(env=os.environ.get):
    out = []
    for root in (env("ProgramFiles(x86)"), env("ProgramFiles"), env("LocalAppData")):
        if root:
            out.append(os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"))
    for root in (env("ProgramFiles"), env("ProgramFiles(x86)"), env("LocalAppData")):
        if root:
            out.append(os.path.join(root, "Google", "Chrome", "Application", "chrome.exe"))
    for root in (env("ProgramFiles"), env("ProgramFiles(x86)"), env("LocalAppData")):
        if root:
            out.append(os.path.join(root, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"))
    return out


def open_window(url):
    """Show the panel in its own app-style window (no tabs or address bar). Falls back to the default browser."""
    if not IS_WINDOWS:
        log("[dry-run] open window %s" % url)
        return True
    for exe in window_candidates():
        if os.path.isfile(exe):
            try:
                subprocess.Popen([exe, "--app=" + url, "--window-size=1040,820"], close_fds=True)
                return True
            except OSError:
                continue
    try:
        os.startfile(url)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- the manager
class Job:
    """A background command (pip install ...) whose output the panel shows."""

    def __init__(self, name):
        self.name, self.lines, self.running, self.code = name, [], True, None

    def view(self):
        return {"name": self.name, "running": self.running, "code": self.code, "lines": self.lines[-40:]}


class Manager:
    def __init__(self, port=PANEL_PORT):
        self.port = port
        self.lock = threading.RLock()
        self.proc = None
        self.started_cfg = None
        self.busy = ""
        self.job = None
        self.last_error = ""
        self.token = secrets.token_urlsafe(24)
        self.last_window = 0.0
        self.update = {"current": ver.VERSION, "latest": ver.VERSION, "available": False, "error": "", "checked": 0,
                       "page": ver.RELEASES_URL, "notes": ""}
        self._release = None
        self.update_lock = threading.Lock()

    # -- config
    def config(self):
        args = argparse.Namespace(port=None, pin=None, country=None, open=None, match=None, lossless=False)
        return amr.load_config(args)

    def public_config(self):
        raw = self.config()
        # browser_mode in load_config is the saved value (no --lossless here)
        return {k: raw[k] for k in EDITABLE}

    def set_config(self, updates):
        cur = self.config()
        out = {}
        for k, v in (updates or {}).items():
            if k not in EDITABLE:
                raise PanelError("Unknown setting: %s" % k)
            if k == "pin":
                v = str(v).strip()
                if not (4 <= len(v) <= 12 and v.isalnum()):
                    raise PanelError("The PIN must be 4 to 12 letters or digits.")
            elif k == "port":
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    raise PanelError("The port must be a number.")
                if not (1024 <= v <= 65535) or v == self.port:
                    raise PanelError("Pick a port between 1024 and 65535 (not %d)." % self.port)
            elif k == "country":
                v = str(v).strip().lower()
                if len(v) != 2 or not v.isalpha():
                    raise PanelError("The country is a 2-letter code such as in, us or gb.")
            elif k == "open":
                if v not in ("music", "https"):
                    raise PanelError("Open songs in: music or https.")
            else:
                v = bool(v)
            if cur.get(k) != v:
                out[k] = v
        if out:
            try:
                amr.save_config_values(out)
            except OSError as e:
                raise PanelError("Could not save the settings: %s" % e)
        return out

    def new_pin(self):
        pin = "".join(secrets.choice("0123456789") for _ in range(6))
        self.set_config({"pin": pin})
        return pin

    # -- remote process
    def own_running(self):
        return self.proc is not None and self.proc.poll() is None

    def active(self):
        """(port, pin) the running remote really uses. Saved changes only apply after a restart."""
        cfg = self.config()
        if self.own_running() and self.started_cfg:
            return self.started_cfg["port"], self.started_cfg["pin"]
        return cfg["port"], cfg["pin"]

    def remote_up(self):
        return port_open(self.active()[0])

    def start_remote(self):
        with self.lock:
            cfg = self.config()
            if self.own_running() and port_open(self.active()[0]):
                return "already"
            self.busy = "starting"
            try:
                if port_open(cfg["port"]):  # an older or hidden copy still holds the port: it is ours, replace it
                    strays = remote_pids()
                    if not strays:
                        raise PanelError("Port %d is used by another program. Pick a different port below." % cfg["port"])
                    for p in strays:
                        kill_pid(p)
                    for _ in range(20):
                        if not port_open(cfg["port"]):
                            break
                        time.sleep(0.25)
                amr.DATA_DIR.mkdir(parents=True, exist_ok=True)
                try:
                    if amr.LOG_PATH.exists() and amr.LOG_PATH.stat().st_size > 300_000:
                        amr.LOG_PATH.write_bytes(amr.LOG_PATH.read_bytes()[-100_000:])
                    logf = open(amr.LOG_PATH, "ab")
                except OSError:
                    logf = subprocess.DEVNULL
                try:
                    self.proc = subprocess.Popen([python_for(False), "-u", str(REMOTE_PY)], cwd=str(amr.ROOT_DIR),
                                                 stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                                                 creationflags=hidden_flags(), close_fds=True)
                except OSError as e:
                    raise PanelError("Could not start the remote: %s" % e)
                finally:
                    if logf is not subprocess.DEVNULL:
                        logf.close()
                for _ in range(40):
                    if port_open(cfg["port"]):
                        self.started_cfg = {k: cfg[k] for k in RESTART_KEYS}
                        return "started"
                    if self.proc.poll() is not None:
                        break
                    time.sleep(0.25)
                raise PanelError("The remote did not start. See the log at the bottom of this window.")
            except PanelError as e:
                self.last_error = str(e)
                raise
            finally:
                self.busy = ""

    def stop_remote(self):
        with self.lock:
            self.busy = "stopping"
            try:
                stopped = False
                if self.own_running():
                    self.proc.terminate()
                    try:
                        self.proc.wait(4)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
                    stopped = True
                for p in remote_pids():
                    stopped = kill_pid(p) or stopped
                self.proc = None
                self.started_cfg = None
                return stopped
            finally:
                self.busy = ""

    def restart_remote(self):
        self.stop_remote()
        for _ in range(20):
            if not self.remote_up():
                break
            time.sleep(0.25)
        return self.start_remote()

    # -- talking to the running remote
    def remote_api(self, path, body=None, timeout=8):
        port, pin = self.active()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data,
                                     headers={"X-PIN": pin, "Content-Type": "application/json", "X-From": "panel"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode()).get("error")
            except (ValueError, OSError):
                msg = None
            raise PanelError(msg or "The remote answered with error %d" % e.code)
        except (urllib.error.URLError, OSError, ValueError):
            raise PanelError("The remote is not running. Start it first.")

    def player_state(self):
        if not self.remote_up():
            return None
        try:
            return self.remote_api("/api/mode", timeout=3)
        except PanelError:
            return None

    def close_everything(self):
        """Stop the remote, close Apple Music (both the browser window and the app) and any stray copies."""
        result = {"apple_music_closed": False, "remote_stopped": False}
        try:
            if self.remote_up():
                self.remote_api("/api/close", {}, timeout=6)
        except PanelError:
            pass
        wins = []
        try:
            wins = list(amr.music_web_windows()) + list(amr.find_app_windows())
        except Exception:  # noqa: BLE001 - not on Windows
            wins = []
        for h in wins:
            amr.close_window(h)
        result["apple_music_closed"] = bool(wins)
        result["remote_stopped"] = self.stop_remote()
        return result

    # -- tools
    def run_job(self, name, cmd):
        with self.lock:
            if self.job and self.job.running:
                raise PanelError("Another task is still running: %s" % self.job.name)
            job = self.job = Job(name)

        def work():
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     stdin=subprocess.DEVNULL, creationflags=hidden_flags())
                for line in p.stdout:
                    line = line.rstrip()
                    if line:
                        job.lines.append(line[:300])
                job.code = p.wait()
            except OSError as e:
                job.lines.append(str(e))
                job.code = -1
            finally:
                job.running = False
        threading.Thread(target=work, daemon=True).start()
        return job

    def run_func(self, name, fn):
        """Like run_job, but runs a Python function that reports progress by calling say("...")."""
        with self.lock:
            if self.job and self.job.running:
                raise PanelError("Another task is still running: %s" % self.job.name)
            job = self.job = Job(name)

        def work():
            try:
                job.code = 0 if fn(lambda t: job.lines.append(str(t)[:300])) is not False else 1
            except Exception as e:  # shown to the user, never crashes the panel
                job.lines.append("Problem: %s" % e)
                job.code = 1
            finally:
                job.running = False
        threading.Thread(target=work, daemon=True).start()
        return job

    # -- first-run setup check
    def setup_report(self):
        return sc.report(self, startup_enabled(), startup_link() is not None)

    def wait_for_helper(self, say, seconds=40):
        for i in range(seconds):
            st = self.player_state()
            if st and st.get("browser_ready"):
                return True
            time.sleep(1)
        return False

    def ext_auto(self, say):
        say("Switching Apple Music to its own Brave profile with the helper extension loaded…")
        self.set_config({"dedicated_profile": True, "browser_mode": True})
        say("Restarting the remote…")
        self.restart_remote()
        say("Opening Apple Music in Brave…")
        try:
            self.remote_api("/api/open", {})
        except PanelError as e:
            say(str(e))
            return False
        if self.wait_for_helper(say):
            say("Done. The helper is connected. Sign in to Apple Music in that window once (Apple ID).")
            return True
        say("The helper did not connect. This Brave version may not allow loading it automatically.")
        say("Use the manual steps instead: Brave > brave://extensions > Developer mode > Load unpacked > the extension folder.")
        self.set_config({"dedicated_profile": False})
        self.open_brave_extensions()
        return False

    def open_brave_extensions(self):
        exe = amr.brave_path()
        if IS_WINDOWS and exe:
            subprocess.Popen([exe, "brave://extensions"], close_fds=True)
        self.open_folder("extension")

    def setup_fix(self, fid):
        port = self.active()[0]
        if fid == "install_brave":
            return self.run_job("Install Brave", sc.winget_brave())
        if fid == "songinfo":
            return self.install_songinfo()
        if fid == "helper":
            return self.run_job("Install click helper", [python_for(True), "-m", "pip", "install", *sc.PIP_HELPER])
        if fid == "firewall":
            return self.run_job("Allow phone access (accept the Windows permission prompt)", sc.firewall_commands(port))
        if fid == "network_settings":
            if IS_WINDOWS:
                os.startfile("ms-settings:network-wifi")
            return None
        if fid == "start":
            self.start_remote()
            return None
        if fid == "open":
            self.remote_api("/api/open", {})
            return None
        if fid == "ext_auto":
            return self.run_func("Set up the browser helper", self.ext_auto)
        if fid == "ext_manual":
            self.open_brave_extensions()
            return None
        if fid == "startup":
            set_startup(True)
            return None
        raise PanelError("Unknown fix")

    # -- updates from GitHub
    def check_updates(self):
        """Ask GitHub for the newest release. Never raises: problems are shown as text."""
        with self.update_lock:
            try:
                r = updater.check()
                self._release = r.pop("release")
                self.update = dict(r, error="")
            except updater.UpdateError as e:
                self.update = dict(self.update, error=str(e), checked=int(time.time()))
            except Exception as e:  # never break the panel over this
                self.update = dict(self.update, error="Could not check for updates: %s" % e, checked=int(time.time()))
            return self.update

    def install_update(self):
        def work(say):
            if not self._release or not self.update.get("available"):
                self.check_updates()
            if not self.update.get("available"):
                say("You already have the newest version (%s)." % ver.VERSION)
                return True
            try:
                new = updater.install(str(amr.ROOT_DIR), self._release, str(amr.DATA_DIR / "update-backup"), say)
            except updater.UpdateError as e:
                say("Nothing was changed. %s" % e)
                return False
            say("Version %s is installed. Restarting the panel and the remote…" % new)
            self.relaunch()
            return True
        return self.run_func("Update", work)

    def relaunch(self):
        """Close everything, start a fresh panel (it also starts the remote) and quit this one."""
        was_running = self.remote_up()
        try:
            self.stop_remote()
        except PanelError:
            pass
        py = python_for(False)
        args = [py, str(Path(__file__).resolve())] + (["--restart-remote"] if was_running else [])
        code = ("import sys,time,subprocess,json;time.sleep(2);"
                "subprocess.Popen(json.loads(sys.argv[1]),creationflags=int(sys.argv[2]),close_fds=True)")
        if IS_WINDOWS:
            subprocess.Popen([py, "-c", code, json.dumps(args), str(CREATE_NO_WINDOW)], creationflags=CREATE_NO_WINDOW,
                             close_fds=True)
        else:
            log("[dry-run] would restart: %s" % " ".join(args))
            return
        threading.Thread(target=lambda: (time.sleep(0.8), os._exit(0)), daemon=True).start()

    def update_loop(self):
        """Look for a newer version shortly after start and then twice a day; install it when the user asked for that."""
        time.sleep(20)
        while True:
            try:
                cfg = self.config()
                if cfg.get("check_updates", True):
                    st = self.check_updates()
                    if st.get("available") and cfg.get("auto_update") and not (self.job and self.job.running):
                        log("installing version %s automatically" % st["latest"])
                        self.install_update()
            except Exception as e:
                log("update check failed: %s" % e)
            time.sleep(12 * 3600)

    def open_url(self, which):
        urls = {"repo": ver.REPO_URL, "releases": ver.RELEASES_URL, "release": self.update.get("page") or ver.RELEASES_URL}
        url = urls.get(which)
        if not url or not updater.allowed_url(url):
            raise PanelError("Unknown link")
        if IS_WINDOWS:
            os.startfile(url)
        else:
            log("[dry-run] open %s" % url)
        return url

    def install_songinfo(self):
        return self.run_job("Install song info", [python_for(True), "-m", "pip", "install", *PIP_SONGINFO])

    def fix_autoplay(self):
        """Install the click helper, then run the two-step test in a normal console window (it asks y/n)."""
        job = self.run_job("Fix autoplay", [python_for(True), "-m", "pip", "install", *PIP_AUTOPLAY])

        def after():
            while job.running:
                time.sleep(0.3)
            if job.code != 0:
                return
            py, script = python_for(True), str(REMOTE_PY)
            line = '""%s" "%s" --ui-dump & "%s" "%s" --test-open & pause"' % (py, script, py, script)
            if IS_WINDOWS:
                subprocess.Popen(["cmd.exe", "/c", line], creationflags=CREATE_NEW_CONSOLE)
            else:
                log("[dry-run] would run: %s" % line)
        threading.Thread(target=after, daemon=True).start()
        return job

    def open_folder(self, which):
        folder = {"root": amr.ROOT_DIR, "extension": amr.EXT_DIR, "data": amr.DATA_DIR}.get(which)
        if folder is None:
            raise PanelError("Unknown folder")
        folder.mkdir(parents=True, exist_ok=True)
        if IS_WINDOWS:
            os.startfile(str(folder))
        else:
            log("[dry-run] open folder %s" % folder)
        return str(folder)

    def log_tail(self, n=120):
        try:
            data = amr.LOG_PATH.read_bytes()[-40_000:].decode("utf-8", "replace")
        except OSError:
            return ""
        return "\n".join(data.splitlines()[-n:])

    # -- everything the page shows
    def state(self):
        cfg = self.config()
        running = self.remote_up()
        port, pin = self.active()
        needs = False
        if running and self.started_cfg is not None:
            needs = any(self.started_cfg.get(k) != cfg[k] for k in RESTART_KEYS)
        return {
            "remote": {"running": running, "own": self.own_running(), "busy": self.busy, "error": self.last_error,
                       "port": port, "pin": pin, "url": "http://%s:%d" % (amr.lan_ip(), port),
                       "restart_needed": needs},
            "player": self.player_state(),
            "config": self.public_config(),
            "startup": {"enabled": startup_enabled(), "supported": startup_link() is not None},
            "job": self.job.view() if self.job else None,
            "version": ver.VERSION,
            "update": self.update,
            "countries": COUNTRIES,
            "paths": {"root": str(amr.ROOT_DIR), "extension": str(amr.EXT_DIR)},
            "windows": IS_WINDOWS,
        }

    def show_window(self):
        now = time.time()
        if now - self.last_window < 1.5:
            return False
        self.last_window = now
        return open_window("http://127.0.0.1:%d/?t=%s" % (self.port, self.token))

    def write_token(self):
        amr.DATA_DIR.mkdir(parents=True, exist_ok=True)
        TOKEN_PATH.write_text(self.token, encoding="utf-8")


# --------------------------------------------------------------------------- web server
class Handler(BaseHTTPRequestHandler):
    mgr = None
    server_version = "AMRPanel"

    def log_message(self, *a):
        pass

    def _send(self, code, payload, ctype="application/json"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype if ctype.startswith("image/") else ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _safe(self):
        """Only this PC's own page may talk to the panel (blocks other websites and DNS tricks)."""
        host = (self.headers.get("Host") or "").lower()
        if host not in ("127.0.0.1:%d" % self.mgr.port, "localhost:%d" % self.mgr.port):
            return False
        origin = self.headers.get("Origin")
        return origin in (None, "http://127.0.0.1:%d" % self.mgr.port, "http://localhost:%d" % self.mgr.port)

    def _authed(self):
        return hmac.compare_digest(self.headers.get("X-Panel", ""), self.mgr.token)

    def do_GET(self):
        if not self._safe():
            return self._send(403, {"error": "forbidden"})
        path = self.path.split("?")[0]
        if path == "/":
            return self._send(200, PAGE.encode("utf-8"), "text/html")
        if path == "/icon.png":
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png"), "rb") as f:
                    png = f.read()
            except OSError:
                return self._send(404, {"error": "not found"})
            return self._send(200, png, "image/png")
        if not self._authed():
            return self._send(401, {"error": "token"})
        if path == "/api/state":
            return self._send(200, self.mgr.state())
        if path == "/api/log":
            return self._send(200, {"log": self.mgr.log_tail()})
        if path == "/api/setup":
            return self._send(200, self.mgr.setup_report())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._safe():
            return self._send(403, {"error": "forbidden"})
        if not self._authed():
            return self._send(401, {"error": "token"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 20000)).decode("utf-8") or "{}") if n else {}
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._send(400, {"error": "bad request"})
        try:
            self._send(200, dict(self.route(self.path.split("?")[0], body), ok=True))
        except PanelError as e:
            self._send(400, {"ok": False, "error": str(e)})
        except Exception as e:  # noqa: BLE001
            log("error in %s: %s" % (self.path, e))
            self._send(500, {"ok": False, "error": "Something went wrong: %s" % e})

    def route(self, path, body):
        m = self.mgr
        if path == "/api/remote/start":
            return {"result": m.start_remote()}
        if path == "/api/remote/stop":
            return {"stopped": m.stop_remote()}
        if path == "/api/remote/restart":
            return {"result": m.restart_remote()}
        if path == "/api/player/open":
            return m.remote_api("/api/open", {})
        if path == "/api/player/close":
            return m.remote_api("/api/close", {})
        if path == "/api/player/mode":
            if body.get("mode") not in ("browser", "pc"):
                raise PanelError("mode must be browser or pc")
            return m.remote_api("/api/mode", {"mode": body["mode"]})
        if path == "/api/config":
            return {"changed": sorted(m.set_config(body))}
        if path == "/api/pin/new":
            return {"pin": m.new_pin()}
        if path == "/api/startup":
            set_startup(bool(body.get("enabled")))
            return {"enabled": startup_enabled()}
        if path == "/api/close-all":
            return m.close_everything()
        if path == "/api/quit":
            m.close_everything()
            threading.Thread(target=lambda: (time.sleep(0.4), os._exit(0)), daemon=True).start()
            return {"quitting": True}
        if path == "/api/show":
            return {"shown": m.show_window()}
        if path == "/api/setup/fix":
            job = m.setup_fix(str(body.get("id", "")))
            return {"job": job.view() if job else None}
        if path == "/api/update/check":
            return {"update": m.check_updates()}
        if path == "/api/update/install":
            return {"job": m.install_update().view()}
        if path == "/api/open-url":
            return {"opened": m.open_url(str(body.get("which", "")))}
        if path == "/api/setup/done":
            m.set_config({"setup_done": True})
            return {"done": True}
        if path == "/api/tools/songinfo":
            return {"job": m.install_songinfo().view()}
        if path == "/api/tools/autoplay":
            return {"job": m.fix_autoplay().view()}
        if path == "/api/tools/folder":
            return {"folder": m.open_folder(body.get("which", "root"))}
        raise PanelError("unknown action")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def ask_running_panel(port=PANEL_PORT):
    """A panel is already running: ask it to show its window. Returns True when it answered."""
    try:
        token = TOKEN_PATH.read_text(encoding="utf-8").strip()
        req = urllib.request.Request("http://127.0.0.1:%d/api/show" % port, data=b"{}", method="POST",
                                     headers={"X-Panel": token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.status == 200
    except (OSError, ValueError, urllib.error.URLError):
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="Apple Music Remote control panel")
    ap.add_argument("--background", action="store_true", help="start without showing the window (used at Windows startup)")
    ap.add_argument("--port", type=int, default=PANEL_PORT, help=argparse.SUPPRESS)
    ap.add_argument("--restart-remote", action="store_true", help=argparse.SUPPRESS)  # set after an update
    args = ap.parse_args(argv)
    amr.migrate_data()
    mgr = Manager(args.port)
    Handler.mgr = mgr
    try:
        server = Server(("127.0.0.1", args.port), Handler)
    except OSError:
        if not args.background:
            if not ask_running_panel(args.port):
                log("Port %d is taken by something that is not the panel." % args.port)
                return 1
        return 0
    mgr.write_token()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log("Control panel ready on port %d" % args.port)
    cfg = mgr.config()
    if not args.background:
        mgr.show_window()  # first, so the remote's own "hide the new browser window" step never mistakes it for Apple Music

    def autostart():
        if cfg["start_remote_with_panel"] or args.restart_remote:
            try:
                mgr.start_remote()
            except PanelError as e:
                log("remote did not start: %s" % e)
        if startup_enabled() and IS_WINDOWS:  # refresh the shortcut so it always points at this folder
            try:
                set_startup(True)
            except PanelError as e:
                log(str(e))
    threading.Thread(target=autostart, daemon=True).start()
    threading.Thread(target=mgr.update_loop, daemon=True).start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    return 0


# --------------------------------------------------------------------------- the page
PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Music Remote Control Panel</title>
<link rel="icon" type="image/png" href="/icon.png">
<style>
:root{color-scheme:dark;--bg:#0b0b0d;--card:#1c1c1e;--card2:#2c2c2e;--fg:#fff;--mut:#8e8e93;--acc:#fa2d48;--ok:#30d158;--sep:#2c2c2e}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.4 system-ui,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
button,input,select{font:inherit;color:inherit}
button{border:0;cursor:pointer;background:none;padding:0}
main{max-width:1040px;margin:0 auto;padding:22px 22px 60px}
header{display:flex;align-items:center;gap:14px;margin-bottom:18px}
header h1{font-size:26px;margin:0;letter-spacing:-.3px}
header p{margin:0;color:var(--mut);font-size:13px}
.logo{width:42px;height:42px;border-radius:11px;background:linear-gradient(135deg,#ff6a7b,#fa2d48 60%,#c4122b);display:flex;align-items:center;justify-content:center}
.logo svg{width:24px;height:24px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;align-items:start}
@media(max-width:860px){.grid{grid-template-columns:1fr}}
.card{background:var(--card);border-radius:16px;padding:6px 18px 8px;margin:0}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:.8px;color:var(--mut);margin:14px 0 4px;font-weight:600}
.row{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:12px 0;border-top:.5px solid var(--sep)}
.row:first-of-type{border-top:0}
.row .t{min-width:0}.row .t b{font-weight:600;display:block}
.row .t span{color:var(--mut);font-size:13px;display:block}
.pill{display:inline-flex;align-items:center;gap:8px;padding:5px 12px;border-radius:99px;background:var(--card2);font-size:13px;font-weight:600;color:var(--mut)}
.pill i{width:9px;height:9px;border-radius:50%;background:#636366;display:inline-block}
.pill.on{color:var(--fg)}.pill.on i{background:var(--ok)}
.pill.warn i{background:#ff9f0a}
.btns{display:flex;gap:8px;flex-wrap:wrap}
.btn{height:36px;padding:0 16px;border-radius:10px;background:var(--card2);font-weight:600;white-space:nowrap}
.btn:hover{filter:brightness(1.25)}.btn:active{opacity:.7}
.btn.p{background:var(--acc)}.btn.d{background:#3a1519;color:#ff6b6b}
.btn:disabled{opacity:.4;cursor:default;filter:none}
.sw{width:46px;height:28px;border-radius:14px;background:#39393d;position:relative;flex:none;transition:background .2s}
.sw i{position:absolute;top:2px;left:2px;width:24px;height:24px;border-radius:50%;background:#fff;transition:left .2s;box-shadow:0 1px 3px #0006}
.sw.on{background:var(--ok)}.sw.on i{left:20px}
.sw:disabled{opacity:.4}
.seg{display:inline-flex;background:var(--card2);border-radius:10px;padding:2px}
.seg button{padding:6px 14px;border-radius:8px;color:var(--mut);font-weight:600}
.seg button.on{background:#48484a;color:var(--fg)}
input[type=text],input[type=number],select{background:var(--card2);border:0;border-radius:10px;height:36px;padding:0 12px;outline:0;min-width:0}
input[type=text]{width:130px;letter-spacing:2px;text-align:center}
input[type=number]{width:100px;text-align:center}
select{max-width:190px}
.big{font-size:19px;font-weight:700}
.mono{font-family:ui-monospace,Consolas,monospace}
.banner{display:none;margin:10px 0 4px;padding:10px 14px;border-radius:12px;background:#3a2a0a;color:#ffcc66;align-items:center;justify-content:space-between;gap:12px}
.banner.on{display:flex}
.err{color:#ff6b6b;font-size:13px;margin:4px 0 8px}
pre{background:#000;border-radius:10px;padding:10px 12px;margin:6px 0 12px;font:12px/1.45 ui-monospace,Consolas,monospace;color:#c7c7cc;max-height:190px;overflow:auto;white-space:pre-wrap;word-break:break-all}
.full{grid-column:1/-1}
#toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%) translateY(12px);background:#3a3a3cf2;padding:10px 18px;border-radius:20px;opacity:0;pointer-events:none;transition:.2s;max-width:80vw;text-align:center}
#toast.on{opacity:1;transform:translateX(-50%)}
#toast.bad{background:#5a1d22}
.hint{color:var(--mut);font-size:12.5px;margin:2px 0 12px}
.su-i{display:flex;gap:12px;align-items:flex-start;padding:11px 0;border-top:1px solid var(--sep)}
.su-i:first-child{border-top:0}
.su-d{width:11px;height:11px;border-radius:50%;margin-top:5px;flex:none;background:#636366}
.su-d.ok{background:var(--ok)}.su-d.warn{background:#ffd60a}.su-d.fail{background:var(--acc)}.su-d.info{background:#0a84ff}
.su-t{flex:1;min-width:0}.su-t b{display:block}.su-t span{color:var(--mut);font-size:13px}
.su-t ol{margin:6px 0 0 18px;padding:0;color:#c7c7cc;font-size:13px}
.su-g{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.06em;margin:16px 0 2px}
.su-phone{display:flex;gap:18px;align-items:center;flex-wrap:wrap;background:var(--card2);border-radius:14px;padding:14px;margin:10px 0}
.su-phone .qr{width:150px;height:150px;border-radius:10px;overflow:hidden;background:#fff;flex:none}
.su-phone .qr svg{display:block;width:100%;height:100%}
.su-phone .tx{flex:1;min-width:200px}.su-phone .tx p{margin:4px 0;color:#c7c7cc}
.su-sum{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
</style></head><body><main>
<header><div class="logo"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 17V6l10-2v11"/><circle cx="7" cy="17" r="2.5"/><circle cx="17" cy="15" r="2.5"/></svg></div>
<div><h1>Apple Music Remote</h1><p>Control panel for this PC</p></div></header>

<div id="banner" class="banner"><span>Some changes need a restart of the remote to take effect.</span><button class="btn p" id="b-restart2">Restart now</button></div>

<div class="grid">
<section class="card full" id="setup"><h2>Setup check</h2>
 <div class="su-sum"><span class="pill" id="su-pill"><i></i><em>Checking…</em></span><span class="hint" id="su-hint" style="margin:0"></span><div class="btns" style="margin-left:auto"><button class="btn" id="b-su-toggle" style="display:none">Show details</button><button class="btn" id="b-recheck">Check again</button><button class="btn p" id="b-done" style="display:none">Finish setup</button></div></div>
 <div id="su-body">
  <div class="su-g">This PC</div><div id="su-pc"></div>
  <div class="su-g">Your phone or tablet</div>
  <div class="su-phone" id="su-phone"></div><div id="su-ph"></div>
  <pre id="su-job" style="display:none"></pre>
 </div>
</section>

<section class="card"><h2>Remote</h2>
 <div class="row"><div class="t"><b>Status</b><span id="r-sub">Checking…</span></div><span class="pill" id="r-pill"><i></i><em>…</em></span></div>
 <div class="row"><div class="btns"><button class="btn p" id="b-start">Start</button><button class="btn" id="b-stop">Stop</button><button class="btn" id="b-restart">Restart</button></div></div>
 <div class="row"><div class="t"><b>Phone address</b><span>Open this on your phone (same Wi-Fi)</span></div><div class="btns" style="align-items:center"><span class="big mono" id="r-url">-</span><button class="btn" data-copy="r-url">Copy</button></div></div>
 <div class="row"><div class="t"><b>PIN</b><span>Typed once on each phone</span></div><div class="btns" style="align-items:center"><span class="big mono" id="r-pin">••••••</span><button class="btn" id="b-showpin">Show</button><button class="btn" id="b-newpin">New PIN</button></div></div>
 <div class="err" id="r-err"></div>
</section>

<section class="card"><h2>Apple Music on this PC</h2>
 <div class="row"><div class="t"><b>Player</b><span>Browser = 256 kbps in Brave. PC app = lossless.</span></div><div class="seg" id="seg"><button data-m="browser">Browser</button><button data-m="pc">PC app</button></div></div>
 <div class="row"><div class="t"><b>Browser window</b><span id="p-bsub">Brave with the helper extension</span></div><span class="pill" id="p-b"><i></i><em>…</em></span></div>
 <div class="row"><div class="t"><b>PC app</b><span>The Apple Music app from the Microsoft Store</span></div><span class="pill" id="p-p"><i></i><em>…</em></span></div>
 <div class="row"><div class="btns"><button class="btn p" id="b-open">Open Apple Music</button><button class="btn" id="b-close">Close Apple Music</button></div></div>
 <div class="hint" id="p-hint">Start the remote to open or close Apple Music from here.</div>
</section>

<section class="card"><h2>Startup &amp; behaviour</h2>
 <div class="row"><div class="t"><b>Open at Windows startup</b><span>Starts quietly in the background when you sign in</span></div><button class="sw" id="s-startup" aria-label="Open at Windows startup"><i></i></button></div>
 <div class="row"><div class="t"><b>Start the remote with the control panel</b><span>So your phone works right after sign-in</span></div><button class="sw" data-cfg="start_remote_with_panel"><i></i></button></div>
 <div class="row"><div class="t"><b>Open Apple Music when the remote starts</b><span>Uses the player chosen below</span></div><button class="sw" data-cfg="open_on_start"><i></i></button></div>
 <div class="row"><div class="t"><b>Keep my game in front</b><span>Give the screen back after Apple Music opens</span></div><button class="sw" data-cfg="restore_focus"><i></i></button></div>
 <div class="row"><div class="t"><b>Separate Brave profile for Apple Music</b><span>Loads the helper extension for you. Sign in to Apple Music once in that window</span></div><button class="sw" data-cfg="dedicated_profile"><i></i></button></div>
 <div class="row"><div class="t"><b>Play the next queued song automatically</b><span>Needs the song info package (see Tools)</span></div><button class="sw" data-cfg="auto_advance"><i></i></button></div>
</section>

<section class="card"><h2>Settings</h2>
 <div class="row"><div class="t"><b>Player when the remote starts</b></div><div class="seg" id="seg2"><button data-m="browser">Browser</button><button data-m="pc">PC app</button></div></div>
 <div class="row"><div class="t"><b>Open songs in</b><span>For links opened from the phone</span></div><select id="c-open"><option value="music">Apple Music app</option><option value="https">Web browser</option></select></div>
 <div class="row"><div class="t"><b>Apple Music country</b><span>Used for search and charts</span></div><select id="c-country"></select></div>
 <div class="row"><div class="t"><b>Port</b><span>Change only if something else uses it</span></div><div class="btns"><input type="number" id="c-port" min="1024" max="65535"><button class="btn" id="b-saveport">Save</button></div></div>
 <div class="row"><div class="t"><b>PIN</b><span>4 to 12 letters or digits</span></div><div class="btns"><input type="text" id="c-pin" maxlength="12" autocomplete="off"><button class="btn" id="b-savepin">Save</button></div></div>
</section>

<section class="card full" id="upd"><h2>Updates</h2>
 <div class="row"><div class="t"><b id="u-title">Version</b><span id="u-sub">Checking…</span></div><div class="btns"><button class="btn" id="b-ucheck">Check now</button><button class="btn p" id="b-uinstall" style="display:none">Update</button></div></div>
 <div class="row"><div class="t"><b>Project on GitHub</b><span>Source code, release notes and every version</span></div><div class="btns"><button class="btn" data-url="repo">Open repository</button><button class="btn" data-url="releases">Releases</button></div></div>
 <div class="row"><div class="t"><b>Look for updates</b><span>Checks GitHub twice a day. Nothing is installed without you</span></div><button class="sw" data-cfg="check_updates"><i></i></button></div>
 <div class="row"><div class="t"><b>Install updates automatically</b><span>Downloads the newest version from GitHub and restarts the remote. Your settings and playlists are kept</span></div><button class="sw" data-cfg="auto_update"><i></i></button></div>
</section>

<section class="card full"><h2>Tools &amp; cleanup</h2>
 <div class="row"><div class="t"><b>Install song info</b><span>Shows the current song and makes the buttons control Apple Music specifically (optional, needs internet)</span></div><button class="btn" id="b-songinfo">Install</button></div>
 <div class="row"><div class="t"><b>Fix autoplay in the PC app</b><span>Installs a helper, then runs a short test in a console window that asks you y or n</span></div><button class="btn" id="b-autoplay">Run</button></div>
 <div class="row"><div class="t"><b>Folders</b><span>The browser helper extension is in its own folder (load it in Brave once)</span></div><div class="btns"><button class="btn" data-folder="root">Project</button><button class="btn" data-folder="extension">Extension</button><button class="btn" data-folder="data">Settings</button></div></div>
 <pre id="job" style="display:none"></pre>
 <div class="row"><div class="t"><b>Remote log</b><span>What the remote has been doing</span></div><button class="btn" id="b-log">Show</button></div>
 <pre id="log" style="display:none"></pre>
 <div class="row"><div class="t"><b>Close all processes</b><span>Stops the remote, closes Apple Music, and ends any leftover copies</span></div><div class="btns"><button class="btn d" id="b-closeall">Close all</button><button class="btn d" id="b-quit">Quit everything</button></div></div>
</section>
</div></main><div id="toast"></div>
<script>
var TOKEN=new URLSearchParams(location.search).get("t")||"";
try{if(TOKEN)sessionStorage.setItem("amr_pt",TOKEN);else TOKEN=sessionStorage.getItem("amr_pt")||""}catch(e){}
try{history.replaceState(null,"",location.pathname)}catch(e){}
var $=function(s){return document.querySelector(s)},S=null,tt=null,pinShown=false,logOpen=false;
function toast(t,bad){var e=$("#toast");e.textContent=t;e.className="on"+(bad?" bad":"");clearTimeout(tt);tt=setTimeout(function(){e.className=""},bad?4200:2400)}
function api(p,b){var o={headers:{"X-Panel":TOKEN,"Content-Type":"application/json"}};if(b!==undefined){o.method="POST";o.body=JSON.stringify(b)}
  return fetch(p,o).then(function(r){return r.json().catch(function(){return{}}).then(function(j){if(!r.ok||j.ok===false)throw new Error(j.error||("Error "+r.status));return j})})}
function act(p,b,msg){return api(p,b||{}).then(function(j){if(msg)toast(msg);refresh();return j}).catch(function(e){toast(e.message,true);refresh()})}
function pill(id,on,text,warn){var e=$(id);e.className="pill"+(on?" on":"")+(warn?" warn":"");e.querySelector("em").textContent=text}
function setSw(e,on){e.classList.toggle("on",!!on);e.setAttribute("aria-pressed",on?"true":"false")}
function seg(id,mode){document.querySelectorAll(id+" button").forEach(function(b){b.classList.toggle("on",b.getAttribute("data-m")===mode)})}
function idle(e){return document.activeElement!==e}
function paint(s){
  S=s;var r=s.remote,c=s.config,p=s.player;
  pill("#r-pill",r.running,r.busy==="starting"?"Starting…":r.busy==="stopping"?"Stopping…":r.running?"Running":"Stopped",!!r.busy);
  $("#r-sub").textContent=r.running?(r.own?"Started by this panel":"Running (started elsewhere)"):"Not running. Your phone cannot connect.";
  $("#b-start").disabled=r.running||!!r.busy;$("#b-stop").disabled=!r.running||!!r.busy;$("#b-restart").disabled=!r.running||!!r.busy;
  $("#r-url").textContent=r.url.replace("http://","");
  $("#r-pin").textContent=pinShown?r.pin:"•".repeat(r.pin.length);$("#b-showpin").textContent=pinShown?"Hide":"Show";
  $("#r-err").textContent=r.running?"":(r.error||"");
  $("#banner").classList.toggle("on",!!r.restart_needed);
  var up=!!p;
  pill("#p-b",up&&p.browser_open,up?(p.browser_open?(p.browser_ready?"Open, helper connected":"Open, helper not connected"):"Closed"):"Remote stopped",up&&p.browser_open&&!p.browser_ready);
  pill("#p-p",up&&p.pc_open,up?(p.pc_open?"Open":"Closed"):"Remote stopped");
  if(up)seg("#seg",p.mode);else seg("#seg",c.browser_mode?"browser":"pc");
  $("#b-open").disabled=!up;$("#b-close").disabled=!up;
  $("#p-hint").style.display=up?"none":"block";
  seg("#seg2",c.browser_mode?"browser":"pc");
  document.querySelectorAll("[data-cfg]").forEach(function(b){setSw(b,c[b.getAttribute("data-cfg")])});
  setSw($("#s-startup"),s.startup.enabled);$("#s-startup").disabled=!s.startup.supported;
  if(idle($("#c-open")))$("#c-open").value=c.open;
  if(idle($("#c-country")))$("#c-country").value=c.country;
  if(idle($("#c-port")))$("#c-port").value=c.port;
  if(idle($("#c-pin")))$("#c-pin").value=c.pin;
  updPaint(s.update,s.version);
  var j=s.job,pre=$("#job");if(j){pre.style.display="block";pre.textContent=j.name+(j.running?" (working…)":j.code===0?" (done)":" (failed, code "+j.code+")")+"\n"+j.lines.join("\n");pre.scrollTop=pre.scrollHeight}
  $("#b-songinfo").disabled=$("#b-autoplay").disabled=!!(j&&j.running);
  var sj=$("#su-job");if(j&&j.name!==undefined){sj.style.display="block";sj.textContent=pre.textContent;sj.scrollTop=sj.scrollHeight}
}
function refresh(){return api("/api/state").then(paint).catch(function(e){$("#r-sub").textContent="Cannot reach the control panel. Start it again from Apple Music Remote.exe."})}
function fillCountries(list){var s=$("#c-country");if(s.options.length)return;list.forEach(function(x){var o=document.createElement("option");o.value=x[0];o.textContent=x[1]+" ("+x[0]+")";s.appendChild(o)})}
api("/api/state").then(function(s){fillCountries(s.countries);paint(s)}).catch(function(){$("#r-sub").textContent="Cannot reach the control panel. Start it again from Apple Music Remote.exe."});
setInterval(function(){if(!document.hidden)refresh();if(logOpen)loadLog()},2000);
$("#b-start").onclick=function(){toast("Starting…");act("/api/remote/start",{},"Remote started")};
$("#b-stop").onclick=function(){act("/api/remote/stop",{},"Remote stopped")};
function restart(){toast("Restarting…");act("/api/remote/restart",{},"Remote restarted")}
$("#b-restart").onclick=restart;$("#b-restart2").onclick=restart;
$("#b-showpin").onclick=function(){pinShown=!pinShown;if(S)paint(S)};
$("#b-newpin").onclick=function(){if(confirm("Make a new PIN? Phones will have to type it again."))act("/api/pin/new",{},"New PIN created. Restart the remote to use it.")};
document.querySelectorAll("[data-copy]").forEach(function(b){b.onclick=function(){var t=$("#"+b.getAttribute("data-copy")).textContent;
  (navigator.clipboard?navigator.clipboard.writeText("http://"+t):Promise.reject()).then(function(){toast("Copied")},function(){toast("Select the text and copy it",true)})}});
document.querySelectorAll("#seg button").forEach(function(b){b.onclick=function(){if(S&&S.player)act("/api/player/mode",{mode:b.getAttribute("data-m")},"Player switched")}});
document.querySelectorAll("#seg2 button").forEach(function(b){b.onclick=function(){act("/api/config",{browser_mode:b.getAttribute("data-m")==="browser"})}});
$("#b-open").onclick=function(){act("/api/player/open",{},"Opening Apple Music…")};
$("#b-close").onclick=function(){act("/api/player/close",{},"Closing Apple Music…")};
document.querySelectorAll("[data-cfg]").forEach(function(b){b.onclick=function(){var k=b.getAttribute("data-cfg"),o={};o[k]=!S.config[k];act("/api/config",o)}});
$("#s-startup").onclick=function(){var on=!S.startup.enabled;act("/api/startup",{enabled:on},on?"Will open at Windows startup":"Will not open at startup")};
$("#c-open").onchange=function(){act("/api/config",{open:this.value})};
$("#c-country").onchange=function(){act("/api/config",{country:this.value})};
$("#b-saveport").onclick=function(){act("/api/config",{port:$("#c-port").value},"Port saved")};
$("#b-savepin").onclick=function(){act("/api/config",{pin:$("#c-pin").value},"PIN saved")};

var SU=null,suOpen=null,suBusy=false;
function esc(t){return String(t==null?"":t).replace(/[&<>"]/g,function(c){return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]})}
function suRow(i){
  var h='<div class="su-i"><i class="su-d '+i.status+'"></i><div class="su-t"><b>'+esc(i.title)+(i.optional?' <span>(optional)</span>':'')+'</b><span>'+esc(i.detail)+'</span>';
  if(i.steps&&i.steps.length&&i.status!=="ok"&&i.id!=="phone")h+='<ol>'+i.steps.map(function(x){return'<li>'+esc(x)+'</li>'}).join("")+'</ol>';
  h+='</div>';
  if(i.fix&&i.status!=="ok")h+='<button class="btn p" data-fix="'+esc(i.fix.id)+'">'+esc(i.fix.label)+'</button>';
  if(i.id==="extension"&&i.status==="fail")h+='<button class="btn" data-fix="ext_manual">Show me how</button>';
  return h+'</div>';
}
function suIsOpen(){return suOpen===null?!(SU&&SU.done&&!SU.failed&&!SU.warnings):suOpen}
function suPaint(r){
  SU=r;var bad=r.failed,warn=r.warnings,all=!bad&&!warn;
  pill("#su-pill",all,all?"All set":bad?bad+" to fix":warn+" to check",!all&&!bad);
  $("#su-hint").textContent=all?(r.done?"Everything this PC needs is in place.":"Everything checks out. Press Finish setup."):"Press the buttons next to each item. Your game is never interrupted.";
  var open=suIsOpen();
  $("#su-body").style.display=open?"block":"none";
  $("#b-su-toggle").style.display=(all&&r.done)?"inline-block":"none";$("#b-su-toggle").textContent=open?"Hide details":"Show details";
  $("#b-done").style.display=(!r.done&&!bad)?"inline-block":"none";
  $("#su-pc").innerHTML=r.items.filter(function(i){return i.group==="pc"}).map(suRow).join("");
  $("#su-ph").innerHTML=r.items.filter(function(i){return i.group==="phone"}).map(function(i){return suRow(i)}).join("")+
   '<ol style="color:#c7c7cc;font-size:13px;margin:4px 0 0 18px;padding:0"><li>Same Wi-Fi as this PC. Open Chrome on the phone and scan the code (or type the address).</li><li>Type the PIN once.</li><li>Chrome menu &gt; Add to Home screen for a one-tap app icon.</li><li>On the phone, open Settings &gt; Setup check to see its own checks.</li></ol>';
  var p=r.phone;$("#su-phone").innerHTML='<div class="qr">'+(p.qr||"")+'</div><div class="tx"><p>Phone address</p><p class="big mono">'+esc(p.url.replace("http://",""))+'</p><p>PIN <b class="mono" style="font-size:18px">'+esc(p.pin)+'</b></p></div>';
  document.querySelectorAll("#setup [data-fix]").forEach(function(b){b.onclick=function(){
    b.disabled=true;act("/api/setup/fix",{id:b.getAttribute("data-fix")},"Working on it…").then(function(){setTimeout(suLoad,1500)})}});
}
function suLoad(){if(suBusy)return;suBusy=true;api("/api/setup").then(suPaint).catch(function(){}).then(function(){suBusy=false})}
$("#b-recheck").onclick=function(){toast("Checking…");suLoad()};
$("#b-su-toggle").onclick=function(){suOpen=!suIsOpen();suPaint(SU)};
$("#b-done").onclick=function(){act("/api/setup/done",{},"Setup finished").then(function(){suOpen=false;suLoad()})};
suLoad();setInterval(function(){if(!document.hidden)suLoad()},6000);

function updPaint(u,v){
  var t=$("#u-title"),sub=$("#u-sub"),ib=$("#b-uinstall");
  t.textContent="Version "+v;
  if(u.available){sub.textContent="Version "+u.latest+" is available."+(u.notes?" "+u.notes.split("\n")[0].slice(0,140):"");ib.style.display="inline-block";ib.textContent="Update to "+u.latest}
  else{ib.style.display="none";sub.textContent=u.error?u.error:(u.checked?"You have the newest version.":"Not checked yet.")}
}
$("#b-ucheck").onclick=function(){var b=this;b.disabled=true;toast("Checking GitHub…");api("/api/update/check",{}).then(function(j){updPaint(j.update,S?S.version:"");toast(j.update.available?"Version "+j.update.latest+" is available":j.update.error||"You have the newest version",!!j.update.error&&!j.update.available)}).catch(function(e){toast(e.message,true)}).then(function(){b.disabled=false})};
$("#b-uinstall").onclick=function(){if(confirm("Install the new version now? The remote restarts for a few seconds and your settings are kept."))act("/api/update/install",{},"Updating…")};
document.querySelectorAll("[data-url]").forEach(function(b){b.onclick=function(){act("/api/open-url",{which:b.getAttribute("data-url")})}});
$("#b-songinfo").onclick=function(){act("/api/tools/songinfo",{},"Installing…")};
$("#b-autoplay").onclick=function(){act("/api/tools/autoplay",{},"Installing the helper…")};
document.querySelectorAll("[data-folder]").forEach(function(b){b.onclick=function(){act("/api/tools/folder",{which:b.getAttribute("data-folder")})}});
function loadLog(){api("/api/log").then(function(j){var p=$("#log");p.textContent=j.log||"(nothing yet)";p.scrollTop=p.scrollHeight}).catch(function(){})}
$("#b-log").onclick=function(){logOpen=!logOpen;$("#log").style.display=logOpen?"block":"none";$("#b-log").textContent=logOpen?"Hide":"Show";if(logOpen)loadLog()};
$("#b-closeall").onclick=function(){if(confirm("Stop the remote and close Apple Music?"))act("/api/close-all",{},"Everything closed")};
$("#b-quit").onclick=function(){if(confirm("Close everything, including this panel?"))api("/api/quit",{}).then(function(){document.body.innerHTML='<p style="padding:40px;color:#8e8e93">Everything is closed. You can close this window.</p>'}).catch(function(e){toast(e.message,true)})};
</script></body></html>
"""

if __name__ == "__main__":
    sys.exit(main() or 0)
