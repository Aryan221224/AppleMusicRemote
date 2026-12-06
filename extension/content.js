// Keeps the helper awake while a music.apple.com tab is open.
(function () {
  "use strict";
  function ping() {
    try { chrome.runtime.sendMessage({ type: "ping" }, function () { void chrome.runtime.lastError; }); } catch (e) { /* extension reloaded */ }
  }
  ping();
  setInterval(ping, 15000);
})();
