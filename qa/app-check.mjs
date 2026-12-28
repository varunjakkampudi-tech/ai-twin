#!/usr/bin/env node
/* Behavioural check for assets/app.js token storage, booking
   idempotency/recovery wiring and competitor exports/forecast.
   Loads the real studio scripts in a VM with DOM/storage stubs.
   Run: node qa/app-check.mjs   (exit 1 on any failure) */
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const read = (name) => readFileSync(new URL(`../assets/${name}`, import.meta.url), 'utf8');

function storage(seed = {}) {
  const map = new Map(Object.entries(seed));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    _map: map
  };
}
function element() {
  const el = {
    dataset: {}, style: {}, hidden: false, disabled: false,
    innerHTML: '', textContent: '', value: '',
    classList: { add() {}, remove() {}, toggle() { return false; }, contains() { return false; } },
    setAttribute() {}, getAttribute() { return null; },
    addEventListener() {}, appendChild() {}, remove() {}, click() {},
    focus() {}, querySelector() { return element(); },
    querySelectorAll() { return []; }, closest() { return null; }
  };
  return el;
}

const session = storage({
  'twin-backend-url': 'https://backend.example.com',
  'twin-backend-token': 'legacy-bridge-token'
});
const local = storage({ 'cookie-consent': '{"necessary":true}' });
const fetchCalls = [];
const ctx = vm.createContext({
  console, URL, confirm: () => true,
  setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout,
  setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval,
  Blob: globalThis.Blob, AbortController: globalThis.AbortController,
  location: { hash: '#/', protocol: 'http:' },
  navigator: {},
  localStorage: local,
  sessionStorage: session,
  document: {
    title: '', body: element(),
    querySelector: () => element(),
    querySelectorAll: () => [],
    createElement: () => element(),
    addEventListener() {}
  },
  fetch: async (url, opts) => {
    fetchCalls.push({ url, headers: (opts && opts.headers) || {} });
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  }
});
ctx.window = ctx;
ctx.window.addEventListener = () => {};
ctx.window.scrollTo = () => {};

for (const name of ['lib.js', 'content.js', 'control.js', 'live-status.js',
  'import-validate.js']) {
  vm.runInContext(read(name), ctx, { filename: name });
}
vm.runInContext(read('app.js') + `
;globalThis.__t = {
  backendConfig, backendFetch, saasApi, bookingHtml, bookingTokens,
  actionItemsCsv, summaryText, usageForecast, clearTokenState,
  setBackendToken: (t) => { backendToken = t; },
  setSaasToken: (t) => { saasToken = t; },
  pending: () => pendingBooking
};`, ctx, { filename: 'app.js' });
const t = ctx.__t;

let pass = 0, fail = 0;
const check = (name, cond) => {
  console.log(`${cond ? 'PASS' : 'FAIL'}  ${name}`);
  if (cond) pass++; else fail++;
};

/* Token storage: memory-only, legacy sessionStorage token purged. */
check('legacy sessionStorage backend token purged on load',
  session.getItem('twin-backend-token') === null);
check('backend token not restored from storage',
  t.backendConfig().token === '' && t.backendConfig().url === 'https://backend.example.com');

/* Token isolation between bridge and SaaS credentials. */
t.setBackendToken('bridge-token');
await t.backendFetch('/health');
check('bridge call sends bridge token',
  fetchCalls.at(-1).headers.Authorization === 'Bearer bridge-token');
await t.saasApi('/auth/otp', { method: 'POST', body: { email: 'a@example.com' } });
check('anonymous SaaS call sends no Authorization (no bridge leak)',
  !('Authorization' in fetchCalls.at(-1).headers));
t.setSaasToken('saas-token');
await t.saasApi('/workspaces');
check('SaaS call sends SaaS token, not bridge token',
  fetchCalls.at(-1).headers.Authorization === 'Bearer saas-token');

/* Booking token: memory map only, never rendered into the DOM. */
const held = { id: 'bk1', status: 'held', slot_start: 1893456000,
  slot_end: 1893459600, expires_at: 1893456900 };
let html = t.bookingHtml(held);
check('held booking without token shows recovery (paste or release)',
  html.includes('Booking token not in this page')
  && html.includes('data-bk-act="confirm-pasted"')
  && html.includes('data-bk-act="release"'));
t.bookingTokens.set('bk1', 'secret-booking-token');
html = t.bookingHtml(held);
check('held booking with token offers confirm + copy',
  html.includes('data-bk-act="confirm"') && html.includes('data-bk-act="copy-token"'));
check('booking token value is never rendered', !html.includes('secret-booking-token'));
t.clearTokenState();
check('clearTokenState forgets every token',
  t.backendConfig().token === '' && t.bookingTokens.size === 0
  && t.pending() === null);

/* Competitor exports mirror meeting_toolkit shapes/guards. */
const csv = t.actionItemsCsv([
  { type: 'action', title: '=SUM(A1:A9)', done: false },
  { type: 'action', title: 'Call about 1234 5678 9012', done: true },
  { type: 'requirement', title: 'Online booking', done: false }
]);
check('action CSV header + formula guard + unassigned + status',
  csv.startsWith('task,owner,due,status\n')
  && csv.includes("'=SUM(A1:A9),unassigned,,open")
  && csv.includes(',unassigned,,done'));
check('action CSV redacts sensitive numbers',
  !csv.includes('1234 5678 9012') && csv.includes('[redacted]'));
const summary = t.summaryText([
  { type: 'action', title: 'Send proposal', done: true },
  { type: 'requirement', title: 'Online booking', done: false }
]);
check('plain-text summary keeps disclosure + done checkbox',
  summary.includes('disclosed AI representative')
  && summary.includes('- [x] Send proposal')
  && summary.includes('- Online booking'));

/* Usage forecast mirrors forecast_usage thresholds/honesty. */
const day = 86400, start = 1767225600; // 2026-01-01 UTC
const low = t.usageForecast({ included_minutes: 300, used_minutes: 60,
  period_start: start, period_end: start + 30 * day }, start + day);
check('low-data forecast promises no exhaustion date',
  low.confidence === 'low' && low.exhaustion === null);
const hot = t.usageForecast({ included_minutes: 300, used_minutes: 270,
  period_start: start, period_end: start + 30 * day }, start + 15 * day);
check('burn-rate forecast flags critical + overage + exhaustion',
  hot.level === 'critical' && hot.overage > 0 && hot.exhaustion !== null);
check('invalid usage returns null, never invented numbers',
  t.usageForecast({ included_minutes: 0 }) === null);

/* Static wiring guards (retry must reuse the identical attempt). */
const appSrc = read('app.js');
check('no token is written to web storage',
  !/(?:local|session)Storage\.setItem\([^)]*token/i.test(appSrc)
  && !appSrc.includes('sessionSet(BACKEND_TOKEN_KEY'));
check('booking reserve sends idempotency_key from pending attempt',
  appSrc.includes('idempotency_key: attempt.idempotencyKey')
  && appSrc.includes('pendingBooking.fingerprint !== fingerprint'));
check('deduplicated replay + recovery copy present',
  appSrc.includes('out.deduplicated')
  && appSrc.includes('cannot be shown or'));

console.log(`${pass}/${pass + fail} app checks passed`);
process.exit(fail ? 1 : 0);
