// Runs extension/background.js against a mocked chrome + MusicKit.
const vm = require("vm"), fs = require("fs"), assert = require("assert");
const src = fs.readFileSync(require("path").join(__dirname, "..", "extension", "background.js"), "utf8");

function makeEnv({ tabs = [{ id: 7, audible: false }], mk, pollQueue = [] }) {
  const log = { posts: [], badge: [], headers: [], removed: [], dbg: [] };
  const win = { MusicKit: mk };
  let pollWaiters = [];
  const env = {
    log, win,
    pushCmd(c) { pollQueue.push(c); const w = pollWaiters.shift(); if (w) w(); },
  };
  const ctx = {
    console, setTimeout, clearTimeout, setInterval, Promise, JSON, String, Math, Object, Error,
    window: win,
    fetch: async (url, o = {}) => {
      log.headers.push((o.headers || {})["X-Token"]);
      if (url.startsWith("chrome-ext://")) return { ok: true, json: async () => ({ port: 9999, token: "tok" }) };
      if (url.includes("/api/ext/poll")) {
        if (!pollQueue.length) await new Promise((r) => pollWaiters.push(r));
        const cmds = pollQueue.splice(0);
        return { ok: true, json: async () => ({ ok: true, cmds }) };
      }
      log.posts.push({ url, body: JSON.parse(o.body) });
      return { ok: true, json: async () => ({ ok: true }) };
    },
    chrome: {
      runtime: { getURL: (p) => "chrome-ext://x/" + p, onMessage: { addListener() {} }, onStartup: { addListener() {} }, onInstalled: { addListener() {} } },
      alarms: { create() {}, onAlarm: { addListener() {} } },
      action: { setBadgeText: ({ text }) => log.badge.push(text), setBadgeBackgroundColor() {} },
      tabs: { query: async () => tabs.slice(), remove: async (id) => { const i = tabs.findIndex((t) => t.id === id); if (i >= 0) tabs.splice(i, 1); log.removed.push(id); },
              onRemoved: { addListener(f) { env.onRemoved = f; } }, onCreated: { addListener() {} }, onUpdated: { addListener() {} } },
      debugger: {
        attach: async (t, v) => { log.dbg.push(["attach", t.tabId, v]); },
        detach: async () => { log.dbg.push(["detach"]); },
        sendCommand: async (t, method, p) => {
          log.dbg.push([method, p.userGesture]);
          // evaluate the expression in the page like the real browser would, with a flag saying a click happened
          win.__gesture = !!p.userGesture;
          const r = await vm.runInContext(p.expression, ctx);
          return { result: { value: r } };
        },
      },
      scripting: { executeScript: async ({ target, world, func, args }) => {
        assert.strictEqual(world, "MAIN");
        return [{ result: await func(...args) }];
      } },
    },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(src, ctx);
  return env;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function fakeMK(extra = {}) {
  const calls = [];
  const m = Object.assign({
    isAuthorized: true, bitrate: 64, playbackState: 3, isPlaying: false, currentPlaybackTime: 0,
    nowPlayingItem: { title: "Killer Queen", artistName: "Queen", albumName: "Sheer Heart Attack" },
    setQueue: async (o) => { calls.push(["setQueue", o]); }, play: async () => { calls.push(["play"]); m.playbackState = 2; m.isPlaying = true; },
    pause: async () => { calls.push(["pause"]); m.isPlaying = false; m.playbackState = 3; },
    skipToNextItem: async () => calls.push(["next"]), skipToPreviousItem: async () => calls.push(["prev"]),
    seekToTime: async (t) => calls.push(["seek", t]),
  }, extra);
  return { getInstance: () => m, calls, m, PlaybackBitrate: { STANDARD: 64, HIGH: 256 } };
}

(async () => {
  // 1. state is reported, with the token header
  let mk = fakeMK(); mk.m.playbackState = 2; mk.m.isPlaying = true;
  let e = makeEnv({ mk });
  await sleep(100);
  let st = e.log.posts.find((p) => p.url.endsWith("/api/ext/state"));
  assert(st, "state posted"); assert.strictEqual(st.body.title, "Killer Queen"); assert.strictEqual(st.body.state, "playing");
  assert.strictEqual(st.body.playing, true); assert.strictEqual(st.body.tab, true);
  assert(e.log.headers.filter((h) => h !== undefined).every((h) => h === "tok") && e.log.headers.includes("tok"), "every server request carries the token");
  console.log("ok state");

  assert.strictEqual(mk.m.bitrate, 256, "state check raises quality to the best the player offers");
  assert.strictEqual(st.body.bitrate, 256);
  console.log("ok quality (state)");

  // 2. play command: setQueue with the song id, result posted ok
  e.pushCmd({ type: "play", id: "1440650428", n: 5 });
  await sleep(100);
  assert.strictEqual(JSON.stringify(mk.calls[0]), JSON.stringify(["setQueue", { song: "1440650428", startPlaying: true }]));
  let r = e.log.posts.find((p) => p.url.endsWith("/api/ext/result"));
  assert.strictEqual(r.body.ok, true); assert.strictEqual(r.body.n, 5);
  console.log("ok play");

  // 3. next / prev / playpause
  mk.calls.length = 0;
  e.pushCmd({ type: "next", n: 6 }); await sleep(60);
  e.pushCmd({ type: "prev", n: 7 }); await sleep(60);
  mk.m.currentPlaybackTime = 30; e.pushCmd({ type: "prev", n: 8 }); await sleep(60);
  e.pushCmd({ type: "playpause", n: 9 }); await sleep(60);   // was playing -> pause
  e.pushCmd({ type: "playpause", n: 10 }); await sleep(60);  // now paused -> play
  assert.strictEqual(mk.calls.map((c) => c[0]).join(), "next,prev,seek,pause,play");
  console.log("ok transport");

  // 3b. quality is also set right before a song starts, even if the page lowered it
  mk.m.bitrate = 64; mk.calls.length = 0;
  e.pushCmd({ type: "play", id: "5", n: 11 }); await sleep(60);
  assert.strictEqual(mk.m.bitrate, 256);
  console.log("ok quality (play)");

  // 3c. a player without a bitrate setting does not break anything
  { const mk2 = fakeMK(); Object.defineProperty(mk2.m, "bitrate", { get() { return 1; }, set() { throw new Error("nope"); } });
    const e2 = makeEnv({ mk: mk2 }); e2.pushCmd({ type: "next", n: 1 }); await sleep(80);
    assert.strictEqual(e2.log.posts.find((p) => p.url.endsWith("/api/ext/result")).body.ok, true);
    console.log("ok quality (unsupported)"); }

  // 3d. explicit pause only pauses (does nothing when already paused)
  mk = fakeMK(); mk.m.isPlaying = true; mk.m.playbackState = 2;
  e = makeEnv({ mk });
  e.pushCmd({ type: "pause", n: 1 }); await sleep(60);
  e.pushCmd({ type: "pause", n: 2 }); await sleep(60);
  assert.strictEqual(mk.calls.map((c) => c[0]).join(), "pause");
  console.log("ok pause");

  // 3e. close removes every Apple Music tab
  { const tabs3 = [{ id: 1 }, { id: 2 }]; const e3 = makeEnv({ tabs: tabs3, mk: fakeMK() });
    e3.pushCmd({ type: "close", n: 4 }); await sleep(80);
    assert.strictEqual(e3.log.removed.join(), "1,2");
    const r3 = e3.log.posts.find((p) => p.url.endsWith("/api/ext/result"));
    assert.strictEqual(r3.body.ok, true); assert.strictEqual(r3.body.n, 4);
    console.log("ok close"); }

  // 3f. closing a tab tells the program right away
  { const e4 = makeEnv({ tabs: [{ id: 1 }], mk: fakeMK() }); await sleep(60);
    const before = e4.log.posts.filter((p) => p.url.endsWith("/api/ext/state")).length;
    e4.onRemoved(1); await sleep(400);
    assert(e4.log.posts.filter((p) => p.url.endsWith("/api/ext/state")).length > before);
    console.log("ok tab event"); }

  // 3g. autoplay refusal is retried as a click (through the debugger) and then works
  { let allowed = false;
    const mk5 = fakeMK({ setQueue: async function (o) { if (!window_gesture()) { const x = new Error("NotAllowedError: user didn't interact"); x.name = "NotAllowedError"; throw x; } mk5.calls.push(["setQueue", o]); } });
    function window_gesture() { return e5.win.__gesture === true; }
    var e5 = makeEnv({ mk: mk5 });
    e5.pushCmd({ type: "play", id: "9", n: 21 }); await sleep(150);
    const r5 = e5.log.posts.find((p) => p.url.endsWith("/api/ext/result"));
    assert.strictEqual(r5.body.ok, true, JSON.stringify(r5.body));
    assert.strictEqual(e5.log.dbg.map((d) => d[0]).join(), "attach,Runtime.evaluate,detach");
    assert.strictEqual(e5.log.dbg[1][1], true);
    console.log("ok click fallback"); }

  // 4. autoplay block is explained
  mk = fakeMK({ setQueue: async () => { const x = new Error("play() failed because the user didn't interact"); x.name = "NotAllowedError"; throw x; } });
  e = makeEnv({ mk });
  e.pushCmd({ type: "play", id: "1", n: 1 }); await sleep(100);
  r = e.log.posts.find((p) => p.url.endsWith("/api/ext/result"));
  assert.strictEqual(r.body.ok, false); assert(/Click once/.test(r.body.err), r.body.err);
  console.log("ok autoplay message");

  // 5. no tab: state says so, commands fail politely
  e = makeEnv({ tabs: [], mk: fakeMK() });
  e.pushCmd({ type: "next", n: 1 }); await sleep(100);
  st = e.log.posts.find((p) => p.url.endsWith("/api/ext/state"));
  assert.strictEqual(st.body.tab, false);
  r = e.log.posts.find((p) => p.url.endsWith("/api/ext/result"));
  assert.strictEqual(r.body.ok, false); assert(/music\.apple\.com/.test(r.body.err));
  console.log("ok no tab");

  // 6. MusicKit missing in the page
  e = makeEnv({ mk: undefined });
  e.pushCmd({ type: "play", id: "1", n: 1 }); await sleep(100);
  r = e.log.posts.find((p) => p.url.endsWith("/api/ext/result"));
  assert.strictEqual(r.body.ok, false); assert(/not ready/.test(r.body.err));
  st = e.log.posts.find((p) => p.url.endsWith("/api/ext/state"));
  assert.strictEqual(st.body.title === undefined || st.body.title === "", true);
  console.log("ok not ready");
  process.exit(0);
})().catch((e) => { console.error("FAIL", e); process.exit(1); });
