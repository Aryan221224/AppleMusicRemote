"""First-run setup check for Apple Music Remote (used by the control panel).

Looks at everything the remote needs on this PC, fixes what it can (installing packages, Brave, the firewall rule, the
browser helper extension) and says in plain words what the user still has to do, on the PC and on the phone.
Nothing here needs anything beyond the Python standard library (plus the bundled qrcodegen.py for the phone QR code).
"""
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import importlib.util

import apple_music_remote as amr

IS_WINDOWS = amr.IS_WINDOWS
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
FIREWALL_RULE = "Apple Music Remote"
PIP_SONGINFO = ["winrt-Windows.Media.Control"]
PIP_HELPER = ["uiautomation"]

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"


def item(id, group, title, status, detail, fix=None, steps=None, optional=False):
    return {"id": id, "group": group, "title": title, "status": status, "detail": detail,
            "fix": fix, "steps": steps or [], "optional": optional}


def have_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def run_quiet(cmd, timeout=20):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                           stdin=subprocess.DEVNULL)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return -1, ""


# --------------------------------------------------------------------------- the individual checks
def check_python():
    v = sys.version_info
    ok = v >= (3, 8)
    return item("python", "pc", "Python", OK if ok else FAIL, "Python %d.%d.%d" % v[:3] if ok else
                "Python 3.8 or newer is needed (python.org, tick \"Add to PATH\")")


def check_data_folder():
    try:
        amr.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=str(amr.DATA_DIR), delete=True):
            pass
        return item("data", "pc", "Settings folder", OK, "Settings are saved in the data folder")
    except OSError as e:
        return item("data", "pc", "Settings folder", FAIL,
                    "Cannot write to the data folder (%s). Move the whole project to a normal folder such as Documents." % e)


def check_browser():
    if not IS_WINDOWS:
        return item("browser", "pc", "Brave browser", INFO, "Windows only")
    path = amr.brave_path()
    if path:
        return item("browser", "pc", "Brave browser", OK, "Found Brave")
    return item("browser", "pc", "Brave browser", FAIL,
                "Brave was not found. It plays Apple Music in the background, so your game is never interrupted.",
                fix={"id": "install_brave", "label": "Install Brave"},
                steps=["Press Install Brave (needs internet and takes about a minute), or download it from brave.com."])


def check_songinfo():
    if not IS_WINDOWS:
        return item("songinfo", "pc", "Song info package", INFO, "Windows only", optional=True)
    if have_module("winrt.windows.media.control") or have_module("winsdk"):
        return item("songinfo", "pc", "Song info package", OK, "Installed: current song and the play buttons work", optional=True)
    return item("songinfo", "pc", "Song info package", WARN,
                "Not installed. The phone cannot show the current song from the PC app, and buttons are less exact.",
                fix={"id": "songinfo", "label": "Install"}, optional=True)


def check_helper():
    if not IS_WINDOWS:
        return item("helper", "pc", "Click helper (PC app only)", INFO, "Windows only", optional=True)
    if have_module("uiautomation"):
        return item("helper", "pc", "Click helper (PC app only)", OK, "Installed", optional=True)
    return item("helper", "pc", "Click helper (PC app only)", INFO,
                "Only needed if you play through the Microsoft Store Apple Music app (lossless).",
                fix={"id": "helper", "label": "Install"}, optional=True)


def check_network(connected=False):
    ip = amr.lan_ip()
    if ip.startswith("127.") or ip.startswith("169.254."):
        return item("network", "pc", "Wi-Fi / network", FAIL,
                    "This PC has no network address. Connect it to the same Wi-Fi (or cable to the same router) as your phone.")
    status, detail, steps = OK, "PC address on your network: %s" % ip, []
    if IS_WINDOWS and not connected:  # a phone that got through proves the network setting is fine
        code, out = run_quiet(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                               "(Get-NetConnectionProfile | Select-Object -First 1 -ExpandProperty NetworkCategory)"], 15)
        cat = out.strip().lower()
        if code == 0 and cat == "public":
            status = WARN
            detail = "Your network is set to Public, so Windows blocks your phone from reaching this PC."
            steps = ["Open Windows Settings > Network & internet > Wi-Fi (or Ethernet) > your network.",
                     "Set Network profile type to Private."]
            return item("network", "pc", "Wi-Fi / network", status, detail,
                        fix={"id": "network_settings", "label": "Open network settings"}, steps=steps)
    return item("network", "pc", "Wi-Fi / network", status, detail)


def firewall_state(port):
    """"ok" when a rule allows this port, "missing" when not, None when it cannot be told."""
    if not IS_WINDOWS:
        return None
    code, out = run_quiet(["netsh", "advfirewall", "firewall", "show", "rule", "name=" + FIREWALL_RULE], 15)
    if code != 0 or "no rules match" in out.lower():
        return "missing"
    ports = re.findall(r"LocalPort:\s*([0-9,\-]+)", out)
    if ports and not any(str(port) in p.split(",") for p in ports):
        return "missing"
    return "ok"


def check_firewall(port, connected=False):
    if connected and IS_WINDOWS:
        return item("firewall", "pc", "Windows Firewall", OK, "A phone has connected, so Windows is letting it through")
    st = firewall_state(port)
    if st is None:
        return item("firewall", "pc", "Windows Firewall", INFO, "Windows only")
    if st == "ok":
        return item("firewall", "pc", "Windows Firewall", OK, "Your phone is allowed to reach port %d" % port)
    return item("firewall", "pc", "Windows Firewall", WARN,
                "Windows may block your phone from reaching port %d. Allow it once (Windows asks for permission)." % port,
                fix={"id": "firewall", "label": "Allow phone access"})


