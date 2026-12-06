// Apple Music Remote helper (service worker).
// Asks the Apple Music Remote program on this PC for commands (long poll), runs them inside the
// music.apple.com tab with MusicKit, and reports what is playing. Nothing leaves this PC.
"use strict";

const STATES = { 0: "none", 1: "loading", 2: "playing", 3: "paused", 4: "stopped", 5: "ended", 6: "seeking", 8: "waiting", 9: "stalled", 10: "completed" };

let cfg = null;
let running = false;
let reporting = false;

async function loadConfig() {
  if (cfg) return cfg;
  const res = await fetch(chrome.runtime.getURL("config.json"));
  const j = await res.json();
  if (!j || !j.port || !j.token) throw new Error("config.json is missing the port or token");
  cfg = { base: "http://127.0.0.1:" + j.port, token: String(j.token) };
  return cfg;
}

async function api(path, options) {
  const c = await loadConfig();
  const o = Object.assign({}, options || {});
  o.headers = Object.assign({ "X-Token": c.token }, o.headers || {});
  return fetch(c.base + path, o);
}

async function findTab() {
  const tabs = await chrome.tabs.query({ url: "https://music.apple.com/*" });
  if (!tabs.length) return null;
  return tabs.find((t) => t.audible) || tabs[0];
}

// ---- code that runs INSIDE the page (must be self-contained) --------------------------------------------
function pageState(states) {
  try {
    const mk = window.MusicKit;
    const m = mk && mk.getInstance && mk.getInstance();
    if (!m) return { ready: false };
    // The web player's best quality is 256 kbps AAC (Apple does not offer lossless in browsers). Keep it on that.
    let bitrate = 0;
    try {
      const best = (mk.PlaybackBitrate && mk.PlaybackBitrate.HIGH) || 256;
      if (m.bitrate !== best) m.bitrate = best;
      bitrate = Number(m.bitrate) || 0;
    } catch (e) { /* older player: nothing to set */ }
    const it = m.nowPlayingItem;
    const a = (it && it.attributes) || {};
    const code = m.playbackState;
    let art = "";
    try {
      const u = (a.artwork && a.artwork.url) || (it && it.artworkURL) || "";
      if (u) art = String(u).replace("{w}", "100").replace("{h}", "100").replace("{c}", "bb").replace("{f}", "jpg");
    } catch (e) { /* no artwork */ }
    return {
      ready: true,
      art,
      authorized: m.isAuthorized !== false,
      title: String((it && (it.title || a.name)) || ""),
      artist: String((it && (it.artistName || a.artistName)) || ""),
      album: String((it && (it.albumName || a.albumName)) || ""),
      state: states[code] || String(code),
      playing: m.isPlaying === true || code === 2,
      bitrate,
    };
  } catch (e) {
    return { ready: false, err: String(e) };
  }
}

async function pageCommand(type, id) {
  try {
    const mk = window.MusicKit;
    const m = mk && mk.getInstance && mk.getInstance();
    if (!m) return { ok: false, err: "The Apple Music web player is not ready yet (is the tab finished loading?)" };
    try {
      const best = (mk.PlaybackBitrate && mk.PlaybackBitrate.HIGH) || 256;
      if (m.bitrate !== best) m.bitrate = best; // highest quality the web player offers (256 kbps AAC)
    } catch (e) { /* ignore */ }
    if (type === "play") {
      await m.setQueue({ song: String(id), startPlaying: true });
      if (m.playbackState !== 2) await m.play();
    } else if (type === "next") {
      await m.skipToNextItem();
    } else if (type === "prev") {
      // like a player: restart the song if it has been playing a few seconds, else go back
      if (m.currentPlaybackTime > 3) await m.seekToTime(0);
      else await m.skipToPreviousItem();
    } else if (type === "pause") {
      if (m.isPlaying) await m.pause();
    } else if (type === "playpause") {
      if (m.isPlaying) await m.pause();
      else await m.play();
    } else {
      return { ok: false, err: "unknown command " + type };
    }
    return { ok: true };
  } catch (e) {
    const msg = String((e && (e.message || e.name)) || e);
    if (/NotAllowed|user (gesture|activation)|interact/i.test(msg)) {
      return { ok: false, blocked: true, err: "Brave blocked autoplay. Click once anywhere on the Apple Music window (or allow autoplay for it, see README), then tap the song again." };
    }
    return { ok: false, err: msg };
  }
}

