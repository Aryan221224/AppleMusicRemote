// Runs the notification-controls block of the phone page against fake browser objects.
// usage: node notify_test.js <page-script.js>
const fs = require("fs"), assert = require("assert");
const src = fs.readFileSync(process.argv[2], "utf8");
const a = src.indexOf("var NS={"), b = src.indexOf("function paintNs()");
assert(a > 0 && b > a, "notification block not found");
const block = src.slice(a, b);

const log = [];
const handlers = {};
const audio = { loop: false, paused: true, muted: false,
  play() { this.paused = false; log.push("audio.play"); return Promise.resolve(); },
  pause() { this.paused = true; log.push("audio.pause"); } };
const api = (path) => { log.push("api " + path); return Promise.resolve({}); };
const ctx = {
  $: () => ({ textContent: "", classList: { toggle() {} }, setAttribute() {}, style: {} }),
  navigator: { mediaSession: { metadata: null, playbackState: "none", setActionHandler(n, f) { handlers[n] = f; } } },
  MediaMetadata: function (o) { Object.assign(this, o); },
  Audio: function () { return audio; }, Blob: function (parts, o) { this.parts = parts; this.type = o.type; },
  URL: { createObjectURL: (blob) => { ctx.lastBlob = blob; return "blob:x"; } },
  localStorage: { getItem: () => null, setItem() {} },
  pin: "1", api, paintNow() {}, console };
const fn = new Function(...Object.keys(ctx), block + "; return {NS, nsUpdate, nsStart, nsStop, nsWav, nsArt, nsHandlers, canNs};");
const m = fn(...Object.values(ctx));

(async () => {
  // silent wav is a valid 10 second 8 kHz mono file
  m.nsWav();
  const w = Buffer.from(ctx.lastBlob.parts[0]);
  assert.strictEqual(w.toString("ascii", 0, 4), "RIFF");
  assert.strictEqual(w.toString("ascii", 8, 16), "WAVEfmt ");
  assert.strictEqual(w.readUInt32LE(24), 8000);
  assert.strictEqual(w.readUInt32LE(40), 80000);
  assert.strictEqual(w.length, 44 + 80000);
  assert.ok(w.subarray(44).every((x) => x === 128), "silence");

  // artwork sizes come from the 100x100bb url
  const art = m.nsArt("https://x/img/100x100bb.jpg");
  assert.deepStrictEqual(art.map((o) => o.sizes), ["96x96", "256x256", "512x512"]);
  assert.ok(art[2].src.includes("512x512bb") && art[2].type === "image/jpeg");
  assert.deepStrictEqual(m.nsArt(""), []);

  // nothing happens until turned on and started
  m.nsUpdate({ title: "A" });
  assert.strictEqual(ctx.navigator.mediaSession.metadata, null);

  m.NS.on = true;
  m.nsStart();
  assert.strictEqual(audio.muted, false, "default plays for real so Chrome shows the notification");
  await new Promise((r) => setTimeout(r, 5));
  assert.ok(m.NS.started);
  for (const n of ["play", "pause", "previoustrack", "nexttrack"]) assert.strictEqual(typeof handlers[n], "function", n);
  assert.strictEqual(handlers.seekbackward, null);

  // song details and artwork reach the notification, and playing keeps the silent audio running
  m.nsUpdate({ title: "Sunflower", artist: "Post Malone", album: "Spider-Verse", art: "https://x/100x100bb.jpg", playing: true });
  const md = ctx.navigator.mediaSession.metadata;
  assert.strictEqual(md.title, "Sunflower"); assert.strictEqual(md.artist, "Post Malone"); assert.strictEqual(md.album, "Spider-Verse");
  assert.strictEqual(md.artwork.length, 3);
  assert.strictEqual(ctx.navigator.mediaSession.playbackState, "playing"); assert.strictEqual(audio.paused, false);

  // just after starting, a paused PC does not pause the audio yet, so the notification has time to appear
  m.nsUpdate({ title: "Sunflower", artist: "Post Malone", album: "Spider-Verse", art: "https://x/100x100bb.jpg", playing: false });
  assert.strictEqual(audio.paused, false, "held open right after start");
  m.NS.hold = 0;
  // the PC pausing pauses the audio, so the notification shows Play
  m.nsUpdate({ title: "Sunflower", artist: "Post Malone", album: "Spider-Verse", art: "https://x/100x100bb.jpg", playing: false });
  assert.strictEqual(audio.paused, true); assert.strictEqual(ctx.navigator.mediaSession.playbackState, "paused");

  // buttons call the PC
  log.length = 0;
  handlers.nexttrack(); handlers.previoustrack(); handlers.play();
  assert.deepStrictEqual(log.filter((l) => l.startsWith("api")), ["api /api/next", "api /api/prev", "api /api/playpause"]);

  // seek buttons become volume only when asked
  m.NS.vol = true; m.nsHandlers(true);
  log.length = 0; handlers.seekbackward(); handlers.seekforward();
  assert.deepStrictEqual(log.filter((l) => l.startsWith("api")), ["api /api/voldown", "api /api/volup"]);
  m.NS.vol = false; m.nsHandlers(true);
  assert.strictEqual(handlers.seekbackward, null); assert.strictEqual(handlers.seekforward, null);
  // quiet mode mutes the keep-alive
  m.NS.quiet = true; m.nsStop(); m.nsStart();
  assert.strictEqual(audio.muted, true);
  // turning it off clears everything
  m.nsStop();
  assert.strictEqual(handlers.play, null); assert.strictEqual(ctx.navigator.mediaSession.metadata, null);
  assert.strictEqual(m.NS.started, false); assert.strictEqual(audio.paused, true);
  console.log("notify ok");
})().catch((e) => { console.error(e); process.exit(1); });
