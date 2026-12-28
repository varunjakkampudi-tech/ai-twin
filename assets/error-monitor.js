/* Client error/console monitoring (central sink when backend set).
 * Captures window errors, unhandled rejections and console.error/warn
 * into a capped ring buffer in memory + localStorage so support can
 * inspect window.__aiTwinErrors. Reports go only to the user-configured backend via
 * window.__aiTwinErrorSink (set by app.js); otherwise local only. */
(function () {
  'use strict';
  var KEY = 'ai-twin-error-log-v1';
  var MAX = 50;
  var buffer = [];
  try {
    var saved = JSON.parse(localStorage.getItem(KEY) || '[]');
    if (Array.isArray(saved)) buffer = saved.slice(-MAX);
  } catch (e) { buffer = []; }

  var clientId = '';
  try {
    clientId = localStorage.getItem('ai-twin-client-id') || '';
    if (!clientId) {
      clientId = 'c' + Math.random().toString(36).slice(2, 14);
      localStorage.setItem('ai-twin-client-id', clientId);
    }
  } catch (e) { clientId = ''; }
  function record(kind, message) {
    try {
      var entry = {
        at: new Date().toISOString(),
        kind: kind,
        message: String(message == null ? '' : message).slice(0, 500),
        route: String(location.hash || '#/').slice(0, 80),
        client_id: clientId
      };
      buffer.push(entry);
      if (window.__aiTwinErrorSink) window.__aiTwinErrorSink(entry);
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