async function inTab(tab, func, args) {
  const out = await chrome.scripting.executeScript({ target: { tabId: tab.id }, world: "MAIN", func, args });
  return out && out[0] ? out[0].result : null;
}

// Brave only lets a page start sound after a click. If it refused, run the same command again as if you had clicked.
async function withGesture(tab, type, id) {
  const target = { tabId: tab.id };
  await chrome.debugger.attach(target, "1.3");
  try {
    const expression = "(" + pageCommand.toString() + ")(" + JSON.stringify(type) + "," + JSON.stringify(String(id || "")) + ")";
    const r = await chrome.debugger.sendCommand(target, "Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true });
    return (r && r.result && r.result.value) || { ok: false, err: "no answer from the page" };
  } finally {
    try { await chrome.debugger.detach(target); } catch (e) { /* already detached */ }
  }
}

// ---- reporting ------------------------------------------------------------------------------------------
async function reportState() {
  let body = { tab: false };
  try {
    const tab = await findTab();
    if (tab) {
      const st = (await inTab(tab, pageState, [STATES])) || { ready: false };
      body = Object.assign({ tab: true }, st);
    }
  } catch (e) {
    body = { tab: false, err: String(e) };
  }
  try {
    await api("/api/ext/state", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    setBadge(body.tab ? (body.playing ? "▶" : "ok") : "tab?", body.tab ? "#2e7d32" : "#b26a00");
  } catch (e) {
    setBadge("off", "#b71c1c");
  }
  return body;
}

function setBadge(text, color) {
  try {
    chrome.action.setBadgeText({ text });
    chrome.action.setBadgeBackgroundColor({ color });
  } catch (e) { /* not important */ }
}

async function reportLoop() {
  if (reporting) return;
  reporting = true;
  try {
    for (;;) {
      await reportState();
      await new Promise((r) => setTimeout(r, 1500));
    }
  } finally {
    reporting = false;
  }
}

// ---- commands -------------------------------------------------------------------------------------------
async function runCommand(cmd) {
  let result;
  try {
    if (cmd.type === "close") {
      const tabs = await chrome.tabs.query({ url: "https://music.apple.com/*" });
      for (const t of tabs) await chrome.tabs.remove(t.id);
      result = { ok: true, closed: tabs.length };
    } else {
      const tab = await findTab();
      if (!tab) {
        result = { ok: false, err: "Open music.apple.com in Brave and sign in, then try again." };
      } else {
        result = await inTab(tab, pageCommand, [cmd.type, cmd.id || ""]);
        if (!result) result = { ok: false, err: "no answer from the page" };
        if (result.blocked) {
          try { result = await withGesture(tab, cmd.type, cmd.id); } catch (e) { /* keep the explanation below */ }
        }
      }
    }
  } catch (e) {
    result = { ok: false, err: String(e) };
  }
  try {
    await api("/api/ext/result", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.assign({ n: cmd.n, type: cmd.type }, result)),
    });
  } catch (e) { /* the program will notice we stopped polling */ }
  reportState();
}

async function pollLoop() {
  if (running) return;
  running = true;
  let delay = 500;
  try {
    for (;;) {
      try {
        const res = await api("/api/ext/poll?wait=20");
        if (!res.ok) throw new Error("HTTP " + res.status);
        const j = await res.json();
        delay = 500;
        for (const cmd of j.cmds || []) await runCommand(cmd);
      } catch (e) {
        cfg = null; // the port or secret may have changed: read config.json again next time
        setBadge("off", "#b71c1c");
        await new Promise((r) => setTimeout(r, delay));
        delay = Math.min(delay * 2, 8000); // the program is probably not running; keep trying quietly
      }
    }
  } finally {
    running = false;
  }
}

// Tell the program straight away when the Apple Music window is opened or closed.
let nudge = null;
function nudgeState() {
  clearTimeout(nudge);
  nudge = setTimeout(() => { reportState(); }, 250);
}
try {
  chrome.tabs.onRemoved.addListener(nudgeState);
  chrome.tabs.onCreated.addListener(nudgeState);
  chrome.tabs.onUpdated.addListener((id, change) => { if (change.url || change.status === "complete") nudgeState(); });
} catch (e) { /* not important */ }

function start() {
  pollLoop();
  reportLoop();
}

// The browser may stop an idle service worker: an alarm and the page's ping bring it back.
chrome.alarms.create("amr-keepalive", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(start);
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg && msg.type === "ping") { start(); reply({ ok: true }); }
});
chrome.runtime.onStartup.addListener(start);
chrome.runtime.onInstalled.addListener(start);
start();