def check_extension(mgr, state):
    cfg = mgr.config()
    steps_manual = ["In Brave open brave://extensions and turn on Developer mode (top right).",
                    "Click Load unpacked and choose the \"extension\" folder of this project (the Extension button opens it).",
                    "Back here press Open Apple Music: the status turns to \"helper connected\"."]
    if not IS_WINDOWS:
        return item("extension", "pc", "Browser helper extension", INFO, "Windows only")
    if not cfg.get("browser_mode", True):
        return item("extension", "pc", "Browser helper extension", INFO,
                    "Not needed: you chose the Apple Music app (lossless) as the player.", optional=True)
    if state is None:
        return item("extension", "pc", "Browser helper extension", WARN,
                    "Start the remote first, then this can be checked.", fix={"id": "start", "label": "Start the remote"})
    if state.get("browser_ready"):
        return item("extension", "pc", "Browser helper extension", OK, "Connected: songs play in Brave in the background")
    if not state.get("browser_open"):
        return item("extension", "pc", "Browser helper extension", WARN,
                    "Apple Music is not open in Brave yet. Open it once so the helper can connect.",
                    fix={"id": "open", "label": "Open Apple Music"}, steps=steps_manual)
    return item("extension", "pc", "Browser helper extension", FAIL,
                "Apple Music is open in Brave but the helper extension is not connected.",
                fix={"id": "ext_auto", "label": "Set up automatically"}, steps=steps_manual)


def check_signin(state):
    detail = ("Open Apple Music in Brave (button above) and sign in with your Apple ID once. "
              "It stays signed in after that.")
    if state is not None and state.get("browser_ready"):
        return item("signin", "pc", "Apple ID", INFO, "Make sure you are signed in to Apple Music in the Brave window "
                    "(it only has to be done once).")
    return item("signin", "pc", "Apple ID", INFO, detail)


def check_startup(startup_on, supported):
    if not supported:
        return item("startup", "pc", "Start with Windows", INFO, "Not available here", optional=True)
    if startup_on:
        return item("startup", "pc", "Start with Windows", OK, "The remote starts quietly when you sign in", optional=True)
    return item("startup", "pc", "Start with Windows", INFO,
                "Optional: start the remote automatically so your phone always works.",
                fix={"id": "startup", "label": "Turn on"}, optional=True)


def check_phone(state, running):
    steps = ["Connect the phone to the same Wi-Fi as this PC.",
             "Scan the QR code (or type the address) in Chrome on the phone.",
             "Type the PIN shown here. It is only asked once.",
             "Chrome menu > Add to Home screen gives a one-tap app icon."]
    if not running:
        return item("phone", "phone", "Phone connection", WARN, "Start the remote first so a phone can connect.",
                    fix={"id": "start", "label": "Start the remote"}, steps=steps)
    seen = (state or {}).get("phone_seen_s")
    if seen is None:
        return item("phone", "phone", "Phone connection", WARN,
                    "No phone has connected since the remote started. Follow the steps below.", steps=steps)
    ago = "just now" if seen < 60 else "%d min ago" % (seen // 60) if seen < 3600 else "over an hour ago"
    return item("phone", "phone", "Phone connection", OK, "A phone or tablet connected %s" % ago)


# --------------------------------------------------------------------------- the report
def qr_svg(text, border=2):
    import qrcodegen
    q = qrcodegen.QrCode.encode_text(text, qrcodegen.QrCode.Ecc.MEDIUM)
    n = q.get_size()
    path = "".join("M%d,%dh1v1h-1z" % (x + border, y + border) for y in range(n) for x in range(n) if q.get_module(x, y))
    full = n + 2 * border
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" shape-rendering="crispEdges">'
            '<rect width="100%%" height="100%%" fill="#fff"/><path d="%s" fill="#000"/></svg>' % (full, full, path))


def report(mgr, startup_on=False, startup_supported=True):
    """Every check, plus what the phone needs (address, PIN, QR code)."""
    cfg = mgr.config()
    state = mgr.player_state()
    running = mgr.remote_up()
    port, pin = mgr.active()
    connected = bool((state or {}).get("phone_seen_s") is not None)
    items = [check_python(), check_data_folder(), check_browser(), check_network(connected), check_firewall(port, connected),
             check_extension(mgr, state), check_signin(state), check_songinfo(), check_helper(),
             check_startup(startup_on, startup_supported), check_phone(state, running)]
    url = "http://%s:%d" % (amr.lan_ip(), port)
    try:
        qr = qr_svg(url)
    except Exception:  # never let a drawing problem break the check
        qr = ""
    bad = [i for i in items if i["status"] == FAIL]
    warn = [i for i in items if i["status"] == WARN]
    return {"items": items, "failed": len(bad), "warnings": len(warn), "done": bool(cfg.get("setup_done")),
            "phone": {"url": url, "pin": pin, "qr": qr, "running": running}}


# --------------------------------------------------------------------------- the fixes
def elevated(args_list):
    """PowerShell that runs netsh as administrator (Windows shows its permission prompt) and waits for it."""
    parts = []
    for a in args_list:
        parts.append("Start-Process netsh -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '%s'" % a.replace("'", "''"))
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(parts)]


def firewall_commands(port):
    return elevated([
        'advfirewall firewall delete rule name="%s"' % FIREWALL_RULE,
        'advfirewall firewall add rule name="%s" dir=in action=allow protocol=TCP localport=%d profile=private,domain' % (FIREWALL_RULE, port),
    ])


def winget_brave():
    return ["winget", "install", "-e", "--id", "Brave.Brave", "--accept-package-agreements", "--accept-source-agreements"]
