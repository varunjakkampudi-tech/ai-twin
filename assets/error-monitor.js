/* Client error/console monitoring (no network, no PII).
 * Captures window errors, unhandled rejections and console.error/warn
 * into a capped ring buffer in memory + localStorage so support can
 * inspect window.__aiTwinErrors. Nothing is sent anywhere: the studio
 * only talks to the user-configured backend (see validate.py). */
(function () {
  'use strict';
  var KEY = 'ai-twin-error-log-v1';
  var MAX = 50;
  var buffer = [];
  try {
    var saved = JSON.parse(localStorage.getItem(KEY) || '[]');
    if (Array.isArray(saved)) buffer = saved.slice(-MAX);
  } catch (e) { buffer = []; }

  function record(kind, message) {
    try {
      buffer.push({
        at: new Date().toISOString(),
        kind: kind,
        message: String(message == null ? '' : message).slice(0, 500),
        route: String(location.hash || '#/').slice(0, 80)
      });
      buffer = buffer.slice(-MAX);
      localStorage.setItem(KEY, JSON.stringify(buffer));
    } catch (e) { /* monitoring must never break the app */ }
  }

  window.addEventListener('error', function (event) {
    record('error', event.message || 'unknown error');
  });
  window.addEventListener('unhandledrejection', function (event) {
    var reason = event.reason;
    record('unhandledrejection',
      (reason && reason.message) || String(reason || 'unknown rejection'));
  });

  ['error', 'warn'].forEach(function (level) {
    var original = console[level];
    if (typeof original !== 'function') return;
    console[level] = function () {
      record('console.' + level,
        Array.prototype.map.call(arguments, String).join(' '));
      return original.apply(console, arguments);
    };
  });

  window.__aiTwinErrors = function () { return buffer.slice(); };
  window.__aiTwinClearErrors = function () {
    buffer = [];
    try { localStorage.removeItem(KEY); } catch (e) { /* ignore */ }
  };
})();
