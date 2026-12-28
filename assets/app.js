'use strict';
/* Viswatra AI Twin — disclosed AI representative.
   Phase 1 web app: consent, meeting preparation, live session preview,
   notes / requirements, scripts, knowledge base and render queue.
   Data stays in this browser (localStorage) unless the user connects a
   backend in Settings; then only the actions they press (test, sync,
   create session, takeover event) call that backend. The backend URL
   lives in sessionStorage only; every token (backend, SaaS, booking)
   is memory-only — never web storage, never export. */

const main = document.querySelector('#main');
/* Live phase / usage / participant-consent helpers: assets/live-status.js */
const TwinLive = window.TwinLive;
const toast = document.querySelector('#toast');

/* Safe-rendering helpers (esc, nl2br) live in assets/lib.js, loaded first. */

/* ---------- Storage ----------
   Failures are surfaced, not swallowed: a failed write toasts once per
   failure burst (the flag resets on the next successful access), and a
   corrupt saved value toasts once per key. set() returns whether the
   write actually landed so callers can avoid claiming success. */
let storageFailureWarned = false;
const storageParseWarned = new Set();
function warnStorageFailure() {
  if (storageFailureWarned) return;
  storageFailureWarned = true;
  say('Storage full/blocked — changes may not save');
}
const store = {
  get(key, fallback) {
    let raw;
    try {
      raw = localStorage.getItem('twin-' + key);
    } catch { warnStorageFailure(); return fallback; }
    storageFailureWarned = false;
    if (raw === null) return fallback;
    try {
      return JSON.parse(raw);
    } catch {
      if (!storageParseWarned.has(key)) {
        storageParseWarned.add(key);
        say('Saved data could not be read — that section starts fresh');
      }
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem('twin-' + key, JSON.stringify(value));
      storageFailureWarned = false;
      return true;
    } catch { warnStorageFailure(); return false; }
  },
  has(key) {
    try {
      const present = localStorage.getItem('twin-' + key) !== null;
      storageFailureWarned = false;
      return present;
    } catch { warnStorageFailure(); return false; }
  }
};

/* ---------- Backend connection ----------
   URL + backend session id are kept for this tab session only
   (sessionStorage): never localStorage, never in the JSON export, and
   cleared with all local data. "Connected" is claimed only after a
   successful test in this page load; otherwise the studio is honestly
   a local preview. */
/* Tokens are memory-only closure variables, never window properties
   and never web storage: anything in local/sessionStorage is readable
   by every script in this origin and survives in duplicated tabs, so
   the backend bridge token moved here too (it was sessionStorage).
   A reload therefore forgets every token and the user re-enters /
   signs in again — deliberate. Cleared on sign-out, account delete,
   disconnect and clear-all. Residual risk (live XSS can still call
   the API while the page lives) + HttpOnly-cookie future:
   docs/AUDIT-FINAL-2026-12-28.md. */
let saasToken = '';
let backendToken = '';
/* Booking tokens by booking id, memory-only like every other token.
   The server stores only a hash and issues the token once, so losing
   this map (reload/sign-out) is exactly the recovery case the booking
   UI handles: paste a copied token, or release the hold and rebook. */
const bookingTokens = new Map();
/* One in-flight booking attempt kept for safe retry: same workspace,
   slot and idempotency key, so a retry after a lost response replays
   on the server instead of double-booking. Any payload change mints
   a fresh key (the server returns the old booking for a reused key,
   whatever slot the retry asks for). */
let pendingBooking = null;
function clearBookingState() {
  bookingTokens.clear();
  pendingBooking = null;
}
function clearTokenState() {
  saasToken = '';
  backendToken = '';
  clearBookingState();
}
const BACKEND_URL_KEY = 'twin-backend-url';
const BACKEND_SESSION_KEY = 'twin-backend-session';
/* Pre-fix builds kept the bridge token in sessionStorage; purge any
   leftover on load so an upgraded tab does not keep it readable. */
const LEGACY_BACKEND_TOKEN_KEY = 'twin-backend-token';
function sessionGet(key) {
  try { return sessionStorage.getItem(key) || ''; } catch { return ''; }
}
function sessionSet(key, value) {
  try {
    if (value) sessionStorage.setItem(key, value);
    else sessionStorage.removeItem(key);
    return true;
  } catch { return false; }
}
const backendState = {
  connected: false,
  health: null,
  metrics: null,
  sessionId: sessionGet(BACKEND_SESSION_KEY),
  consentSubject: '',
  lastError: '',
  message: ''
};
sessionSet(LEGACY_BACKEND_TOKEN_KEY, '');
function backendConfig() {
  return { url: sessionGet(BACKEND_URL_KEY), token: backendToken };
}
function normalizeBackendUrl(raw) {
  const value = String(raw || '').trim().replace(/\/+$/, '');
  if (!value) return '';
  let parsed;
  try { parsed = new URL(value); } catch { return null; }
  const local = ['localhost','127.0.0.1','[::1]'].includes(parsed.hostname);
  if (parsed.username || parsed.password || parsed.hash) return null;
  if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && local)) return null;
  if (/^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.|0\.)/.test(parsed.hostname)) return null;
  return parsed.origin + parsed.pathname.replace(/\/+$/, '');
}
async function backendFetch(path, options) {
  const { url, token } = backendConfig();
  const base = normalizeBackendUrl(url);
  if (!base) throw new Error('Enter a valid backend URL (https://…) in Settings first');
  const opts = options || {};
  /* Token isolation: an explicit tokenOverride (SaaS calls) is used
     exactly as given — empty means anonymous, never "fall back to the
     backend bridge token". Without an override only the bridge token
     is sent. The two credentials must never substitute for each other. */
  const effectiveToken = 'tokenOverride' in opts ? (opts.tokenOverride || '') : token;
  if (!effectiveToken && !opts.allowAnonymous) throw new Error('Enter the backend token in Settings first');
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  let response;
  try {
    response = await fetch(base + path, {
      method: opts.method || 'GET',
      headers: {
        ...(effectiveToken ? { Authorization: 'Bearer ' + effectiveToken } : {}),
        ...(opts.body !== undefined ? { 'Content-Type': 'application/json' } : {})
      },
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: controller.signal
    });
  } catch (err) {
    throw new Error(err && err.name === 'AbortError'
      ? 'Backend request timed out'
      : 'Could not reach the backend (offline, wrong URL, or CORS blocked)');
  } finally { clearTimeout(timer); }
  let data = null;
  try { data = await response.json(); } catch { /* non-JSON body */ }
  if (!response.ok) {
    const detail = data && typeof data.error === 'string' ? data.error : '';
    const error = new Error(`Backend returned ${response.status}${detail ? ' — ' + detail : ''}`);
    error.status = response.status;
    throw error;
  }
  return data || {};
}
/* uid, nowISO, fmtDate live in assets/lib.js, loaded first. */

/* ---------- Takeover / emergency-stop control ----------
   Contract + pure ack parsing live in assets/control.js. The emergency
   latch is stored in localStorage (twin-emergencyStop) so it survives
   reload and navigation; it is never exported/imported and only an
   explicit operator action (or clearing all local data) removes it. */
backendState.control = { action: '', ack: 'idle', detail: '' };
const emergencyStopLatch = () => parseEmergencyStop(store.get('emergencyStop', null));
function setEmergencyStopLatch(sessionId) {
  store.set('emergencyStop', makeEmergencyStop(sessionId, nowISO()));
}
function clearEmergencyStopLatch() {
  try { localStorage.removeItem('twin-emergencyStop'); } catch { warnStorageFailure(); }
}
/* Send a control action to the backend/agent endpoint. Returns an honest
   ack object; never throws. Falls back to the session event + transition
   endpoints only when /control is not deployed yet (404/405). */
async function sendControl(action) {
  const sessionId = backendState.sessionId;
  if (!sessionId) {
    return { acknowledged: false, agentAcknowledged: false, localOnly: true,
      detail: 'local only — no backend session' };
  }
  const base = `/v1/sessions/${encodeURIComponent(sessionId)}`;
  try {
    const response = await backendFetch(`${base}/control`, {
      method: 'POST', body: controlRequest(action)
    });
    return { ...interpretControlAck(action, response), localOnly: false };
  } catch (err) {
    if (err.status !== 404 && err.status !== 405) {
      return { acknowledged: false, agentAcknowledged: false, localOnly: false,
        detail: `control request failed: ${err.message}` };
    }
  }
  const fallback = controlFallback(action);
  try {
    await backendFetch(`${base}/events`, {
      method: 'POST',
      body: { type: fallback.eventType, payload: { source: 'studio' } }
    });
  } catch (err) {
    return { acknowledged: false, agentAcknowledged: false, localOnly: false,
      detail: `backend event failed: ${err.message}` };
  }
  let transitionNote = '';
  try {
    await backendFetch(`${base}/transition`, {
      method: 'POST', body: { to: fallback.transitionTo }
    });
  } catch (err) {
    transitionNote = `; session transition not applied (${err.message})`;
  }
  return { acknowledged: true, agentAcknowledged: false, localOnly: false,
    detail: 'backend recorded; agent ack pending — external meeting still needs agent data channel / OBS' + transitionNote };
}

/* ---------- View timer registry ----------
   Every timer created by a view (preview session clock, speaking
   indicator, delayed preview answers, render-preview progress) is
   registered here. render() clears the registry on every route change,
   so nothing from a view the user has left can fire afterwards. The
   toast and download timers are deliberately global: they must survive
   navigation (for example "Consent saved" while moving to Studio). */
const viewTimers = new Set();
function trackTimeout(callback, delay) {
  const id = setTimeout(() => { viewTimers.delete(id); callback(); }, delay);
  viewTimers.add(id);
  return id;
}
function trackInterval(callback, delay) {
  const id = setInterval(callback, delay);
  viewTimers.add(id);
  return id;
}
function clearTrackedTimer(id) {
  if (id === null || id === undefined) return;
  clearTimeout(id);
  clearInterval(id);
  viewTimers.delete(id);
}
function clearViewTimers() {
  viewTimers.forEach((id) => { clearTimeout(id); clearInterval(id); });
  viewTimers.clear();
}

let toastTimer = null;
function say(message) {
  toast.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 3400);
}

function download(filename, text, type) {
  const blob = new Blob([text], { type: type || 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 800);
}

async function copyText(text, successMessage) {
  try {
    await navigator.clipboard.writeText(text);
    say(successMessage || 'Copied');
  } catch {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); say(successMessage || 'Copied'); }
    catch { say('Copy failed — select the text and copy manually'); }
    ta.remove();
  }
}

/* ---------- Profile / consent ---------- */
const profile = () => store.get('profile', { name: store.get('name', ''), role: '', languages: ['English'] });
const consentActive = () => store.get('consent', false) === true;
const displayName = () => (profile().name || '').trim() || 'Viswatra AI Twin';

/* KB_SEED, SCRIPT_TEMPLATES, avatarSVG, PLATFORMS, MEETING_MODES,
   AGENCY_TEMPLATES, NOTE_TYPES and their label helpers live in
   assets/content.js, loaded before this file. */
function knowledge() {
  if (!store.has('kb')) {
    store.set('kb', KB_SEED.map((item) => ({ id: uid(), ...item })));
  }
  const kb = store.get('kb', []);
  return Array.isArray(kb) ? kb : [];
}

/* Client Requirement OS (studio mirror of agent/src/requirement_os.py):
   deterministic brief from captured notes — no invented pricing/dates. */
function requirementBrief(list) {
  const text = list.map((n) => `${n.title}. ${n.body || ''}`).join('\n');
  const lines = text.split(/[\n.;]+/).map((x) => x.trim()).filter(Boolean);
  const pick = (re) => [...new Set(lines.filter((l) => re.test(l)))].slice(0, 8);
  const brief = {
    scope: list.filter((n) => n.type === 'requirement').map((n) => n.title),
    budget: pick(/\brs\.?\b|budget|lakh|rupees/i),
    timeline: pick(/within|by next|urgent|asap|\d+\s*(days|weeks|months)/i),
    decisionMaker: pick(/owner|founder|director|decide|approve/i)[0] || '',
    objections: pick(/expensive|costly|concern|worried|not sure|doubt/i),
    approvals: pick(/approved|go ahead|proceed|confirmed|agreed/i),
    nextActions: list.filter((n) => n.type === 'action').map((n) => n.title),
    openQuestions: list.filter((n) => n.type === 'question').map((n) => n.title)
  };
  if (!brief.scope.length) brief.scope = pick(/need|want|require|looking for/i);
  if (!brief.nextActions.length) brief.nextActions = pick(/send|share|schedule|call|follow up/i);
  brief.confidence = (brief.scope.length ? 25 : 0) + (brief.budget.length ? 15 : 0)
    + (brief.timeline.length ? 15 : 0) + (brief.decisionMaker ? 15 : 0)
    + (brief.nextActions.length ? 15 : 0)
    + ((brief.approvals.length || brief.objections.length) ? 15 : 0);
  brief.flags = [];
  if (brief.budget.length) brief.flags.push('Budget mentioned — owner confirms pricing in writing');
  if (brief.timeline.length) brief.flags.push('Timeline mentioned — owner confirms dates');
  if (brief.objections.length) brief.flags.push('Objection raised — owner follow-up');
  if (!brief.decisionMaker) brief.flags.push('Decision-maker not identified');
  if (!brief.scope.length) brief.flags.push('Scope unclear — discovery still open');
  if (brief.confidence < 60) brief.flags.push(`Low confidence (${brief.confidence}/100) — human review before proposal`);
  return brief;
}
function briefMarkdown(b) {
  const block = (t, items) => `## ${t}\n${items.length ? items.map((i) => `- ${i}`).join('\n') : '- None captured'}`;
  return ['# Client requirement brief', '', `Confidence: ${b.confidence}/100`, '',
    block('Scope', b.scope), '', block('Budget mentions (owner review)', b.budget), '',
    block('Timeline mentions (owner review)', b.timeline), '',
    `## Decision-maker\n- ${b.decisionMaker || 'Not identified'}`, '',
    block('Objections', b.objections), '', block('Approvals', b.approvals), '',
    block('Next actions', b.nextActions), '', block('Open questions', b.openQuestions), '',
    block('Human-review flags', b.flags), '',
    'Captured by disclosed AI representative; owner review required before proposal.'].join('\n');
}
const meetings = () => { const m = store.get('meetings', []); return Array.isArray(m) ? m : []; };
const notes = () => { const n = store.get('notes', []); return Array.isArray(n) ? n : []; };
const renders = () => { const r = store.get('renders', []); return Array.isArray(r) ? r : []; };
const meetingTitle = (id) => {
  const m = meetings().find((x) => x.id === id);
  return m ? (m.client || m.goal || 'Meeting') : '';
};

function previewBanner() {
  if (backendState.connected) {
    return `<div class="preview-banner" role="note">Backend connected for notes, knowledge and session records — the live meeting agent still needs its data channel / OBS bridge, so this page remains a preview for meetings.</div>`;
  }
  return `<div class="preview-banner" role="note">Local studio preview — data stays in this browser, not connected to live agent/backend yet. Connect a backend in Settings to sync.</div>`;
}

/* Shown wherever the user types data that will be persisted (audit #2
   item 10): localStorage is unencrypted, so warn at entry point, not
   only in Settings. Clear-all lives in Settings. */
function storageNotice() {
  return `<p class="hint" role="note">Saved unencrypted in this browser only — do not enter passwords, API keys, payment details or other secrets. Clear all local data anytime in <a href="#/settings">Settings</a>.</p>`;
}

function consentNotice() {
  if (consentActive()) return '';
  return `<div class="notice" role="note">
    <p><strong>Consent not saved yet.</strong> Complete the three consent checks before your twin attends any meeting.</p>
    <a class="btn small" href="#/onboarding">Complete consent</a>
  </div>`;
}

/* ================= Landing ================= */
function viewLanding() {
  const latencyTargets = [
    ['Speech recognition', 220], ['Answer generation', 380],
    ['Voice synthesis', 240], ['Avatar & lip-sync', 120]
  ];
  return `
  ${previewBanner()}
  <section class="hero">
    <div>
      <span class="badge">${shieldSVG} Disclosed AI Avatar</span>
      <h1>Your Digital Presence, Transparently Delivered</h1>
      <p class="lead">Viswatra AI Twin is a disclosed AI avatar built exclusively for scheduled meetings,
      studio content, and training — never for impersonation or live interviews.</p>
      <div class="actions">
        <a class="btn" href="#/onboarding">Request Access</a>
        <a class="text-link" href="#/settings">View Provenance &amp; Consent &rarr;</a>
      </div>
      <div class="stats">
        <div><small>Watermarking</small><b>C2PA-ready provenance</b></div>
        <div><small>Attribution</small><b>Persistent On-Screen</b></div>
        <div><small>Consent</small><b>Verified &amp; Revocable</b></div>
      </div>
    </div>
    <div class="avatar-frame">
      <div class="avatar-stage">${avatarSVG}
        <span class="disclosed-tag"><span class="dot"></span> AI-generated twin · Disclosed</span>
      </div>
    </div>
  </section>

  <section class="section" aria-labelledby="how-title">
    <div class="section-head">
      <p class="eyebrow">How it works</p>
      <h2 id="how-title">Prepared, disclosed, and accountable</h2>
      <p class="lead">Your twin only joins meetings everyone knows are avatar-delivered, speaks from
      approved knowledge, and saves every requirement for follow-up.</p>
    </div>
    <div class="grid">
      <article class="card"><div class="step-num">01</div><h3>Consent &amp; prepare</h3>
        <p>Confirm consent, set your display name, approve the script and knowledge your twin may use.</p>
        <a class="link-btn" href="#/onboarding">Start with consent</a></article>
      <article class="card"><div class="step-num">02</div><h3>Meet professionally</h3>
        <p>Join scheduled Zoom, Microsoft Teams or Google Meet calls with a persistent disclosure banner,
        a professional introduction and honest answers.</p>
        <a class="link-btn" href="#/meeting">Prepare a meeting</a></article>
      <article class="card"><div class="step-num">03</div><h3>Notes &amp; follow-up</h3>
        <p>Questions, requirements and action items are captured during the meeting and exported as a
        clear plan for the team.</p>
        <a class="link-btn" href="#/notes">Open notes</a></article>
    </div>
  </section>

  <section class="section" aria-labelledby="platforms-title">
    <div class="section-head">
      <p class="eyebrow">Meeting platforms</p>
      <h2 id="platforms-title">Desktop-first, on the tools clients already use</h2>
      <p class="lead">Prepare once here; joining from the desktop app as a virtual camera and microphone is the supervised meeting bridge being validated — it is not connected from this preview yet.
      Phone-call support follows in a later phase.</p>
    </div>
    <div class="grid">
      ${PLATFORMS.map((p) => `<article class="card platform-card">
        <div class="platform-name">${esc(p)}</div>
        <p>Scheduled meetings with advance disclosure to every participant and the banner visible throughout.</p>
        <span class="pill gold">Disclosure required</span></article>`).join('')}
    </div>
  </section>

  <section class="section split wide-left" aria-labelledby="latency-title">
    <div class="panel">
      <p class="eyebrow">Response latency budget</p>
      <h2 id="latency-title" style="font-size:34px">Under one second, end to end</h2>
      <p class="mut">Target budget for a natural conversation. Stage timings in the session
      preview are simulated against this budget until a live agent is connected.</p>
      <p><span class="pill gold">Simulated preview — not live telemetry</span></p>
      ${latencyTargets.map(([label, ms]) => `<div class="latency-row">
        <span>${esc(label)}</span>
        <span class="latency-bar" aria-hidden="true"><i style="width:${Math.round(ms / 10)}%"></i></span>
        <span class="latency-ms">${ms} ms</span></div>`).join('')}
      <div class="latency-total"><span>Total target</span><span>960 ms of 1,000 ms</span></div>
    </div>
    <article class="card">
      <h3>Trust rules, always on</h3>
      <p>Disclosure is shown before and during every meeting. Answers come only from approved knowledge;
      anything unknown is recorded for follow-up instead of guessed.</p>
      <div class="chip-row">
        <span class="pill navy">Never impersonation</span>
        <span class="pill navy">No interviews</span>
        <span class="pill navy">No undisclosed calls</span>
        <span class="pill gold">Consent revocable</span>
      </div>
      <p><a class="btn ghost" href="#/live">Try the live session preview</a></p>
    </article>
  </section>

  <section class="section panel" aria-labelledby="cta-title">
    <h2 id="cta-title" style="font-size:34px">Ready when your consent is</h2>
    <p class="lead">Set up your twin in minutes: consent, script, knowledge, then your first prepared meeting.</p>
    <div class="actions" style="margin-bottom:0">
      <a class="btn gold" href="#/onboarding">Request Access</a>
      <a class="btn ghost" href="#/studio">Open Studio</a>
    </div>
  </section>`;
}

/* ================= Onboarding / consent ================= */
function viewOnboarding() {
  const p = profile();
  const langs = ['English', 'Telugu', 'Hindi'];
  const selected = Array.isArray(p.languages) && p.languages.length ? p.languages : ['English'];
  return `
  <p class="eyebrow">Consent</p>
  <h2>Consent first. Always.</h2>
  <p class="lead">Your twin is created only from media you own, only for uses you approve,
  and every output stays labelled. All three checks are required.</p>
  <ol class="hint" aria-label="Onboarding steps">
    <li>Consent (this step) — revocable anytime</li>
    <li>Twin setup — name, role, languages, approved knowledge</li>
    <li>Test meeting — disclosure, takeover drill, notes check</li>
    <li>Plan &amp; minutes — choose in Settings; billing is not enabled yet, no payment is taken</li>
    <li>Client meetings — invite always carries the AI pre-disclosure</li>
  </ol>
  <div style="height:26px"></div>
  ${previewBanner()}
  <form class="panel" id="consent-form" novalidate>
    <div class="field-row">
      <div>
        <label for="f-name">Display name for the avatar</label>
        <input id="f-name" name="name" required autocomplete="off"
          placeholder="e.g. Alex — AI Twin" value="${esc(p.name || '')}">
        <p class="hint">Shown to participants together with the AI disclosure.</p>
      </div>
      <div>
        <label for="f-role">Role / title</label>
        <input id="f-role" name="role" autocomplete="off"
          placeholder="e.g. Client Success Representative" value="${esc(p.role || '')}">
        <p class="hint">How your twin introduces its role in meetings.</p>
      </div>
    </div>
    <label>Languages your twin may use</label>
    <div class="lang-row">
      ${langs.map((l) => `<label class="check"><input type="checkbox" name="lang" value="${esc(l)}" ${selected.includes(l) ? 'checked' : ''}> ${esc(l)}</label>`).join('')}
    </div>
    <label class="check"><input type="checkbox" class="consent-check" required>
      I confirm this is my own likeness and I consent to a disclosed AI avatar.</label>
    <label class="check"><input type="checkbox" class="consent-check" required>
      I understand it must never be used for impersonation, interviews, or undisclosed calls.</label>
    <label class="check"><input type="checkbox" class="consent-check" required>
      I agree every meeting and video shows a clear AI disclosure.</label>
    ${storageNotice()}
    <div class="form-actions">
      <button class="btn" type="submit" id="consent-submit" disabled>Save consent &amp; continue</button>
      <span class="small-text" id="consent-hint">Enter a display name and complete all three checks to continue.</span>
    </div>
  </form>`;
}

function bindOnboarding() {
  const form = document.querySelector('#consent-form');
  if (!form) return;
  const nameInput = form.querySelector('#f-name');
  const checks = [...form.querySelectorAll('.consent-check')];
  const submit = form.querySelector('#consent-submit');
  const hint = form.querySelector('#consent-hint');
  const refresh = () => {
    const ready = nameInput.value.trim().length > 0 && checks.every((c) => c.checked);
    submit.disabled = !ready;
    hint.textContent = ready
      ? 'Ready. Consent can be revoked anytime from Settings.'
      : 'Enter a display name and complete all three checks to continue.';
  };
  nameInput.addEventListener('input', refresh);
  checks.forEach((c) => c.addEventListener('change', refresh));
  refresh();
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const languages = [...form.querySelectorAll('input[name="lang"]:checked')].map((i) => i.value);
    const data = {
      name: nameInput.value.trim(),
      role: form.querySelector('#f-role').value.trim(),
      languages: languages.length ? languages : ['English']
    };
    store.set('profile', data);
    store.set('name', data.name);
    store.set('consent', true);
    store.set('consentAt', nowISO());
    say('Consent saved');
    location.hash = '#/studio';
  });
}

/* ================= Studio ================= */
function viewStudio() {
  const p = profile();
  const ms = meetings();
  const ns = notes();
  const openActions = ns.filter((n) => n.type === 'action' && !n.done).length;
  const recentMeetings = [...ms].sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt))).slice(0, 3);
  const recentNotes = [...ns].sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt))).slice(0, 3);
  return `
  <p class="eyebrow">Studio</p>
  <h2>Your twin, at a glance</h2>
  <p class="lead">${consentActive()
    ? `${esc(displayName())}${p.role ? ' · ' + esc(p.role) : ''} — consent active, disclosure always on.`
    : 'Complete consent, then prepare meetings, scripts and knowledge in one place.'}</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  ${consentNotice()}
  <section class="grid four" aria-label="Summary">
    <article class="card stat-card"><small>Consent</small><div class="big">${consentActive() ? 'Active' : 'Pending'}</div>
      <p>${consentActive() ? 'Revocable anytime from Settings.' : 'Three checks required.'}</p>
      <a class="link-btn" href="#/onboarding">Review consent</a></article>
    <article class="card stat-card"><small>Meetings prepared</small><div class="big">${ms.length}</div>
      <p>Zoom, Teams and Google Meet.</p><a class="link-btn" href="#/meeting">Prepare meeting</a></article>
    <article class="card stat-card"><small>Notes &amp; requirements</small><div class="big">${ns.length}</div>
      <p>${openActions} open action item${openActions === 1 ? '' : 's'}.</p>
      <a class="link-btn" href="#/notes">Open notes</a></article>
    <article class="card stat-card"><small>Knowledge answers</small><div class="big">${knowledge().length}</div>
      <p>Approved answers your twin may use.</p><a class="link-btn" href="#/knowledge">Manage knowledge</a></article>
  </section>

  <section class="section" style="margin-top:36px">
    <h3>Quick actions</h3>
    <div class="actions" style="margin:16px 0 0">
      <a class="btn" href="#/meeting">Prepare a meeting</a>
      <a class="btn gold" href="#/live">Live session preview</a>
      <a class="btn ghost" href="#/script">Edit script</a>
      <a class="btn ghost" href="#/render">Render preview</a>
    </div>
  </section>

  <section class="split section" style="margin-top:40px">
    <div>
      <h3>Recent meetings</h3>
      ${recentMeetings.length ? `<div class="item-list">${recentMeetings.map((m) => `
        <article class="item"><div class="item-head"><h3>${esc(m.client || 'Client meeting')}</h3>
        <span class="pill gold">${esc(m.platform || '')}</span></div>
        <p>${esc(m.goal || 'No goal recorded.')}</p>
        <p class="small-text">${m.when ? esc(fmtDate(m.when)) : 'Time not set'}</p></article>`).join('')}</div>`
      : `<div class="empty"><b>No meetings yet</b>Prepare your first disclosed meeting.</div>`}
    </div>
    <div>
      <h3>Recent notes</h3>
      ${recentNotes.length ? `<div class="item-list">${recentNotes.map((n) => `
        <article class="item"><div class="item-head"><h3>${esc(n.title || 'Untitled')}</h3>
        <span class="pill">${esc(noteTypeLabel(n.type))}</span></div>
        <p>${esc((n.body || '').slice(0, 180))}</p></article>`).join('')}</div>`
      : `<div class="empty"><b>No notes yet</b>Requirements and action items will appear here.</div>`}
    </div>
  </section>`;
}

/* ================= Meeting preparation ================= */
function disclosureMessage(m) {
  const when = m.when ? ` on ${fmtDate(m.when)}` : '';
  return `Hello ${m.client || 'there'}, thank you for scheduling this meeting${when} on ${m.platform || 'the meeting platform'}.\n\n`
    + `Please note: you will be speaking with ${displayName()}, a disclosed AI representative of Viswatra Technologies — not a live person. `
    + `The AI disclosure will stay visible throughout the meeting. `
    + `${m.goal ? `Our goal is to ${m.goal.replace(/\.$/, '')}. ` : ''}`
    + `Your questions and requirements will be recorded as notes so the team can follow up with a clear written plan.`;
}

function participantSummaryHtml(meeting) {
  const summary = TwinLive.participantSummary(meeting && meeting.participants);
  if (!summary.total) {
    return '<p class="small-text">Participants: none recorded — add participants so consent can be tracked per person.</p>';
  }
  return `<p class="small-text">Participant consent: ${summary.given} given · ${summary.pending} pending`
    + ` · ${summary.declined} declined · disclosure sent to ${summary.disclosureSent}/${summary.total}</p>`;
}

function viewMeeting() {
  const ms = [...meetings()].sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)));
  return `
  <p class="eyebrow">Meetings</p>
  <h2>Prepare a disclosed meeting</h2>
  <p class="lead">Set the platform, client and goal. The disclosure message updates as you type —
  send it before the meeting so every participant knows in advance.</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  ${consentNotice()}
  <section class="split wide-left">
    <form class="panel" id="meeting-form">
      <div class="field-row">
        <div>
          <label for="m-platform">Platform</label>
          <select id="m-platform" name="platform">
            ${PLATFORMS.map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join('')}
          </select>
        </div>
        <div>
          <label for="m-when">Date &amp; time</label>
          <input id="m-when" name="when" type="datetime-local">
        </div>
      </div>
      <label for="m-client">Client / company</label>
      <input id="m-client" name="client" required placeholder="e.g. Sunrise Dental, Hyderabad" autocomplete="off">
      <label for="m-goal">Meeting goal</label>
      <input id="m-goal" name="goal" required placeholder="e.g. understand their website requirement and agree next steps" autocomplete="off">
      <div class="field-row">
        <div>
          <label for="m-mode">Meeting mode</label>
          <select id="m-mode" name="mode">
            ${MEETING_MODES.map((m) => `<option value="${m.id}" ${m.id === 'participate' ? 'selected' : ''}>${m.label}</option>`).join('')}
          </select>
        </div>
        <div>
          <label for="m-template">Agency template</label>
          <select id="m-template" name="template">
            ${AGENCY_TEMPLATES.map((t) => `<option value="${t.id}">${t.label}</option>`).join('')}
          </select>
        </div>
      </div>
      <label for="m-link">Meeting link (Meet / Zoom / Teams — generates join plan)</label>
      <input id="m-link" name="link" placeholder="https://meet.google.com/xxx-xxxx-xxx" autocomplete="off">
      <div class="readonly-box" id="joinplan-preview" aria-live="polite">Join plan will appear here.</div>
      <label for="m-invite">Paste calendar invite (optional — generates pre-brief)</label>
      <textarea id="m-invite" name="invite" placeholder="Title: Website discussion&#10;Attendees: client@example.com&#10;Agenda: understand requirement on Google Meet"></textarea>
      <div class="form-actions"><button class="btn ghost" type="button" id="gen-prebrief">Generate pre-brief</button></div>
      <div class="readonly-box" id="prebrief-preview" aria-live="polite">Pre-brief will appear here.</div>
      <label for="m-participants">Participants (one per line — name and/or email)</label>
      <textarea id="m-participants" name="participants" placeholder="Asha Rao &lt;asha@example.com&gt;&#10;bala@example.com"></textarea>
      <p class="hint">Each participant starts as consent <strong>pending</strong> with disclosure
      not sent. Record consent per participant in the live preview before the twin joins;
      a declined participant blocks the session. Participant details stay in this browser
      unless you sync to a backend you connected.</p>
      <label for="m-agenda">Agenda</label>
      <textarea id="m-agenda" name="agenda" placeholder="1. Introduction and disclosure&#10;2. Their business and customers&#10;3. Requirement and timeline&#10;4. Next steps"></textarea>
      ${storageNotice()}
      <div class="form-actions">
        <button class="btn" type="submit">Save meeting</button>
        <a class="btn ghost" href="#/live">Open live preview</a>
      </div>
    </form>
    <div class="panel">
      <h3>Disclosure message</h3>
      <p class="mut">Sent to participants before the meeting. Never optional.</p>
      <div class="readonly-box" id="disclosure-preview" aria-live="polite"></div>
      <div class="form-actions">
        <button class="btn gold" type="button" id="copy-disclosure">Copy message</button>
      </div>
    </div>
  </section>

  <section class="section" style="margin-top:44px">
    <h3>Saved meetings (${ms.length})</h3>
    <div style="height:14px"></div>
    ${ms.length ? `<div class="item-list">${ms.map((m) => `
      <article class="item">
        <div class="item-head">
          <h3>${esc(m.client || 'Client meeting')}</h3>
          <span class="pill gold">${esc(m.platform || '')}</span>
        </div>
        <p><strong>Goal:</strong> ${esc(m.goal || '—')}</p>
        <p class="small-text">${esc(modeLabel(m.mode))} · ${esc(templateLabel(m.template))}</p>
        ${m.agenda ? `<p>${nl2br(m.agenda)}</p>` : ''}
        <p class="small-text">${m.when ? esc(fmtDate(m.when)) : 'Time not set'} · Disclosure message ready</p>
        ${participantSummaryHtml(m)}
        <div class="item-actions">
          <button class="btn small ghost" type="button" data-copy-meeting="${esc(m.id)}">Copy disclosure</button>
          <a class="btn small ghost" href="#/live">Live preview</a>
          <a class="btn small ghost" href="#/notes">Notes</a>
          <button class="link-btn danger" type="button" data-delete-meeting="${esc(m.id)}">Delete</button>
        </div>
      </article>`).join('')}</div>`
    : `<div class="empty"><b>No meetings saved yet</b>Fill the form above to prepare your first meeting.</div>`}
  </section>`;
}

function bindMeeting() {
  const form = document.querySelector('#meeting-form');
  if (!form) return;
  const preview = document.querySelector('#disclosure-preview');
  const read = () => ({
    platform: form.querySelector('#m-platform').value,
    when: form.querySelector('#m-when').value,
    client: form.querySelector('#m-client').value.trim(),
    goal: form.querySelector('#m-goal').value.trim(),
    agenda: form.querySelector('#m-agenda').value.trim(),
    mode: form.querySelector('#m-mode').value,
    template: form.querySelector('#m-template').value,
    invite: form.querySelector('#m-invite').value.trim(),
    participants: TwinLive.parseParticipants(
      form.querySelector('#m-participants')?.value || ''),
    link: form.querySelector('#m-link')?.value.trim() || ''
  });
  const refresh = () => { preview.textContent = disclosureMessage(read()); };
  form.addEventListener('input', refresh);
  form.addEventListener('change', refresh);
  refresh();
  document.querySelector('#copy-disclosure').addEventListener('click', () =>
    copyText(disclosureMessage(read()), 'Disclosure message copied'));
  form.querySelector('#m-link')?.addEventListener('input', (e) => {
    const v = e.target.value.trim();
    const box = document.querySelector('#joinplan-preview');
    const meet = v.match(/meet\.google\.com\/([a-z]{3}-[a-z]{4}-[a-z]{3})/i);
    const zoom = v.match(/zoom\.us\/(?:j|wc\/join)\/(\d{9,11})/i);
    const teams = /teams\.(microsoft|live)\.com\//i.test(v);
    box.textContent = meet ? `Google Meet ${meet[1]} — join as "AI Representative - disclosed AI", OBS Virtual Camera + VB-CABLE mic, host admits, spoken disclosure first.`
      : zoom ? `Zoom ${zoom[1]} — join as "AI Representative - disclosed AI", OBS rig, passcode from invite if asked, spoken disclosure first.`
      : teams ? 'Microsoft Teams — organiser admits from lobby, OBS rig, spoken disclosure first.'
      : v ? 'Link not recognised as Meet / Zoom / Teams — check before joining.' : 'Join plan will appear here.';
  });
  document.querySelector('#gen-prebrief')?.addEventListener('click', () => {
    const d = read();
    const emails = [...new Set((d.invite.match(/[\w.+-]+@[\w-]+\.[\w.]+/g) || []))];
    const platform = /zoom/i.test(d.invite) ? 'Zoom' : /teams/i.test(d.invite) ? 'Microsoft Teams' : /meet/i.test(d.invite) ? 'Google Meet' : d.platform;
    const agenda = (d.invite.match(/(?:agenda|goal|purpose)\s*[:\-]\s*([^\n]+)/i) || [])[1] || d.goal;
    document.querySelector('#prebrief-preview').textContent =
      `Meeting: ${d.client || 'Client meeting'} (${platform})\nMode: ${modeLabel(d.mode)} | Template: ${templateLabel(d.template)}\nAttendees: ${emails.join(', ') || 'not listed'}\nGoal: ${agenda || 'discovery and requirement capture'}\nNever commit on: pricing, deadlines, contracts — escalate to owner.\nDisclosure: AI representative, not a live person — state at start, keep label visible.`;
    say('Pre-brief generated');
  });
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const data = read();
    if (!data.client || !data.goal) { say('Add the client and meeting goal first'); return; }
    const list = meetings();
    list.push({ id: uid(), ...data, createdAt: nowISO() });
    store.set('meetings', list);
    say('Meeting saved');
    render();
  });
  document.querySelectorAll('[data-copy-meeting]').forEach((btn) => btn.addEventListener('click', () => {
    const m = meetings().find((x) => x.id === btn.dataset.copyMeeting);
    if (m) copyText(disclosureMessage(m), 'Disclosure message copied');
  }));
  document.querySelectorAll('[data-delete-meeting]').forEach((btn) => btn.addEventListener('click', () => {
    if (!confirm('Delete this meeting? Linked notes are kept.')) return;
    store.set('meetings', meetings().filter((x) => x.id !== btn.dataset.deleteMeeting));
    say('Meeting deleted');
    render();
  }));
}

/* ================= Answer engine (approved knowledge only) ================= */
const STOPWORDS = new Set('the a an and or to of for in on is are do does can you your we our i me my it this that with from will would what how when where who why'.split(' '));
const tokens = (text) => String(text || '').toLowerCase().replace(/[^a-z0-9\s]/g, ' ')
  .split(/\s+/).filter((w) => w.length > 2 && !STOPWORDS.has(w));

function answerQuestion(question) {
  const q = String(question || '').trim();
  const lower = q.toLowerCase();
  if (/\b(price|cost|charge|fee|quote|budget|how much)\b/.test(lower)) {
    return { source: 'Policy', text: 'I do not share pricing in meetings. I will record your requirement in detail, and the team will share a clear written proposal covering scope and next steps.' };
  }
  if (/\b(interview|hire me|job application)\b/.test(lower)) {
    return { source: 'Policy', text: 'I cannot take part in interviews or represent anyone as a candidate. I am a disclosed AI representative for scheduled client meetings, studio content and training only.' };
  }
  if (/\b(human|real person|are you ai|robot)\b/.test(lower)) {
    return { source: 'Disclosure', text: `I am ${displayName()}, a disclosed AI representative of Viswatra Technologies. I am not a live person. I answer from approved information and record anything else for the team to follow up.` };
  }
  const GENERIC = new Set(['support', 'help', 'work', 'works', 'need', 'needs', 'start', 'begin', 'make', 'give', 'tell', 'know', 'want', 'like', 'good', 'best', 'also', 'about', 'there', 'their', 'them', 'then', 'than']);
  const qTokens = new Set(tokens(q));
  let best = null;
  let bestScore = 0;
  let bestStrong = false;
  for (const item of knowledge()) {
    const hay = new Set([...tokens(item.q), ...tokens(item.tags || '')]);
    let score = 0;
    let strong = false;
    qTokens.forEach((t) => {
      if (hay.has(t)) { score += 1; if (!GENERIC.has(t) && t.length >= 5) strong = true; }
    });
    if (score > bestScore) { bestScore = score; best = item; bestStrong = strong; }
  }
  if (best && (bestScore >= 2 || bestStrong)) return { source: 'Knowledge base', text: best.a };
  const script = store.get('script', '');
  if (script && /\b(introduce|yourself|start|begin)\b/.test(lower)) {
    return { source: 'Approved script', text: script.slice(0, 600) };
  }
  return {
    source: 'Follow-up',
    text: 'That is a good question. I do not have an approved answer for it yet, so I will confirm with the team and follow up in writing. I have saved your question in the meeting notes.'
  };
}

/* Simulated preview stage timings, shown against the 1,000 ms target
   budget. These are illustrative values generated in the browser with
   Math.random — not measurements from a live agent. */
function simulatePreviewLatency() {
  const simulatedStage = (min, max) => Math.round(min + Math.random() * (max - min));
  const parts = [
    ['Speech recognition', simulatedStage(140, 260)],
    ['Answer generation', simulatedStage(240, 430)],
    ['Voice synthesis', simulatedStage(150, 280)],
    ['Avatar & lip-sync', simulatedStage(70, 150)]
  ];
  return { parts, total: parts.reduce((sum, [, ms]) => sum + ms, 0) };
}

/* ================= Live session ================= */
let liveState = { status: 'idle', activity: 'listening', meetingId: '', log: [] };

/* Recorded session seconds in this browser (usage estimate input). */
function recordedSessionSeconds() {
  const sessions = store.get('sessions', []);
  if (!Array.isArray(sessions)) return 0;
  return sessions.reduce(
    (sum, entry) => sum + (Number(entry && entry.seconds) || 0), 0);
}
function usageNow(sessionSeconds) {
  return TwinLive.usage(
    store.get('planPreference', ''), recordedSessionSeconds(), sessionSeconds || 0);
}
function usageHtml(sessionSeconds) {
  const usage = usageNow(sessionSeconds);
  const remaining = usage.remainingMinutes === null
    ? 'choose a plan in Settings to see remaining minutes'
    : `${TwinLive.formatMinutes(usage.remainingMinutes)} remaining of ${usage.includedMinutes} min`
      + (usage.overMinutes > 0
        ? ` (${TwinLive.formatMinutes(usage.overMinutes)} over the plan preference)` : '');
  return `<div class="usage-grid">
    <div><small>Plan preference</small><b>${esc(usage.planLabel)}</b></div>
    <div><small>Used (recorded + this session)</small><b>${TwinLive.formatMinutes(usage.usedMinutes)}</b></div>
    <div><small>Remaining minutes</small><b>${esc(remaining)}</b></div>
    <div><small>Estimated cost this session</small><b>${TwinLive.formatCostInr(usage.sessionCostInr)}</b></div>
  </div>
  <p class="small-text usage-note">Estimate only: minutes are recorded in this browser and the
  cost uses the provider planning rate. Billing is not enabled and nothing is charged from this page.</p>`;
}

/* Persistent takeover panel (index.html, outside the routed view):
   visible on every route while a session is running, paused, taken
   over, emergency-stopped, or an emergency latch exists, so control
   is never buried in the live route. Emergency stop works from any
   route; takeover/resume delegate to the live view controls. */
function updateTakeoverPanel() {
  const panel = document.querySelector('#takeover-panel');
  if (!panel) return;
  const latch = emergencyStopLatch();
  const phase = TwinLive.phaseFor(
    latch && liveState.status === 'idle' ? 'stopped' : liveState.status,
    liveState.activity);
  const visible = latch !== null
    || ['live', 'paused', 'takeover', 'stopped'].includes(liveState.status);
  panel.hidden = !visible;
  if (!visible) return;
  const phaseEl = panel.querySelector('#takeover-panel-phase');
  phaseEl.textContent = TwinLive.PHASES[phase].label;
  phaseEl.className = 'pill' + (phase === 'listening' || phase === 'speaking'
    ? ' ok' : phase === 'stopped' ? ' bad' : ' gold');
  panel.querySelector('#takeover-panel-detail').textContent =
    `${TwinLive.PHASES[phase].detail} ${controlAckText()}`;
  panel.querySelector('#panel-takeover').disabled =
    !['live', 'paused', 'takeover'].includes(liveState.status);
  panel.querySelector('#panel-resume').disabled = liveState.status !== 'takeover';
  panel.querySelector('#panel-emergency').disabled =
    liveState.status === 'stopped' && latch !== null;
}
function bindTakeoverPanel() {
  const panel = document.querySelector('#takeover-panel');
  if (!panel || panel.dataset.bound) return;
  panel.dataset.bound = 'true';
  const delegate = (selector, message) => {
    const button = document.querySelector(selector);
    if (button && !button.disabled) { button.click(); return; }
    say(message);
    location.hash = '#/live';
  };
  panel.querySelector('#panel-takeover').addEventListener('click', () =>
    delegate('#session-takeover', 'Open the live preview to take over'));
  panel.querySelector('#panel-resume').addEventListener('click', () =>
    delegate('#session-resume', 'Open the live preview to resume the twin'));
  panel.querySelector('#panel-emergency').addEventListener('click', async () => {
    const button = document.querySelector('#session-emergency');
    if (button && !button.disabled) { button.click(); return; }
    /* Off the live route: latch first, then tell the backend. */
    setEmergencyStopLatch(backendState.sessionId);
    liveState = { ...liveState, status: 'stopped', activity: 'listening' };
    backendState.control = {
      action: 'emergency_stop', ack: 'sending',
      detail: 'latched in this browser; sending to backend…'
    };
    updateTakeoverPanel();
    const ack = await sendControl('emergency_stop');
    backendState.control = {
      action: 'emergency_stop',
      ack: ack.acknowledged ? 'acknowledged' : 'unacknowledged',
      detail: `latched in this browser; ${ack.detail}`
    };
    updateTakeoverPanel();
    say(ack.acknowledged
      ? `Emergency stop — ${ack.detail}`
      : `Emergency stop latched locally — ${ack.detail}. Stop the agent / OBS bridge directly too.`);
  });
}

function controlAckText() {
  const control = backendState.control || { action: '', ack: 'idle', detail: '' };
  if (!control.action) return 'Control: no takeover or emergency-stop command sent yet.';
  const label = { takeover: 'Takeover', resume: 'Resume', emergency_stop: 'Emergency stop' }[control.action] || control.action;
  return `Control: ${label} — ${control.detail || control.ack}.`;
}

function viewLive() {
  const ms = meetings();
  return `
  <p class="eyebrow">Live session preview · Simulated</p>
  <h2>Meeting room preview</h2>
  <p class="lead">Rehearse the exact flow your twin follows: disclosure first, approved answers,
  honest follow-ups, and every question captured into notes. This is a simulated preview in
  your browser — no live agent joins a meeting from here yet.</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  ${consentNotice()}
  <section class="meeting" id="live-meeting" aria-label="Live meeting preview">
    <div class="banner">AI Avatar — Disclosed · Not a live person</div>
    <div class="live-grid">
      <div>
        <div class="live-stage">
          <span class="speaking-ring" aria-hidden="true"></span>
          ${avatarSVG}
          <span class="disclosed-tag"><span class="dot"></span> ${esc(displayName())} · AI-generated twin · Disclosed</span>
        </div>
        <div class="waveform" aria-hidden="true">${'<i></i>'.repeat(17)}</div>
        <div class="session-state">
          <span class="pill" id="session-pill">Not started</span>
          <span class="pill gold">Simulated preview</span>
          <span id="session-timer" aria-label="Preview session time">00:00</span>
        </div>
        <div class="live-phase" id="live-phase" role="status" aria-live="polite">
          <span class="live-phase-dot" aria-hidden="true"></span>
          <span><strong id="live-phase-label">Not started</strong>
          <span id="live-phase-detail">Start the preview to rehearse the session flow.</span></span>
        </div>
        <div class="usage-panel" id="usage-panel" aria-label="Minutes and estimated cost">
          ${usageHtml(0)}
        </div>
        <div class="participant-panel" aria-label="Participant consent">
          <h3 style="color:#fff;margin-bottom:6px">Participant consent</h3>
          <p class="small-text" style="color:rgba(255,255,255,.75);margin:0 0 8px">
            Disclosure and consent are tracked per participant. A declined participant
            blocks the session; pending consent must be confirmed before a real meeting.</p>
          <div id="participant-list"></div>
        </div>
        <label for="live-meeting-select" style="color:#fff">Linked meeting</label>
        <select id="live-meeting-select">
          <option value="">General session (no linked meeting)</option>
          ${ms.map((m) => `<option value="${esc(m.id)}" ${liveState.meetingId === m.id ? 'selected' : ''}>${esc(m.client || 'Client meeting')} · ${esc(m.platform || '')}</option>`).join('')}
        </select>
        <div class="form-actions">
          <button class="btn gold" type="button" id="session-start">Start preview</button>
          <button class="btn ghost" type="button" id="session-pause" style="color:#fff;border-color:#fff" disabled>Pause</button>
          <button class="btn ghost" type="button" id="session-takeover" style="color:#fff;border-color:#fff" disabled>Human takeover</button>
          <button class="btn ghost" type="button" id="session-resume" style="color:#fff;border-color:#fff" disabled>Resume twin</button>
          <button class="btn danger" type="button" id="session-emergency">Emergency stop</button>
          <button class="btn ghost" type="button" id="session-end" style="color:#fff;border-color:#fff" disabled>End &amp; save notes</button>
        </div>
        <p class="control-ack" id="control-ack" role="status" aria-live="polite">${esc(controlAckText())}</p>
        <div id="emergency-banner"></div>
        <div class="latency-panel" aria-label="Simulated response latency preview">
          <h3 style="color:#fff;margin-bottom:6px">Response latency</h3>
          <p style="margin:0 0 8px"><span class="pill gold">Simulated preview — not live telemetry</span></p>
          <p class="small-text" style="color:rgba(255,255,255,.75);margin:0 0 8px">Illustrative stage timings against a 1,000 ms target budget.</p>
          <div id="latency-body"><p class="small-text" style="color:rgba(255,255,255,.75)">Ask a question to see simulated stage timings.</p></div>
        </div>
      </div>
      <div>
        <div class="chat" id="chat" aria-live="polite" aria-label="Conversation">
          <div class="bubble twin"><small>${esc(displayName())} · Disclosed AI · Simulated preview</small>Start the preview and I will introduce myself with full disclosure, then answer client questions from approved knowledge.</div>
        </div>
        <form class="ask-row" id="ask-form">
          <label class="skip" for="ask-input">Client question</label>
          <input id="ask-input" placeholder="Type a client question…" autocomplete="off" disabled>
          <button class="btn gold" type="submit" id="ask-submit" disabled>Ask</button>
        </form>
        <div class="quick-qs" aria-label="Suggested questions">
          ${['What services do you offer?', 'How does the process work?', 'How long will it take?', 'Are you a real person?']
            .map((q) => `<button type="button" data-quick="${esc(q)}">${esc(q)}</button>`).join('')}
        </div>
        <p class="small-text" style="color:rgba(255,255,255,.75);margin-top:16px">
          Human takeover pauses this local preview immediately, cancels any pending answer and sends a takeover control command to the backend session; the acknowledgement state above shows whether the backend — and separately the agent — confirmed. Emergency stop also latches in this browser across reloads until you clear it. Taking over an external Zoom/Teams/Meet call still needs the agent data channel / OBS bridge, which this page cannot do by itself. Resume only when ready.
          Simulated preview: answers come from approved knowledge saved in this browser.
          Every question and answer is captured into Notes when you end the preview.
          Unknown answers are saved as open questions — never guessed.</p>
      </div>
    </div>
  </section>`;
}

function bindLive() {
  const root = document.querySelector('#live-meeting');
  if (!root) return;
  const chat = root.querySelector('#chat');
  const pill = root.querySelector('#session-pill');
  const timerEl = root.querySelector('#session-timer');
  const startBtn = root.querySelector('#session-start');
  const pauseBtn = root.querySelector('#session-pause');
  const takeoverBtn = root.querySelector('#session-takeover');
  const resumeBtn = root.querySelector('#session-resume');
  const emergencyBtn = root.querySelector('#session-emergency');
  const ackEl = root.querySelector('#control-ack');
  const emergencyBanner = root.querySelector('#emergency-banner');
  const endBtn = root.querySelector('#session-end');
  const askForm = root.querySelector('#ask-form');
  const askInput = root.querySelector('#ask-input');
  const askSubmit = root.querySelector('#ask-submit');
  const meetingSelect = root.querySelector('#live-meeting-select');
  const phaseEl = root.querySelector('#live-phase');
  const usageEl = root.querySelector('#usage-panel');
  const participantEl = root.querySelector('#participant-list');
  let seconds = 0;
  let sessionTimer = null;
  let speakingTimer = null;
  const pendingAnswerTimers = new Set();
  let generation = 0;
  const cancelPendingAnswers = () => {
    generation += 1;
    pendingAnswerTimers.forEach((id) => clearTrackedTimer(id));
    pendingAnswerTimers.clear();
  };
  const stopSessionTimers = () => {
    cancelPendingAnswers();
    clearTrackedTimer(sessionTimer); sessionTimer = null;
    clearTrackedTimer(speakingTimer); speakingTimer = null;
  };

  const showAck = (action, ack, detail) => {
    backendState.control = { action, ack, detail };
    if (ackEl) ackEl.textContent = controlAckText();
    updateTakeoverPanel();
  };
  const showPhase = () => {
    const phase = TwinLive.phaseFor(liveState.status, liveState.activity);
    if (phaseEl) {
      phaseEl.dataset.phase = phase;
      phaseEl.querySelector('#live-phase-label').textContent =
        TwinLive.PHASES[phase].label;
      phaseEl.querySelector('#live-phase-detail').textContent =
        TwinLive.PHASES[phase].detail;
    }
    updateTakeoverPanel();
  };
  const setActivity = (activity) => {
    liveState.activity = activity;
    showPhase();
  };
  const showUsage = () => {
    if (usageEl) usageEl.innerHTML = usageHtml(seconds);
  };
  const linkedMeeting = () =>
    meetings().find((m) => m.id === meetingSelect.value) || null;
  const showParticipants = () => {
    if (!participantEl) return;
    const meeting = linkedMeeting();
    const participants = TwinLive.normalizeParticipants(
      meeting && meeting.participants);
    if (!meeting) {
      participantEl.innerHTML = '<p class="small-text" style="color:rgba(255,255,255,.75)">'
        + 'Link a saved meeting to track participant consent, or add participants '
        + 'when preparing the meeting.</p>';
      return;
    }
    if (!participants.length) {
      participantEl.innerHTML = '<p class="small-text" style="color:rgba(255,255,255,.75)">'
        + 'No participants recorded for this meeting yet. Add them in Meetings so '
        + 'disclosure and consent can be tracked per person.</p>';
      return;
    }
    participantEl.innerHTML = participants.map((participant, index) => `
      <div class="participant-row">
        <span class="participant-name">${esc(participant.name)}${participant.email
          ? ` <small>${esc(participant.email)}</small>` : ''}</span>
        <span class="pill ${participant.consent === 'given' ? 'ok'
          : participant.consent === 'declined' ? 'bad' : 'gold'}">
          ${participant.consent === 'given' ? 'Consent given'
            : participant.consent === 'declined' ? 'Consent declined' : 'Consent pending'}</span>
        <label class="participant-check">
          <input type="checkbox" data-participant-disclosure="${index}"
            ${participant.disclosureSent ? 'checked' : ''}> Disclosure sent</label>
        <select data-participant-consent="${index}"
          aria-label="Consent for ${esc(participant.name)}">
          ${TwinLive.CONSENT_STATES.map((state) =>
            `<option value="${state}" ${participant.consent === state ? 'selected' : ''}>${state}</option>`).join('')}
        </select>
      </div>`).join('');
    const saveParticipant = (index, patch) => {
      const list = meetings();
      const target = list.find((m) => m.id === meetingSelect.value);
      if (!target) return;
      const current = TwinLive.normalizeParticipants(target.participants);
      if (!current[index]) return;
      current[index] = { ...current[index], ...patch };
      target.participants = current;
      store.set('meetings', list);
      showParticipants();
    };
    participantEl.querySelectorAll('[data-participant-consent]')
      .forEach((select) => select.addEventListener('change', () =>
        saveParticipant(Number(select.dataset.participantConsent),
          { consent: select.value })));
    participantEl.querySelectorAll('[data-participant-disclosure]')
      .forEach((checkbox) => checkbox.addEventListener('change', () =>
        saveParticipant(Number(checkbox.dataset.participantDisclosure),
          { disclosureSent: checkbox.checked })));
  };
  const showEmergencyBanner = () => {
    const latch = emergencyStopLatch();
    if (!emergencyBanner) return;
    if (!latch) { emergencyBanner.innerHTML = ''; return; }
    const when = latch.at ? ` at ${fmtDate(latch.at)}` : '';
    const session = latch.sessionId
      ? ` for backend session ${esc(latch.sessionId.slice(0, 8))}…` : '';
    emergencyBanner.innerHTML = `<div class="emergency-banner" role="alert">
      <strong>Emergency stop is latched</strong>${esc(when)}${session}. The twin stays
      stopped in this browser across reloads until you clear it.
      <button class="btn ghost" type="button" id="emergency-clear">Clear emergency stop</button>
    </div>`;
    emergencyBanner.querySelector('#emergency-clear').addEventListener('click', () => {
      if (!confirm('Clear the emergency stop? Only do this after confirming the agent/meeting has actually stopped.')) return;
      clearEmergencyStopLatch();
      showEmergencyBanner();
      if (liveState.status === 'stopped') setStatus('idle', 'Emergency stop cleared — not started');
      say('Emergency stop cleared');
    });
  };
  const setStatus = (status, label) => {
    liveState.status = status;
    pill.textContent = label;
    pill.className = 'pill' + (status === 'live' ? ' ok'
      : status === 'paused' || status === 'takeover' ? ' gold'
      : status === 'stopped' ? ' bad' : '');
    const active = status === 'live';
    askInput.disabled = !active;
    askSubmit.disabled = !active;
    startBtn.disabled = status !== 'idle' || Boolean(emergencyStopLatch());
    pauseBtn.disabled = !(status === 'live' || status === 'paused');
    takeoverBtn.disabled = !(status === 'live' || status === 'paused' || status === 'takeover');
    takeoverBtn.textContent = status === 'takeover' ? 'Retry takeover' : 'Human takeover';
    resumeBtn.disabled = status !== 'takeover';
    emergencyBtn.disabled = status === 'stopped';
    pauseBtn.textContent = status === 'paused' ? 'Resume' : 'Pause';
    endBtn.disabled = status === 'idle';
    showPhase();
  };
  const haltLocally = () => {
    clearTrackedTimer(sessionTimer); sessionTimer = null;
    cancelPendingAnswers();
    clearTrackedTimer(speakingTimer); speakingTimer = null;
    root.classList.remove('speaking');
  };
  const tick = () => {
    seconds += 1;
    timerEl.textContent = String(Math.floor(seconds / 60)).padStart(2, '0') + ':' + String(seconds % 60).padStart(2, '0');
    showUsage();
  };
  const addBubble = (kind, who, text) => {
    const div = document.createElement('div');
    div.className = 'bubble ' + kind;
    const small = document.createElement('small');
    small.textContent = who;
    div.appendChild(small);
    div.appendChild(document.createTextNode(text));
    chat.appendChild(div);
    chat.scrollTop = chat.scrollHeight;
  };
  const speak = (ms) => {
    root.classList.add('speaking');
    setActivity('speaking');
    clearTrackedTimer(speakingTimer);
    speakingTimer = trackTimeout(() => {
      root.classList.remove('speaking');
      if (liveState.status === 'live') setActivity('listening');
    }, ms || 2600);
  };
  const showSimulatedLatency = ({ parts, total }) => {
    const withinTarget = total <= 1000;
    root.querySelector('#latency-body').innerHTML =
      parts.map(([label, ms]) => `<div class="latency-row"><span>${esc(label)}</span>
        <span class="latency-bar" aria-hidden="true"><i style="width:${Math.min(100, Math.round(ms / 5))}%"></i></span>
        <span class="latency-ms">${ms} ms</span></div>`).join('')
      + `<div class="latency-total" style="color:#fff"><span>Simulated total</span>
         <span>${total} ms <span class="pill ${withinTarget ? 'ok' : 'bad'}">${withinTarget ? 'Within 1s target' : 'Over 1s target'}</span></span></div>`
      + `<p class="small-text" style="color:rgba(255,255,255,.75)">Simulated preview — not live telemetry.</p>`;
  };
  const ask = (question) => {
    const q = question.trim();
    if (!q || liveState.status !== 'live') return;
    addBubble('client', 'Client', q);
    setActivity('thinking');
    const started = performance.now();
    const answer = answerQuestion(q);
    const localAnswerMs = Math.max(1, Math.round(performance.now() - started));
    const simulatedLatency = simulatePreviewLatency();
    const answerGeneration = generation;
    const answerTimer = trackTimeout(() => {
      pendingAnswerTimers.delete(answerTimer);
      if (answerGeneration !== generation || liveState.status !== 'live' || !root.isConnected) return;
      /* Thinking until the answer lands, then speaking. */
      speak(Math.min(4200, 1400 + answer.text.length * 9));
      addBubble('twin', `${displayName()} · Disclosed AI · ${answer.source}`, answer.text);
      showSimulatedLatency(simulatedLatency);
      liveState.log.push({ q, a: answer.text, source: answer.source, simulatedLatencyMs: simulatedLatency.total, localAnswerMs, at: nowISO() });
    }, 450);
    pendingAnswerTimers.add(answerTimer);
  };

  meetingSelect.addEventListener('change', () => {
    liveState.meetingId = meetingSelect.value;
    showParticipants();
  });
  startBtn.addEventListener('click', () => {
    if (emergencyStopLatch()) { say('Emergency stop is latched — clear it before starting'); showEmergencyBanner(); return; }
    if (!consentActive()) { say('Complete consent before starting a session'); location.hash = '#/onboarding'; return; }
    const summary = TwinLive.participantSummary(
      linkedMeeting() && linkedMeeting().participants);
    if (summary.anyDeclined) {
      say('A participant declined consent — the twin must not join this meeting');
      return;
    }
    if (summary.pending > 0 && !confirm(
      `${summary.pending} participant(s) have not given consent yet. `
      + 'This is a simulated preview only — continue rehearsing?')) return;
    stopSessionTimers();
    liveState = { status: 'live', activity: 'listening', meetingId: meetingSelect.value, log: [] };
    seconds = 0; timerEl.textContent = '00:00';
    showUsage();
    sessionTimer = trackInterval(tick, 1000);
    setStatus('live', 'Preview running — disclosure on screen');
    const intro = SCRIPT_TEMPLATES[0].body;
    addBubble('twin', `${displayName()} · Disclosed AI · Introduction`, intro);
    liveState.log.push({ q: '(session start)', a: intro, source: 'Introduction', at: nowISO() });
    speak(3200);
    askInput.focus();
  });
  pauseBtn.addEventListener('click', () => {
    if (liveState.status === 'live') {
      haltLocally();
      setStatus('paused', 'Paused — disclosure stays on screen');
    } else if (liveState.status === 'paused') {
      sessionTimer = trackInterval(tick, 1000);
      setStatus('live', 'Preview running — disclosure on screen');
    }
  });
  takeoverBtn.addEventListener('click', async () => {
    if (!['live', 'paused', 'takeover'].includes(liveState.status)) return;
    /* Local pause first, immediately — never wait on the network. */
    haltLocally();
    setStatus('takeover', 'Human takeover — twin paused, disclosure stays on screen');
    showAck('takeover', 'sending', 'sending to backend…');
    const ack = await sendControl('takeover');
    showAck('takeover', ack.acknowledged ? 'acknowledged' : 'unacknowledged', ack.detail);
    say(ack.localOnly
      ? 'Human takeover — local preview paused (no backend session; external meetings need the agent data channel / OBS bridge)'
      : ack.acknowledged
        ? `Human takeover — ${ack.detail}`
        : `Human takeover — preview paused, but ${ack.detail}. Retry takeover or use the agent data channel / OBS bridge.`);
  });
  resumeBtn.addEventListener('click', async () => {
    if (liveState.status !== 'takeover') return;
    if (emergencyStopLatch()) { say('Emergency stop is latched — clear it before resuming'); return; }
    showAck('resume', 'sending', 'sending to backend…');
    const ack = await sendControl('resume');
    /* Fail closed: with a backend session, the twin resumes locally only
       after the backend acknowledges. Local-only preview may resume. */
    if (!ack.acknowledged && !ack.localOnly) {
      showAck('resume', 'unacknowledged', ack.detail);
      say(`Resume not acknowledged — twin stays paused. ${ack.detail}`);
      return;
    }
    showAck('resume', ack.acknowledged ? 'acknowledged' : 'local', ack.detail);
    sessionTimer = trackInterval(tick, 1000);
    setStatus('live', 'Preview running — disclosure on screen');
    say(ack.localOnly ? 'Twin resumed (local preview)' : `Twin resumed — ${ack.detail}`);
  });
  emergencyBtn.addEventListener('click', async () => {
    if (liveState.status === 'stopped') return;
    /* Latch first, locally and persistently — never wait on the network. */
    setEmergencyStopLatch(backendState.sessionId);
    haltLocally();
    setStatus('stopped', 'Emergency stop — twin stopped, disclosure stays on screen');
    showEmergencyBanner();
    showAck('emergency_stop', 'sending', 'latched in this browser; sending to backend…');
    const ack = await sendControl('emergency_stop');
    showAck('emergency_stop', ack.acknowledged ? 'acknowledged' : 'unacknowledged',
      `latched in this browser; ${ack.detail}`);
    say(ack.acknowledged
      ? `Emergency stop — ${ack.detail}`
      : `Emergency stop latched locally — ${ack.detail}. Stop the agent / OBS bridge directly too.`);
  });
  endBtn.addEventListener('click', () => {
    stopSessionTimers();
    root.classList.remove('speaking');
    const qa = liveState.log.filter((entry) => entry.q !== '(session start)');
    if (qa.length) {
      const list = notes();
      const title = meetingTitle(liveState.meetingId);
      qa.forEach((entry) => {
        list.push({
          id: uid(),
          type: entry.source === 'Follow-up' ? 'question' : 'note',
          title: (title ? title + ' — ' : '') + entry.q.slice(0, 90),
          body: `Client asked: ${entry.q}\n\nTwin answered (${entry.source}): ${entry.a}`,
          meetingId: liveState.meetingId || '',
          done: false,
          createdAt: nowISO()
        });
      });
      store.set('notes', list);
    }
    const sessions = store.get('sessions', []);
    sessions.push({ id: uid(), meetingId: liveState.meetingId, seconds, exchanges: qa.length, endedAt: nowISO() });
    store.set('sessions', sessions);
    liveState = { status: 'idle', activity: 'listening', meetingId: meetingSelect.value, log: [] };
    seconds = 0;
    showUsage();
    setStatus('idle', 'Preview ended — notes saved');
    say(qa.length ? `${qa.length} exchange${qa.length === 1 ? '' : 's'} saved to Notes` : 'Preview ended');
  });
  askForm.addEventListener('submit', (event) => {
    event.preventDefault();
    ask(askInput.value);
    askInput.value = '';
  });
  root.querySelectorAll('[data-quick]').forEach((btn) => btn.addEventListener('click', () => {
    if (liveState.status !== 'live') { say('Start the preview first'); return; }
    ask(btn.dataset.quick);
  }));
  showEmergencyBanner();
  showParticipants();
  showUsage();
  if (emergencyStopLatch()) {
    setStatus('stopped', 'Emergency stop latched — twin stopped');
    if (!backendState.control.action) {
      showAck('emergency_stop', 'latched', 'latched in this browser from an earlier stop');
    }
  } else {
    setStatus('idle', 'Not started');
  }
}

/* ================= Notes / requirements ================= */
const noteFilter = { search: '', type: 'all' };
let editingNoteId = '';

function notesMarkdown(list) {
  const lines = ['# Viswatra AI Twin — Meeting notes', '', `Exported ${fmtDate(nowISO())}`, ''];
  NOTE_TYPES.forEach(({ id, label }) => {
    const group = list.filter((n) => n.type === id);
    if (!group.length) return;
    lines.push(`## ${label}s`, '');
    group.forEach((n) => {
      const meeting = meetingTitle(n.meetingId);
      lines.push(`### ${n.done ? '[x] ' : ''}${n.title || 'Untitled'}`);
      if (meeting) lines.push(`- Meeting: ${meeting}`);
      lines.push(`- Captured: ${fmtDate(n.createdAt)}`, '', n.body || '', '');
    });
  });
  if (list.length === 0) lines.push('No notes yet.', '');
  return lines.join('\n');
}

/* Competitor-wiring exports (studio mirror of
   agent/src/meeting_toolkit.py): the formats rivals paywall, with the
   same columns, formula-injection guard and sensitive-number
   redaction. Studio notes carry no owner/due date, so those stay
   explicit ("unassigned" / blank) instead of being invented; that is
   also why no .ics export is offered here — a calendar file needs a
   real due date, and reminder_schedule() flags undated items for
   review rather than guessing one. */
function redactExportText(value) {
  return String(value || '').trim()
    .replace(/\b(?:\d[ -]?){12,19}\b/g, '[redacted]')
    .replace(/\b(password|api[_-]?key|secret|token)(\s*[:=]\s*)\S+/gi,
      (match, label, sep) => label + sep + '[redacted]');
}
function csvCell(value) {
  let text = redactExportText(value);
  if (/^[=+\-@\t\r]/.test(text)) text = "'" + text;
  return /[",\n\r]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
}
function actionItemsCsv(list) {
  const rows = [['task', 'owner', 'due', 'status']];
  list.filter((n) => n.type === 'action').forEach((n) => {
    rows.push([n.title || 'Untitled', 'unassigned', '',
      n.done ? 'done' : 'open']);
  });
  return rows.map((row) => row.map(csvCell).join(',')).join('\n') + '\n';
}
function summaryText(list) {
  const lines = ['Meeting summary', '',
    'AI disclosure given: yes — captured by a disclosed AI representative, not a human.',
    'Owner review required before sharing or acting on this summary.'];
  const section = (title, items, render) => {
    lines.push('', title);
    if (items.length) items.forEach((n) => lines.push(render(n)));
    else lines.push('- None captured');
  };
  section('Requirements', list.filter((n) => n.type === 'requirement'),
    (n) => `- ${redactExportText(n.title)}`);
  section('Action items', list.filter((n) => n.type === 'action'),
    (n) => `- [${n.done ? 'x' : ' '}] ${redactExportText(n.title)} (owner: unassigned, no due date)`);
  section('Open questions', list.filter((n) => n.type === 'question'),
    (n) => `- ${redactExportText(n.title)}`);
  section('Notes', list.filter((n) => n.type === 'note'),
    (n) => `- ${redactExportText(n.title)}`);
  return lines.join('\n') + '\n';
}

function viewNotes() {
  const ms = meetings();
  const editing = notes().find((n) => n.id === editingNoteId) || null;
  return `
  <p class="eyebrow">Notes</p>
  <h2>Notes, requirements &amp; plan</h2>
  <p class="lead">Everything your twin captures — requirements, decisions, action items and open
  questions — ready to export as a clear follow-up plan.</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  <section class="split wide-left">
    <div>
      <div class="toolbar" style="margin-top:0">
        <div class="grow">
          <label for="note-search">Search notes</label>
          <input id="note-search" type="search" placeholder="Search title or text…" value="${esc(noteFilter.search)}">
        </div>
        <div>
          <label for="note-type-filter">Type</label>
          <select id="note-type-filter">
            <option value="all" ${noteFilter.type === 'all' ? 'selected' : ''}>All types</option>
            ${NOTE_TYPES.map((t) => `<option value="${t.id}" ${noteFilter.type === t.id ? 'selected' : ''}>${t.label}</option>`).join('')}
          </select>
        </div>
        <button class="btn ghost" type="button" id="export-notes">Export .md</button>
      </div>
      <div class="panel" id="requirement-os">
        <h3>Client Requirement OS</h3>
        <p class="mut">Structured brief from captured notes: scope, budget, timeline,
        decision-maker, objections, approvals, next actions, confidence and
        human-review flags. Owner reviews before any proposal.</p>
        <div class="form-actions">
          <button class="btn" type="button" id="gen-brief">Generate brief</button>
          <button class="btn ghost" type="button" id="export-brief">Brief .md</button>
          <button class="btn ghost" type="button" id="export-crm">CRM JSON</button>
          <button class="btn ghost" type="button" id="export-actions-csv">Action items .csv</button>
          <button class="btn ghost" type="button" id="export-summary-txt">Summary .txt</button>
        </div>
        <div class="readonly-box" id="brief-preview" aria-live="polite">Generate a brief from your notes.</div>
      </div>
      <div id="note-list"></div>
    </div>
    <form class="panel" id="note-form">
      <h3>${editing ? 'Edit item' : 'Add item'}</h3>
      <label for="n-type">Type</label>
      <select id="n-type" name="type">
        ${NOTE_TYPES.map((t) => `<option value="${t.id}" ${editing && editing.type === t.id ? 'selected' : ''}>${t.label}</option>`).join('')}
      </select>
      <label for="n-title">Title</label>
      <input id="n-title" name="title" required placeholder="e.g. Website must accept online bookings"
        value="${esc(editing ? editing.title : '')}" autocomplete="off">
      <label for="n-body">Details</label>
      <textarea id="n-body" name="body" placeholder="What was asked, decided or promised — in the client's words where possible.">${esc(editing ? editing.body : '')}</textarea>
      <label for="n-meeting">Linked meeting</label>
      <select id="n-meeting" name="meetingId">
        <option value="">No linked meeting</option>
        ${ms.map((m) => `<option value="${esc(m.id)}" ${editing && editing.meetingId === m.id ? 'selected' : ''}>${esc(m.client || 'Client meeting')} · ${esc(m.platform || '')}</option>`).join('')}
      </select>
      ${storageNotice()}
      <div class="form-actions">
        <button class="btn" type="submit">${editing ? 'Save changes' : 'Add to notes'}</button>
        ${editing ? '<button class="btn ghost" type="button" id="cancel-edit">Cancel</button>' : ''}
      </div>
    </form>
  </section>`;
}

function renderNoteList() {
  const holder = document.querySelector('#note-list');
  if (!holder) return;
  const term = noteFilter.search.trim().toLowerCase();
  const list = [...notes()]
    .sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)))
    .filter((n) => noteFilter.type === 'all' || n.type === noteFilter.type)
    .filter((n) => !term || `${n.title} ${n.body}`.toLowerCase().includes(term));
  holder.innerHTML = list.length ? `<div class="item-list">${list.map((n) => `
    <article class="item">
      <div class="item-head">
        <h3 class="${n.done ? 'done-text' : ''}">${esc(n.title || 'Untitled')}</h3>
        <span class="pill ${n.type === 'requirement' ? 'gold' : n.type === 'action' ? 'navy' : ''}">${esc(noteTypeLabel(n.type))}</span>
      </div>
      ${n.body ? `<p>${nl2br(n.body)}</p>` : ''}
      <p class="small-text">${meetingTitle(n.meetingId) ? esc(meetingTitle(n.meetingId)) + ' · ' : ''}${esc(fmtDate(n.createdAt))}</p>
      <div class="item-actions">
        ${n.type === 'action' ? `<button class="btn small ghost" type="button" data-toggle-note="${esc(n.id)}">${n.done ? 'Reopen' : 'Mark done'}</button>` : ''}
        <button class="btn small ghost" type="button" data-edit-note="${esc(n.id)}">Edit</button>
        <button class="link-btn danger" type="button" data-delete-note="${esc(n.id)}">Delete</button>
      </div>
    </article>`).join('')}</div>`
  : `<div class="empty"><b>No notes match</b>Add an item, or clear the search and filter.</div>`;

  holder.querySelectorAll('[data-toggle-note]').forEach((btn) => btn.addEventListener('click', () => {
    const list2 = notes().map((n) => n.id === btn.dataset.toggleNote ? { ...n, done: !n.done } : n);
    store.set('notes', list2);
    renderNoteList();
  }));
  holder.querySelectorAll('[data-edit-note]').forEach((btn) => btn.addEventListener('click', () => {
    editingNoteId = btn.dataset.editNote;
    render();
    document.querySelector('#n-title')?.focus();
  }));
  holder.querySelectorAll('[data-delete-note]').forEach((btn) => btn.addEventListener('click', () => {
    if (!confirm('Delete this item?')) return;
    store.set('notes', notes().filter((n) => n.id !== btn.dataset.deleteNote));
    if (editingNoteId === btn.dataset.deleteNote) editingNoteId = '';
    say('Item deleted');
    render();
  }));
}

function bindNotes() {
  renderNoteList();
  const search = document.querySelector('#note-search');
  const typeFilter = document.querySelector('#note-type-filter');
  search?.addEventListener('input', () => { noteFilter.search = search.value; renderNoteList(); });
  typeFilter?.addEventListener('change', () => { noteFilter.type = typeFilter.value; renderNoteList(); });
  document.querySelector('#export-notes')?.addEventListener('click', () => {
    download('viswatra-ai-twin-notes.md', notesMarkdown(notes()), 'text/markdown;charset=utf-8');
    say('Notes exported');
  });
  document.querySelector('#gen-brief')?.addEventListener('click', () => {
    document.querySelector('#brief-preview').textContent = briefMarkdown(requirementBrief(notes()));
    say('Requirement brief generated');
  });
  document.querySelector('#export-brief')?.addEventListener('click', () => {
    download('client-requirement-brief.md', briefMarkdown(requirementBrief(notes())), 'text/markdown;charset=utf-8');
    say('Brief exported');
  });
  document.querySelector('#export-crm')?.addEventListener('click', () => {
    const b = requirementBrief(notes());
    download('client-crm-export.json', JSON.stringify({
      schema: 'ai-twin.crm-export/v1', brief: b,
      tasks: [...b.nextActions.map((t) => ({ task: t, owner: 'team' })),
              ...b.flags.map((f) => ({ task: `Review: ${f}`, owner: 'owner' }))],
      disclosure: 'Captured by disclosed AI representative; owner review required.'
    }, null, 2), 'application/json;charset=utf-8');
    say('CRM export downloaded');
  });
  document.querySelector('#export-actions-csv')?.addEventListener('click', () => {
    download('ai-twin-action-items.csv', actionItemsCsv(notes()), 'text/csv;charset=utf-8');
    say('Action items CSV exported — owners/dates are not captured in studio notes yet');
  });
  document.querySelector('#export-summary-txt')?.addEventListener('click', () => {
    download('ai-twin-meeting-summary.txt', summaryText(notes()), 'text/plain;charset=utf-8');
    say('Plain-text summary exported');
  });
  document.querySelector('#cancel-edit')?.addEventListener('click', () => { editingNoteId = ''; render(); });
  document.querySelector('#note-form')?.addEventListener('submit', (event) => {
    event.preventDefault();
    const form = event.target;
    const data = {
      type: form.querySelector('#n-type').value,
      title: form.querySelector('#n-title').value.trim(),
      body: form.querySelector('#n-body').value.trim(),
      meetingId: form.querySelector('#n-meeting').value
    };
    if (!data.title) { say('Add a title first'); return; }
    let list = notes();
    if (editingNoteId) {
      list = list.map((n) => n.id === editingNoteId ? { ...n, ...data } : n);
      editingNoteId = '';
      say('Item updated');
    } else {
      list.push({ id: uid(), ...data, done: false, createdAt: nowISO() });
      say('Added to notes');
    }
    store.set('notes', list);
    render();
  });
}

/* ================= Script editor ================= */
function viewScript() {
  const script = store.get('script', '');
  return `
  <p class="eyebrow">Script</p>
  <h2>Exactly what your twin may say</h2>
  <p class="lead">Write and approve the words in advance. Start from a professional template,
  edit freely, and nothing is spoken or rendered without your approval.</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  ${consentNotice()}
  <section class="split wide-left">
    <div class="panel">
      <label for="script-text">Approved script</label>
      <textarea id="script-text" class="tall" placeholder="Hello, I am a disclosed AI representative speaking from an approved script…">${esc(script)}</textarea>
      <p class="small-text" id="script-count" aria-live="polite"></p>
      ${storageNotice()}
      <div class="form-actions">
        <button class="btn" type="button" id="save-script">Save script</button>
        <button class="btn ghost" type="button" id="copy-script">Copy</button>
        <a class="btn gold" href="#/render">Preview render</a>
      </div>
    </div>
    <div>
      <h3>Professional templates</h3>
      <p class="mut">Insert replaces the editor; Append adds to the end. Edit before saving.</p>
      <div class="item-list">
        ${SCRIPT_TEMPLATES.map((t) => `
        <article class="item">
          <h3>${esc(t.title)}</h3>
          <p>${esc(t.body.slice(0, 190))}…</p>
          <div class="item-actions">
            <button class="btn small" type="button" data-template-insert="${esc(t.id)}">Insert</button>
            <button class="btn small ghost" type="button" data-template-append="${esc(t.id)}">Append</button>
          </div>
        </article>`).join('')}
      </div>
    </div>
  </section>`;
}

function bindScript() {
  const textarea = document.querySelector('#script-text');
  if (!textarea) return;
  const count = document.querySelector('#script-count');
  const refresh = () => {
    const words = textarea.value.trim() ? textarea.value.trim().split(/\s+/).length : 0;
    const seconds = Math.round(words / 2.5);
    count.textContent = `${textarea.value.length} characters · ${words} words · about ${seconds < 60 ? seconds + ' seconds' : Math.floor(seconds / 60) + ' min ' + (seconds % 60) + ' sec'} spoken`;
  };
  textarea.addEventListener('input', refresh);
  refresh();
  document.querySelector('#save-script').addEventListener('click', () => {
    store.set('script', textarea.value);
    say('Script saved');
  });
  document.querySelector('#copy-script').addEventListener('click', () =>
    copyText(textarea.value, 'Script copied'));
  const apply = (id, mode) => {
    const template = SCRIPT_TEMPLATES.find((t) => t.id === id);
    if (!template) return;
    textarea.value = mode === 'append' && textarea.value.trim()
      ? textarea.value.replace(/\s+$/, '') + '\n\n' + template.body
      : template.body;
    refresh();
    textarea.focus();
    say(`${template.title} ${mode === 'append' ? 'appended' : 'inserted'} — review, then save`);
  };
  document.querySelectorAll('[data-template-insert]').forEach((btn) =>
    btn.addEventListener('click', () => apply(btn.dataset.templateInsert, 'insert')));
  document.querySelectorAll('[data-template-append]').forEach((btn) =>
    btn.addEventListener('click', () => apply(btn.dataset.templateAppend, 'append')));
}

/* ================= Knowledge base ================= */
let editingKbId = '';

function viewKnowledge() {
  const kb = knowledge();
  const editing = kb.find((item) => item.id === editingKbId) || null;
  return `
  <p class="eyebrow">Knowledge</p>
  <h2>Approved answers only</h2>
  <p class="lead">Your twin answers client questions from this list. Anything not covered here is
  saved as an open question for follow-up — never guessed, and pricing is never shared in meetings.</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  <section class="split wide-left">
    <div>
      <h3>Answers (${kb.length})</h3>
      <div style="height:14px"></div>
      ${kb.length ? `<div class="item-list">${kb.map((item) => `
        <article class="item">
          <h3>${esc(item.q)}</h3>
          <p>${nl2br(item.a)}</p>
          ${item.tags ? `<p class="small-text">Keywords: ${esc(item.tags)}</p>` : ''}
          <div class="item-actions">
            <button class="btn small ghost" type="button" data-edit-kb="${esc(item.id)}">Edit</button>
            <button class="link-btn danger" type="button" data-delete-kb="${esc(item.id)}">Delete</button>
          </div>
        </article>`).join('')}</div>`
      : `<div class="empty"><b>No answers yet</b>Add your first approved answer, or restore the starter set from Settings import.</div>`}
    </div>
    <form class="panel" id="kb-form">
      <h3>${editing ? 'Edit answer' : 'Add answer'}</h3>
      <label for="k-q">Client question</label>
      <input id="k-q" required placeholder="e.g. Do you work with small businesses?"
        value="${esc(editing ? editing.q : '')}" autocomplete="off">
      <label for="k-a">Approved answer</label>
      <textarea id="k-a" required placeholder="Write the exact answer your twin may give.">${esc(editing ? editing.a : '')}</textarea>
      <label for="k-tags">Keywords</label>
      <input id="k-tags" placeholder="small business startup local shop" value="${esc(editing ? editing.tags || '' : '')}" autocomplete="off">
      <p class="hint">Keywords help match differently-worded questions.</p>
      ${storageNotice()}
      <div class="form-actions">
        <button class="btn" type="submit">${editing ? 'Save changes' : 'Add answer'}</button>
        ${editing ? '<button class="btn ghost" type="button" id="cancel-kb-edit">Cancel</button>' : ''}
      </div>
    </form>
  </section>`;
}

function bindKnowledge() {
  document.querySelectorAll('[data-edit-kb]').forEach((btn) => btn.addEventListener('click', () => {
    editingKbId = btn.dataset.editKb;
    render();
    document.querySelector('#k-q')?.focus();
  }));
  document.querySelectorAll('[data-delete-kb]').forEach((btn) => btn.addEventListener('click', () => {
    if (!confirm('Delete this approved answer?')) return;
    store.set('kb', knowledge().filter((item) => item.id !== btn.dataset.deleteKb));
    if (editingKbId === btn.dataset.deleteKb) editingKbId = '';
    say('Answer deleted');
    render();
  }));
  document.querySelector('#cancel-kb-edit')?.addEventListener('click', () => { editingKbId = ''; render(); });
  document.querySelector('#kb-form')?.addEventListener('submit', (event) => {
    event.preventDefault();
    const data = {
      q: document.querySelector('#k-q').value.trim(),
      a: document.querySelector('#k-a').value.trim(),
      tags: document.querySelector('#k-tags').value.trim()
    };
    if (!data.q || !data.a) { say('Add both the question and the approved answer'); return; }
    let kb = knowledge();
    if (editingKbId) {
      kb = kb.map((item) => item.id === editingKbId ? { ...item, ...data } : item);
      editingKbId = '';
      say('Answer updated');
    } else {
      kb.push({ id: uid(), ...data });
      say('Answer added');
    }
    store.set('kb', kb);
    render();
  });
}

/* ================= Render preview ================= */

function viewRender() {
  const script = store.get('script', '');
  const jobs = [...renders()].sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)));
  return `
  <p class="eyebrow">Render preview</p>
  <h2>Render preview</h2>
  <p class="lead">Preview how an approved script will be presented as a labelled studio video.
  Preview only — no video is rendered yet, and nothing leaves this browser.</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  ${consentNotice()}
  <section class="panel">
    <h3>New preview job</h3>
    <p class="mut">Script: ${script.length} characters${script.trim() ? '' : ' — write a script first'}.
    The preview checks presentation and disclosure placement only.</p>
    <p><span class="pill gold">Preview only — no video is rendered yet</span></p>
    <div class="progress" role="progressbar" aria-label="Preview progress" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" id="render-progress">
      <i id="render-bar" style="width:0%"></i>
    </div>
    <p id="render-status" aria-live="polite">Ready to preview.</p>
    <div class="form-actions">
      <button class="btn" type="button" id="start-render" ${script.trim() ? '' : 'disabled'}>Create preview job</button>
      <button class="btn ghost" type="button" id="cancel-render" disabled>Cancel</button>
      <a class="btn ghost" href="#/script">Edit script</a>
    </div>
  </section>
  <section class="section" style="margin-top:40px">
    <div class="item-head"><h3>Preview history (${jobs.length})</h3>
      ${jobs.length ? '<button class="link-btn danger" type="button" id="clear-renders">Clear history</button>' : ''}</div>
    <div style="height:14px"></div>
    ${jobs.length ? `<div class="item-list">${jobs.map((job) => `
      <article class="item">
        <div class="item-head"><h3>${esc(job.title || 'Studio render preview')}</h3>
        <span class="pill ${job.status === 'cancelled' ? 'bad' : 'ok'}">${job.status === 'cancelled' ? 'Cancelled' : 'Preview complete · No video rendered'}</span></div>
        <p>Preview only — no video was rendered for this job.</p>
        <p class="small-text">${esc(fmtDate(job.createdAt))} · ${Number(job.chars) || 0} characters · Disclosure label previewed</p>
        <div class="item-actions">
          <button class="link-btn danger" type="button" data-delete-render="${esc(job.id)}">Delete</button>
        </div>
      </article>`).join('')}</div>`
    : `<div class="empty"><b>No previews yet</b>Approve a script, then create your first preview job.</div>`}
  </section>`;
}

function bindRender() {
  const startBtn = document.querySelector('#start-render');
  const cancelBtn = document.querySelector('#cancel-render');
  const bar = document.querySelector('#render-bar');
  const progress = document.querySelector('#render-progress');
  const status = document.querySelector('#render-status');
  if (!startBtn) return;
  let job = null;
  let previewTimer = null;
  const finish = (state) => {
    clearTrackedTimer(previewTimer);
    previewTimer = null;
    if (job) {
      const list = renders();
      list.push({ ...job, status: state });
      store.set('renders', list);
      job = null;
    }
    render();
    say(state === 'preview-complete' ? 'Preview complete — no video was rendered' : 'Preview cancelled');
  };
  startBtn.addEventListener('click', () => {
    if (!consentActive()) { say('Complete consent before creating a preview'); location.hash = '#/onboarding'; return; }
    const script = store.get('script', '');
    /* Minimisation: keep only the character count, never a copy of the
       script text, in preview history. */
    job = {
      id: uid(), title: 'Studio render preview', chars: script.length,
      createdAt: nowISO()
    };
    startBtn.disabled = true;
    cancelBtn.disabled = false;
    let pct = 0;
    const stages = ['Checking approved script', 'Previewing disclosure label', 'Checking presentation', 'Finishing preview'];
    previewTimer = trackInterval(() => {
      pct += 10;
      bar.style.width = pct + '%';
      progress.setAttribute('aria-valuenow', String(pct));
      status.textContent = `${stages[Math.min(stages.length - 1, Math.floor(pct / 30))]}… ${pct}%`;
      if (pct >= 100) finish('preview-complete');
    }, 320);
  });
  cancelBtn.addEventListener('click', () => finish('cancelled'));
  document.querySelector('#clear-renders')?.addEventListener('click', () => {
    if (!confirm('Clear all preview history?')) return;
    store.set('renders', []);
    render();
  });
  document.querySelectorAll('[data-delete-render]').forEach((btn) => btn.addEventListener('click', () => {
    store.set('renders', renders().filter((j) => j.id !== btn.dataset.deleteRender));
    render();
  }));
}

/* ================= Settings ================= */
/* EXPORT_KEYS and validateImportData live in assets/import-validate.js,
   loaded before this file. */
function exportData() {
  const data = {};
  EXPORT_KEYS.forEach((key) => { if (store.has(key)) data[key] = store.get(key, null); });
  return { app: 'viswatra-ai-twin', version: 1, exportedAt: nowISO(), data };
}

/* Replace stored data in one step. A snapshot is taken first; if any
   write fails, the previous data is restored before returning false. */
function applyImportedData(data) {
  const snapshot = {};
  Object.keys(localStorage).filter((k) => k.startsWith('twin-'))
    .forEach((k) => { snapshot[k] = localStorage.getItem(k); });
  const latch = snapshot['twin-emergencyStop'];
  try {
    Object.keys(snapshot).forEach((k) => localStorage.removeItem(k));
    Object.entries(data).forEach(([key, value]) =>
      localStorage.setItem('twin-' + key, JSON.stringify(value)));
    if (latch) localStorage.setItem('twin-emergencyStop', latch);
  } catch {
    Object.keys(localStorage).filter((k) => k.startsWith('twin-'))
      .forEach((k) => localStorage.removeItem(k));
    Object.entries(snapshot).forEach(([k, v]) => {
      try { localStorage.setItem(k, v); } catch { /* keep restoring the rest */ }
    });
    return false;
  }
  return true;
}

function clearAllLocalData() {
  try {
    Object.keys(localStorage).filter((k) => k.startsWith('twin-'))
      .forEach((k) => localStorage.removeItem(k));
  } catch { warnStorageFailure(); }
  /* Backend URL/session are session-only and tokens memory-only, but
     clearing everything must forget all of them too. */
  sessionSet(BACKEND_URL_KEY, '');
  sessionSet(LEGACY_BACKEND_TOKEN_KEY, '');
  sessionSet(BACKEND_SESSION_KEY, '');
  clearTokenState();
  backendState.connected = false;
  backendState.health = null;
  backendState.metrics = null;
  backendState.sessionId = '';
  backendState.consentSubject = '';
  backendState.lastError = '';
  backendState.message = '';
  backendState.control = { action: '', ack: 'idle', detail: '' };
  /* Empty markers only, so starter answers do not reappear after a clear. */
  store.set('kb', []);
  store.set('consent', false);
  editingNoteId = ''; editingKbId = '';
  liveState = { status: 'idle', activity: 'listening', meetingId: '', log: [] };
}

function viewSettings() {
  const p = profile();
  const consentAt = store.get('consentAt', '');
  const backend = backendConfig();
  return `
  <p class="eyebrow">Settings</p>
  <h2>Settings, provenance &amp; control</h2>
  <p class="lead">Your data stays in this browser unless you connect a backend below and press
  sync. Export it, import it on another device, or revoke consent and delete everything at any time.</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  <section class="grid">
    <article class="card">
      <h3>Consent</h3>
      <p>${consentActive()
        ? `Active for ${esc(displayName())}${p.role ? ' · ' + esc(p.role) : ''}${consentAt ? ' since ' + esc(fmtDate(consentAt)) : ''}. Languages: ${esc((p.languages || ['English']).join(', '))}.`
        : 'Not saved yet. Your twin cannot attend meetings without consent.'}</p>
      <div class="item-actions">
        <a class="btn small ghost" href="#/onboarding">${consentActive() ? 'Update consent' : 'Complete consent'}</a>
      </div>
    </article>
    <article class="card">
      <h3>Provenance</h3>
      <p>Every meeting preview and render preview carries persistent on-screen disclosure, with
      C2PA-ready provenance metadata when video rendering is connected.</p>
      <span class="pill gold">Persistent on-screen</span>
    </article>
    <article class="card">
      <h3>Blocked uses</h3>
      <p>Impersonation, job interviews, undisclosed calls, and third-party likeness without
      consent are blocked by policy — in the product, not just in writing.</p>
      <span class="pill navy">Always blocked</span>
    </article>
  </section>

  <section class="split section" style="margin-top:36px">
    <div class="panel">
      <h3>Your data</h3>
      <p class="mut">Meetings: ${meetings().length} · Notes: ${notes().length} ·
      Knowledge answers: ${knowledge().length} · Render previews: ${renders().length}</p>
      <div class="privacy-warning" role="note">
        <strong>Stored unencrypted in this browser.</strong>
        <p>Meetings, notes, scripts and knowledge are saved in this browser's local storage
        without encryption. Anyone who can use this browser profile or device could read them,
        and an exported JSON file is also unencrypted — store it somewhere safe. Never enter
        passwords, API keys, payment details or other secrets here.</p>
      </div>
      <div class="form-actions">
        <button class="btn" type="button" id="export-data">Export JSON</button>
        <label class="btn ghost" for="import-data" style="margin:0;cursor:pointer">Import JSON</label>
        <input id="import-data" type="file" accept="application/json,.json" class="skip" aria-label="Import JSON file">
        <button class="btn ghost" type="button" id="export-notes-settings">Export notes .md</button>
        <button class="btn danger" type="button" id="clear-local-data">Clear all local data</button>
      </div>
      <p class="hint">Import is checked before anything changes: only a valid AI Twin export is
      accepted, and current data is replaced only after the whole file passes. Clearing removes
      everything stored in this browser and cannot be undone.</p>
    </div>
    <div class="panel">
      <h3>Revoke &amp; delete</h3>
      <p class="mut">Revoking consent stops your twin immediately and deletes profile, meetings,
      notes, script, knowledge and render previews stored in this browser. This cannot be undone.</p>
      <div class="form-actions">
        <button class="btn danger" type="button" id="revoke">Revoke consent &amp; delete all data</button>
      </div>
    </div>
  </section>

  <section class="panel section" style="margin-top:36px" aria-labelledby="backend-title">
    <h3 id="backend-title">Backend connection</h3>
    <p class="mut">Optional. Connect the AI Twin backend to sync notes and knowledge and to
    create backend sessions. The URL is kept in this tab's session storage only and the
    token only in this page's memory — never in local or session storage, never in the
    JSON export, and forgotten on reload, when the tab closes, or when you clear all data.
    After a reload you will need to paste the token again; that is deliberate, so no
    script can read it back out of browser storage. Without a tested connection this studio is a local preview only.
    The backend must allow this site's origin (CORS) or be served from the same origin.</p>
    <p><span class="pill ${backendState.connected ? 'ok' : 'gold'}" id="backend-pill">${backendState.connected ? 'Connected' : 'Not connected — local preview'}</span>
    ${backendState.sessionId ? `<span class="pill navy">Backend session ${esc(backendState.sessionId.slice(0, 8))}…</span>` : ''}</p>
    <div class="field-row">
      <div>
        <label for="backend-url">Backend URL</label>
        <input id="backend-url" type="url" inputmode="url" autocomplete="off"
          placeholder="https://backend.example.com" value="${esc(backend.url)}">
      </div>
      <div>
        <label for="backend-token">Backend token</label>
        <input id="backend-token" type="password" autocomplete="off"
          placeholder="${backend.token ? 'Entered for this page — leave blank to keep' : 'Paste the backend token'}">
        <p class="hint">Memory only — never stored in the browser, never exported, forgotten on reload.</p>
      </div>
    </div>
    <label for="backend-consent-subject">Consent subject ID (required to create a backend session)</label>
    <input id="backend-consent-subject" autocomplete="off"
      placeholder="e.g. client-123 — who consented to this twin session"
      value="${esc(backendState.consentSubject)}">
    <p class="hint">Sent as consent_subject when recording consent and creating the session. Not stored.</p>
    <div class="form-actions">
      <button class="btn" type="button" id="backend-test">Test connection</button>
      <button class="btn ghost" type="button" id="backend-sync">Sync notes + knowledge</button>
      <button class="btn ghost" type="button" id="backend-create-session">Create backend session</button>
      <button class="btn ghost" type="button" id="backend-disconnect">Forget connection</button>
    </div>
    <p class="small-text" id="backend-status" aria-live="polite">${esc(backendState.message || (backendState.connected
      ? 'Connected — health and metrics verified in this page load.'
      : 'Not connected. Test the connection to verify health and metrics; until then everything stays a local preview.'))}</p>
  </section>

  <section class="panel section" style="margin-top:36px" aria-labelledby="sync-title">
    <h3 id="sync-title">Confidential data: browser storage and backend migration</h3>
    <div class="privacy-warning" role="note">
      <strong>Confidential meeting data lives unencrypted in this browser until you move it.</strong>
      <p>Meetings (including participant names/emails, invite text and meeting links), notes,
      scripts, knowledge, render previews, session history and your plan preference are stored
      in this browser's local storage. Anyone with this browser profile could read them.</p>
    </div>
    <p class="mut"><strong>What syncs today, only when you press the button:</strong>
    “Sync notes + knowledge” sends notes and knowledge answers to the backend you connected
    above. Creating a backend session records consent and the session on that backend.
    Meetings, participants, scripts and session history are <strong>not</strong> uploaded yet —
    there is no automatic or background sync, and nothing is sent anywhere without a
    connected backend and your explicit action. The backend token stays only in this
    page's memory and is never exported.</p>
    <p class="mut"><strong>Migration path when backend storage is ready:</strong>
    1) export a JSON backup from “Your data” above and store it safely;
    2) connect and test the backend, then sync notes + knowledge and check the counts match;
    3) create a backend session to confirm consent records land correctly;
    4) only after verifying, clear local data here so the browser copy is gone.
    Until step 4, treat this browser as the confidential copy: use a locked device profile,
    never enter passwords, API keys or payment details, and clear local data on shared machines.</p>
  </section>

  <section class="panel section" style="margin-top:36px" aria-labelledby="plans-title">
    <h3 id="plans-title">Plan &amp; minutes</h3>
    <p class="mut">Plans are priced by meeting minutes. Billing is not enabled yet —
    choosing a plan here only records your preference in this browser; no payment
    is taken and no card is asked for. Bot-join minutes (twin joins your client's
    meeting link) are a paid add-on, never bundled free.</p>
    <div class="grid" role="group" aria-label="Plans">
      ${[['starter', 'Starter', '250 minutes · 1 concurrent meeting'],
         ['pro', 'Pro', '750 minutes · 3 concurrent meetings'],
         ['team', 'Team', '2,000 minutes · 10 concurrent meetings']]
        .map(([id, name, detail]) => `
      <article class="card">
        <h3>${name}</h3>
        <p>${detail}</p>
        <p>Price confirmed in writing before billing starts.</p>
        <button class="btn small ${store.get('planPreference', '') === id ? '' : 'ghost'}"
          type="button" data-plan="${id}" aria-pressed="${store.get('planPreference', '') === id}">
          ${store.get('planPreference', '') === id ? 'Preferred plan' : 'Prefer ' + name}</button>
      </article>`).join('')}
    </div>
    <div class="usage-panel light" aria-label="Minutes and estimated cost">
      ${usageHtml(0)}
    </div>
    <p class="hint" id="plan-status" aria-live="polite">${store.get('planPreference', '')
      ? 'Preference saved in this browser only. We will confirm in writing before any billing starts.'
      : 'No plan preference saved yet.'}</p>
  </section>`;
}

function bindSettings() {
  /* ---- Plan preference (billing hook only; no payment) ---- */
  document.querySelectorAll('[data-plan]').forEach((button) => {
    button.addEventListener('click', () => {
      store.set('planPreference', button.getAttribute('data-plan'));
      say('Plan preference saved — billing is not enabled, no payment taken');
      render();
    });
  });
  /* ---- Backend connection ---- */
  const backendStatus = document.querySelector('#backend-status');
  const backendPill = document.querySelector('#backend-pill');
  const backendButtons = ['#backend-test', '#backend-sync', '#backend-create-session', '#backend-disconnect']
    .map((sel) => document.querySelector(sel)).filter(Boolean);
  const setBackendBusy = (busy) => backendButtons.forEach((b) => { b.disabled = busy; });
  const showBackendStatus = (message) => { backendState.message = message; if (backendStatus) backendStatus.textContent = message; };
  const refreshBackendPill = () => {
    if (!backendPill) return;
    backendPill.textContent = backendState.connected ? 'Connected' : 'Not connected — local preview';
    backendPill.className = 'pill ' + (backendState.connected ? 'ok' : 'gold');
  };
  /* Read the form: URL to sessionStorage, token to memory only. A
     blank token field keeps the token already entered for this page
     (it is never rendered back). */
  const saveBackendForm = () => {
    const urlInput = document.querySelector('#backend-url');
    const tokenInput = document.querySelector('#backend-token');
    const url = normalizeBackendUrl(urlInput ? urlInput.value : '');
    if (url === null) throw new Error('Enter a valid backend URL starting with https:// (or http:// for local testing)');
    if (!url) throw new Error('Enter the backend URL first');
    const typedToken = tokenInput ? tokenInput.value.trim() : '';
    const token = typedToken || backendToken;
    if (!token) throw new Error('Enter the backend token first');
    if (!sessionSet(BACKEND_URL_KEY, url)) {
      throw new Error('Session storage is blocked — the backend URL cannot be kept for this tab');
    }
    backendToken = token;
    sessionSet(LEGACY_BACKEND_TOKEN_KEY, '');
    if (tokenInput) tokenInput.value = '';
    return { url, token };
  };
  const summarizeMetrics = (metrics) => {
    if (!metrics || typeof metrics !== 'object') return '';
    const parts = Object.entries(metrics)
      .filter(([, v]) => typeof v === 'number' || typeof v === 'string' || typeof v === 'boolean')
      .slice(0, 8)
      .map(([k, v]) => `${k}: ${v}`);
    return parts.length ? ` Metrics — ${parts.join(' · ')}.` : '';
  };

  document.querySelector('#backend-test')?.addEventListener('click', async () => {
    setBackendBusy(true);
    try {
      saveBackendForm();
      showBackendStatus('Testing connection…');
      const health = await backendFetch('/health');
      let metrics = null;
      let metricsError = '';
      try {
        metrics = await backendFetch('/v1/metrics');
      } catch (err) { metricsError = err.message; }
      backendState.health = health;
      backendState.metrics = metrics;
      backendState.connected = Boolean(metrics);
      backendState.lastError = metricsError;
      refreshBackendPill();
      if (metrics) {
        showBackendStatus(`Connected — health ok${health && health.service ? ` (${health.service})` : ''}.${summarizeMetrics(metrics)}`);
        say('Backend connected');
      } else {
        showBackendStatus(`Backend reachable (health ok) but not fully connected — metrics check failed: ${metricsError}. Sync and sessions may still work; treat this as not connected until metrics passes.`);
        say('Backend reachable — metrics check failed');
      }
    } catch (err) {
      backendState.connected = false;
      backendState.lastError = err.message;
      refreshBackendPill();
      showBackendStatus(`Not connected — ${err.message}. This studio remains a local preview.`);
      say('Backend connection failed');
    } finally { setBackendBusy(false); }
  });

  document.querySelector('#backend-sync')?.addEventListener('click', async () => {
    setBackendBusy(true);
    try {
      saveBackendForm();
      const noteItems = notes();
      const kbItems = knowledge();
      let sent = 0;
      let failed = 0;
      let firstError = '';
      showBackendStatus(`Syncing ${noteItems.length} notes and ${kbItems.length} knowledge answers…`);
      for (const note of noteItems) {
        try {
          await backendFetch('/v1/notes', {
            method: 'POST',
            body: {
              title: String(note.title || 'Untitled').slice(0, 200),
              body: String(note.body || note.title || 'Note').slice(0, 20000)
            }
          });
          sent += 1;
        } catch (err) { failed += 1; if (!firstError) firstError = err.message; }
      }
      for (const item of kbItems) {
        try {
          await backendFetch('/v1/knowledge', {
            method: 'POST',
            body: {
              title: String(item.q || 'Question').slice(0, 200),
              body: String(item.a || item.q || 'Answer').slice(0, 20000)
                + (item.tags ? `\n\nKeywords: ${item.tags}` : '')
            }
          });
          sent += 1;
        } catch (err) { failed += 1; if (!firstError) firstError = err.message; }
      }
      if (failed === 0) {
        showBackendStatus(`Sync complete — ${sent} item${sent === 1 ? '' : 's'} sent to the backend. Local copies are kept in this browser.`);
        say('Notes and knowledge synced');
      } else {
        showBackendStatus(`Sync partial — ${sent} sent, ${failed} failed. First error: ${firstError}. Local data is unchanged.`);
        say('Sync incomplete — see Settings status');
      }
    } catch (err) {
      showBackendStatus(`Sync failed — ${err.message}. Local data is unchanged.`);
      say('Sync failed');
    } finally { setBackendBusy(false); }
  });

  document.querySelector('#backend-create-session')?.addEventListener('click', async () => {
    setBackendBusy(true);
    try {
      saveBackendForm();
      const subjectInput = document.querySelector('#backend-consent-subject');
      const consentSubject = subjectInput ? subjectInput.value.trim() : '';
      if (!consentSubject) {
        showBackendStatus('Enter the consent subject ID first — a backend session is never created without recorded consent.');
        say('Consent subject ID required');
        subjectInput?.focus();
        return;
      }
      backendState.consentSubject = consentSubject;
      showBackendStatus('Recording consent, then creating the backend session…');
      const consent = await backendFetch('/v1/consents', {
        method: 'POST',
        body: {
          subject: consentSubject,
          consent_subject: consentSubject,
          scopes: ['meeting', 'notes']
        }
      });
      const session = await backendFetch('/v1/sessions', {
        method: 'POST',
        body: {
          consent_subject: consentSubject,
          consent_id: consent.id || consent.consent_id || undefined,
          display_name: displayName(),
          purpose: 'Disclosed AI twin session from the studio'
        }
      });
      const sessionId = session.session_id || session.id || '';
      if (!sessionId) throw new Error('Backend did not return a session id');
      backendState.sessionId = sessionId;
      sessionSet(BACKEND_SESSION_KEY, sessionId);
      /* Any participant token in the response is deliberately not stored
         or shown — the agent/OBS bridge owns meeting media. */
      showBackendStatus(`Backend session created (${sessionId.slice(0, 8)}…)${session.room ? ` in room ${session.room}` : ''}. Consent recorded for ${consentSubject}. Joining an external meeting still needs the agent data channel / OBS bridge.`);
      say('Backend session created');
      render();
    } catch (err) {
      showBackendStatus(`Could not create backend session — ${err.message}. No session was started from this page.`);
      say('Backend session failed');
    } finally { setBackendBusy(false); }
  });

  document.querySelector('#backend-disconnect')?.addEventListener('click', () => {
    sessionSet(BACKEND_URL_KEY, '');
    sessionSet(LEGACY_BACKEND_TOKEN_KEY, '');
    sessionSet(BACKEND_SESSION_KEY, '');
    clearTokenState();
    backendState.connected = false;
    backendState.health = null;
    backendState.metrics = null;
    backendState.sessionId = '';
    backendState.lastError = '';
    backendState.message = '';
    say('Backend connection forgotten for this tab');
    render();
  });

  document.querySelector('#export-data')?.addEventListener('click', () => {
    download('viswatra-ai-twin-data.json', JSON.stringify(exportData(), null, 2), 'application/json');
    say('Data exported');
  });
  document.querySelector('#export-notes-settings')?.addEventListener('click', () => {
    download('viswatra-ai-twin-notes.md', notesMarkdown(notes()), 'text/markdown;charset=utf-8');
    say('Notes exported');
  });
  const importInput = document.querySelector('#import-data');
  importInput?.addEventListener('change', async () => {
    const file = importInput.files && importInput.files[0];
    if (!file) return;
    try {
      if (!/\.json$/i.test(file.name) || (file.type && !/json/i.test(file.type))) {
        say('Import failed — choose a JSON export file. Nothing was changed.'); return;
      }
      if (file.size > IMPORT_LIMITS.fileBytes) {
        say('Import failed — the file is too large. Nothing was changed.');
        return;
      }
      let parsed;
      try {
        parsed = JSON.parse(await file.text());
      } catch {
        say('Import failed — choose a valid AI Twin JSON export. Nothing was changed.');
        return;
      }
      const result = validateImportData(parsed);
      if (!result.ok) {
        say(`Import failed — ${result.reason}. Nothing was changed.`);
        return;
      }
      if (!confirm('Replace current local data with the imported file?')) return;
      if (!applyImportedData(result.data)) {
        say('Import failed — browser storage could not be updated. Your previous data was restored.');
        return;
      }
      editingNoteId = ''; editingKbId = '';
      liveState = { status: 'idle', activity: 'listening', meetingId: '', log: [] };
      say('Data imported');
      render();
    } finally {
      importInput.value = '';
    }
  });
  document.querySelector('#clear-local-data')?.addEventListener('click', () => {
    if (!confirm('Clear all AI Twin data stored in this browser? This cannot be undone.')) return;
    clearAllLocalData();
    say('All local data cleared');
    render();
  });
  document.querySelector('#revoke')?.addEventListener('click', () => {
    if (!confirm('Revoke consent and delete all AI Twin data in this browser?')) return;
    clearAllLocalData();
    say('Consent revoked and local data deleted');
    render();
  });
}

/* ================= 404 & router ================= */
function viewNotFound() {
  return `
  <p class="eyebrow">404</p>
  <h2>Page not found</h2>
  <p class="lead">This page does not exist. Your twin, meetings and notes are safe in the Studio.</p>
  <div style="height:24px"></div>
  ${previewBanner()}
  <div class="actions">
    <a class="btn" href="#/">Go to Overview</a>
    <a class="btn ghost" href="#/studio">Open Studio</a>
  </div>`;
}


/* Usage forecast (studio mirror of meeting_toolkit.forecast_usage):
   period-average burn rate projected to period end, 50/80/95%
   thresholds, no exhaustion date promised on low data. The studio
   has no daily history, so unlike the agent helper there is no
   last-7-day blend — the method line says so. */
function usageForecast(u, nowSec) {
  const included = Number(u && u.included_minutes);
  const used = Number(u && u.used_minutes);
  const start = Number(u && u.period_start);
  const end = Number(u && u.period_end);
  if (!(included > 0) || !(used >= 0) || !(end > start)) return null;
  const now = nowSec || Date.now() / 1000;
  const totalDays = (end - start) / 86400;
  const elapsedDays = Math.min(Math.max((now - start) / 86400, 0), totalDays);
  const remainingDays = totalDays - elapsedDays;
  const usedPct = Math.round(1000 * used / included) / 10;
  const burn = elapsedDays > 0 ? used / elapsedDays : 0;
  const projected = used + burn * remainingDays;
  const lowData = elapsedDays < 3 || used === 0;
  let exhaustion = null;
  if (used >= included) exhaustion = now;
  else if (!lowData && burn > 0 && remainingDays > 0) {
    const daysLeft = (included - used) / burn;
    if (daysLeft <= remainingDays) exhaustion = now + Math.ceil(daysLeft) * 86400;
  }
  const level = used >= included ? 'exhausted'
    : projected > included || usedPct >= 95 ? 'critical'
    : usedPct >= 80 ? 'warning' : usedPct >= 50 ? 'watch' : 'ok';
  return { usedPct, projected: Math.round(projected * 10) / 10,
    overage: Math.max(0, Math.round((projected - included) * 10) / 10),
    exhaustion, level, confidence: lowData ? 'low' : 'medium' };
}
function usageForecastHtml(u) {
  const f = usageForecast(u);
  if (!f) return '';
  const when = f.exhaustion
    ? ` Projected to run out around ${esc(fmtDate(new Date(f.exhaustion * 1000).toISOString()))}.`
    : '';
  const over = f.overage > 0
    ? ` Projected overage ${esc(String(f.overage))} minutes.` : '';
  return `<p><span class="pill ${f.level === 'ok' || f.level === 'watch' ? 'gold' : 'bad'}">Usage ${esc(f.level)}</span>
    ${esc(String(f.usedPct))}% used; projected ${esc(String(f.projected))} minutes by period end
    (period-average pace, ${esc(f.confidence)} confidence).${over}${when}</p>`;
}

/* ---------- Slot booking (idempotency-safe, token recovery) ----------
   Server contract (backend/saas.py, read-only here): reserve returns
   the booking token exactly once and stores only its hash; replaying
   the same idempotency key returns the same booking WITHOUT the
   token; confirming requires the token; the owner may cancel/release
   a hold without it. So the UI must (a) retry a lost response with
   the identical key+payload, never a fresh key, and (b) when a held
   booking has no token in page memory (reload, sign-out, lost first
   response), offer paste-a-copied-token or release-and-rebook —
   never pretend the token can be re-issued. */
function bookingIdempotencyKey() {
  const cryptoObj = window.crypto;
  if (cryptoObj && cryptoObj.randomUUID) return cryptoObj.randomUUID();
  return `bk-${uid()}-${uid()}-${Date.now().toString(36)}`;
}
const fmtEpoch = (sec) => fmtDate(new Date(Number(sec) * 1000).toISOString());
function bookingHtml(booking, note) {
  const b = booking || {};
  const hasToken = bookingTokens.has(b.id);
  const actions = [];
  let recovery = '';
  if (b.status === 'held' && hasToken) {
    actions.push(`<button class="btn small" type="button" data-bk-act="confirm" data-bid="${esc(b.id)}">Confirm booking</button>`);
    actions.push(`<button class="btn small ghost" type="button" data-bk-act="copy-token" data-bid="${esc(b.id)}">Copy booking token</button>`);
    actions.push(`<button class="btn small ghost" type="button" data-bk-act="cancel" data-bid="${esc(b.id)}">Cancel hold</button>`);
  } else if (b.status === 'held') {
    recovery = `<div class="booking-recovery">
      <p><strong>Booking token not in this page.</strong> It was issued once at
      reservation and the server keeps only a hash, so it cannot be shown or
      re-issued here. If you copied it, paste it to confirm. Otherwise release
      this hold and reserve again to get a fresh token — or let the hold expire.</p>
      <label for="bk-token-${esc(b.id)}">Booking token (if you copied it)</label>
      <input id="bk-token-${esc(b.id)}" class="bk-token-input" type="password"
        autocomplete="off" placeholder="Paste the booking token">
      <div class="actions booking-actions">
        <button class="btn small" type="button" data-bk-act="confirm-pasted" data-bid="${esc(b.id)}">Confirm with pasted token</button>
        <button class="btn small ghost" type="button" data-bk-act="release" data-bid="${esc(b.id)}">Release hold &amp; book again</button>
      </div></div>`;
  } else if (b.status === 'confirmed') {
    actions.push(`<button class="btn small ghost" type="button" data-bk-act="cancel" data-bid="${esc(b.id)}">Cancel booking</button>`);
  }
  return `<article class="item booking-item">
    <div class="item-head"><h3>${esc(fmtEpoch(b.slot_start))} – ${esc(fmtEpoch(b.slot_end))}</h3>
    <span class="pill ${b.status === 'confirmed' ? 'ok' : b.status === 'held' ? 'gold' : 'bad'}">${esc(b.status || 'unknown')}</span></div>
    ${note ? `<p>${esc(note)}</p>` : ''}
    <p class="small-text">Booking ${esc(b.id || '')}${b.status === 'held' && b.expires_at
      ? ` · hold expires ${esc(fmtEpoch(b.expires_at))}` : ''}${b.status === 'expired' || b.status === 'cancelled'
      ? ' · slot released' : ''}</p>
    ${actions.length ? `<div class="actions booking-actions">${actions.join('')}</div>` : ''}
    ${recovery}</article>`;
}

function viewAccount() {
  return `<section class="card"><h1>Account &amp; Workspace</h1>
  <p>Passwordless sign-in with email code. Workspace plans with included meeting minutes.</p>
  <label for="saas-email">Email <input id="saas-email" type="email" autocomplete="email"></label>
  <button class="btn" id="saas-otp" type="button">Send code</button>
  <label for="saas-code">Code <input id="saas-code" inputmode="numeric" autocomplete="one-time-code"></label>
  <button class="btn" id="saas-verify" type="button">Verify &amp; sign in</button>
  <button class="btn ghost" id="saas-logout" type="button">Sign out</button>
  <div id="saas-status" role="status" aria-live="polite"></div>
  <h2>Your workspaces</h2>
  <div id="saas-workspaces"><p class="mut">Sign in, then your workspaces, members, usage and billing appear here.</p></div>
  <label for="ws-name">New workspace name <input id="ws-name" type="text"></label>
  <button class="btn ghost" id="ws-create" type="button">Create workspace</button>
  <h2>Privacy</h2><p>Training opt-out on by default.</p>
  <div class="actions"><button class="btn ghost" id="acct-export" type="button">Export my data</button>
  <button class="btn danger" id="acct-delete" type="button">Delete my account</button></div>
  </section>`;
}
function bindAccount() {
  const status = (t) => { const el = document.querySelector('#saas-status'); if (el) el.textContent = t; };
  const loadWorkspaces = async () => {
    const box = document.querySelector('#saas-workspaces');
    if (!(saasToken || '')) return;
    try {
      const out = await saasApi('/workspaces');
      const list = out.workspaces || [];
      if (!list.length) { box.innerHTML = '<p class="mut">No workspaces yet.</p>'; return; }
      box.innerHTML = list.map((w) => `<article class="item" data-ws="${esc(w.id)}">
        <div class="item-head"><h3>${esc(w.name || 'Workspace')}</h3>
        <span class="pill gold">${esc(w.plan || 'trial')}</span></div>
        <p>Your role: ${esc(w.role || 'member')} · Workspace ID: ${esc(w.id)}</p>
        <div class="ws-detail" aria-live="polite"></div>
        <div class="actions">
        <button class="btn small ghost" data-act="members" type="button">Members</button>
        <button class="btn small ghost" data-act="usage" type="button">Usage</button>
        <button class="btn small ghost" data-act="checkout" data-plan="starter" type="button">Upgrade Starter</button>
        <button class="btn small ghost" data-act="checkout" data-plan="pro" type="button">Upgrade Pro</button></div>
        <label>Invite by email <input type="email" class="ws-invite-email" autocomplete="email"></label>
        <button class="btn small" data-act="invite" type="button">Send invite</button>
        <div class="booking-panel">
          <h3>Book a twin slot</h3>
          <p class="small-text">Reserve holds the slot for 15 minutes; confirm to keep it.
          The booking token is issued once and kept only in this page's memory — copy it
          if you may need to confirm after a reload. If a reserve request is lost, retry
          reuses the same request so the slot is never double-booked.</p>
          <div class="field-row">
            <div><label for="bk-start-${esc(w.id)}">Slot start</label>
            <input id="bk-start-${esc(w.id)}" class="bk-start" type="datetime-local"></div>
            <div><label for="bk-end-${esc(w.id)}">Slot end</label>
            <input id="bk-end-${esc(w.id)}" class="bk-end" type="datetime-local"></div>
          </div>
          <div class="actions booking-actions">
            <button class="btn small" data-bk="reserve" type="button">Reserve slot</button>
            <button class="btn small ghost" data-bk="list" type="button">List bookings</button>
          </div>
          <div class="booking-status" role="status" aria-live="polite"></div>
          <div class="booking-list"></div>
        </div>
        </article>`).join('');
      box.querySelectorAll('[data-act]').forEach((btn) => btn.addEventListener('click', async () => {
        const card = btn.closest('[data-ws]');
        const wid = card.getAttribute('data-ws');
        const detail = card.querySelector('.ws-detail');
        try {
          if (btn.dataset.act === 'members') {
            const m = await saasApi(`/workspaces/${wid}/members`);
            detail.innerHTML = '<ul>' + (m.members || []).map((x) =>
              `<li>${esc(x.email)} — ${esc(x.role)}</li>`).join('') + '</ul>';
          } else if (btn.dataset.act === 'usage') {
            const u = await saasApi(`/workspaces/${wid}/usage`);
            detail.innerHTML = `<p>${esc(String(u.used_minutes))} of ${esc(String(u.included_minutes))} minutes used · ${esc(String(u.remaining_minutes))} remaining this period.</p>` + usageForecastHtml(u);
          } else if (btn.dataset.act === 'invite') {
            const email = card.querySelector('.ws-invite-email').value;
            const r = await saasApi(`/workspaces/${wid}/invites`,
              {method: 'POST', body: {email, role: 'member'}});
            detail.innerHTML = `<p>Invite ${r.email_sent ? 'emailed' : 'created'} for ${esc(email)}.</p>`;
          } else if (btn.dataset.act === 'checkout') {
            const r = await saasApi(`/workspaces/${wid}/checkout`,
              {method: 'POST', body: {plan: btn.dataset.plan, provider: 'razorpay'}});
            detail.innerHTML = (r.checkout_url && /^https:\/\//.test(r.checkout_url))
              ? `<p><a class="btn small" rel="noopener noreferrer" href="${esc(r.checkout_url)}">Continue to secure checkout</a></p>`
              : `<p>Checkout created (order ${esc(r.order_id || '')}). Complete payment in the provider window.</p>`;
          }
        } catch (err) { detail.innerHTML = `<p>${esc(err.message)}</p>`; }
      }));
      box.querySelectorAll('[data-ws]').forEach((card) => {
        const wid = card.getAttribute('data-ws');
        const bkStatus = card.querySelector('.booking-status');
        const bkList = card.querySelector('.booking-list');
        const showBooking = (booking, note) => {
          bkList.innerHTML = bookingHtml(booking, note);
        };
        const attemptReserve = async () => {
          const attempt = pendingBooking;
          if (!attempt || attempt.workspaceId !== wid) return;
          bkStatus.textContent = 'Reserving slot…';
          try {
            const out = await saasApi(`/workspaces/${wid}/bookings`, {
              method: 'POST',
              body: { slot_start: attempt.slotStart, slot_end: attempt.slotEnd,
                ttl_seconds: 900, idempotency_key: attempt.idempotencyKey }
            });
            pendingBooking = null;
            if (out.booking_token && out.booking && out.booking.id) {
              bookingTokens.set(out.booking.id, out.booking_token);
            }
            bkStatus.textContent = out.deduplicated
              ? 'This reserve request was already recorded — showing the original booking, no duplicate created.'
              : 'Slot held. Confirm it before the hold expires.';
            showBooking(out.booking, out.deduplicated && !bookingTokens.has(out.booking.id)
              ? 'The original response (with the booking token) never reached this page.'
              : '');
          } catch (err) {
            if (err.status && err.status < 500) {
              /* Definitive server answer: this attempt is over. A 409
                 may mean an earlier attempt did land — list bookings
                 to see the hold and use token recovery there. */
              pendingBooking = null;
              bkStatus.textContent = `Reserve failed — ${err.message}.`
                + (err.status === 409
                  ? ' Use “List bookings” to check for an existing hold on this slot.'
                  : '');
            } else {
              /* Lost response / server error: the booking may exist.
                 Keep the identical attempt so Retry replays it with
                 the same idempotency key instead of double-booking. */
              bkStatus.innerHTML = `Reserve result unknown — ${esc(err.message)}. `
                + 'The slot may already be held. Retry sends the identical request, so it cannot double-book. '
                + '<button class="btn small" type="button" data-bk="retry">Retry reserve</button>';
            }
          }
        };
        card.querySelector('[data-bk="reserve"]')?.addEventListener('click', () => {
          const startValue = card.querySelector('.bk-start').value;
          const endValue = card.querySelector('.bk-end').value;
          const slotStart = Math.floor(new Date(startValue).getTime() / 1000);
          const slotEnd = Math.floor(new Date(endValue).getTime() / 1000);
          if (!startValue || !endValue || !(slotEnd > slotStart)) {
            bkStatus.textContent = 'Choose a slot start and an end after it.';
            return;
          }
          if (slotEnd - slotStart > 86400) {
            bkStatus.textContent = 'A slot can be at most 24 hours.';
            return;
          }
          if (slotStart < Date.now() / 1000 - 300) {
            bkStatus.textContent = 'Choose a slot in the future.';
            return;
          }
          const fingerprint = `${wid}|${slotStart}|${slotEnd}`;
          if (!pendingBooking || pendingBooking.fingerprint !== fingerprint) {
            pendingBooking = { workspaceId: wid, slotStart, slotEnd,
              fingerprint, idempotencyKey: bookingIdempotencyKey() };
          }
          attemptReserve();
        });
        bkStatus.addEventListener('click', (event) => {
          if (event.target.closest('[data-bk="retry"]')) attemptReserve();
        });
        card.querySelector('[data-bk="list"]')?.addEventListener('click', async () => {
          bkStatus.textContent = 'Loading bookings…';
          try {
            const out = await saasApi(`/workspaces/${wid}/bookings`);
            const list = out.bookings || [];
            bkList.innerHTML = list.length
              ? list.map((b) => bookingHtml(b)).join('')
              : '<p class="mut">No bookings in this workspace yet.</p>';
            bkStatus.textContent = `${list.length} booking${list.length === 1 ? '' : 's'} in this workspace.`;
          } catch (err) { bkStatus.textContent = err.message; }
        });
        bkList.addEventListener('click', async (event) => {
          const btn = event.target.closest('[data-bk-act]');
          if (!btn) return;
          const bid = btn.dataset.bid;
          const act = btn.dataset.bkAct;
          if (act === 'copy-token') {
            const token = bookingTokens.get(bid);
            if (token) copyText(token, 'Booking token copied — store it somewhere safe; it confirms this booking');
            return;
          }
          let action = act;
          let token = bookingTokens.get(bid) || '';
          if (act === 'confirm-pasted') {
            action = 'confirm';
            const input = btn.closest('.booking-item')?.querySelector('.bk-token-input');
            token = input ? input.value.trim() : '';
            if (!token) { bkStatus.textContent = 'Paste the booking token first, or release the hold and book again.'; return; }
            if (input) input.value = '';
          }
          if (act === 'release') action = 'cancel';
          btn.disabled = true;
          try {
            const out = await saasApi(`/workspaces/${wid}/bookings/${bid}`, {
              method: 'POST', body: { action, booking_token: token }
            });
            if (action === 'confirm' && token) bookingTokens.set(bid, token);
            if (action === 'cancel') {
              bookingTokens.delete(bid);
              if (pendingBooking && pendingBooking.workspaceId === wid) pendingBooking = null;
            }
            bkStatus.textContent = action === 'confirm'
              ? 'Booking confirmed.'
              : 'Hold released — reserve again to get a fresh booking token.';
            showBooking(out.booking);
          } catch (err) {
            btn.disabled = false;
            bkStatus.textContent = action === 'confirm'
              ? `Confirm failed — ${err.message}. Check the token, or release the hold and book again.`
              : `${err.message}`;
          }
        });
      });
    } catch (err) { box.innerHTML = `<p>${esc(err.message)}</p>`; }
  };
  document.querySelector('#saas-otp')?.addEventListener('click', async () => {
    try {
      const out = await saasApi('/auth/otp', {method: 'POST',
        body: {email: document.querySelector('#saas-email').value}});
      status(out.email_sent ? 'Code sent to your email.' : 'Code requested — email delivery is not configured yet.');
    } catch (err) { status(err.message); }
  });
  document.querySelector('#saas-verify')?.addEventListener('click', async () => {
    try {
      const out = await saasApi('/auth/verify', {method: 'POST', body: {
        email: document.querySelector('#saas-email').value,
        code: document.querySelector('#saas-code').value}});
      if (out.token) {
        clearBookingState(); /* never carry another account's booking tokens */
        saasToken = out.token;
        status('Signed in.');
        loadWorkspaces();
      } else status(out.error || 'Failed');
    } catch (err) { status(err.message); }
  });
  document.querySelector('#saas-logout')?.addEventListener('click', async () => {
    let revoked = true;
    try { await saasApi('/auth/logout', {method: 'POST', body: {}}); }
    catch (err) { revoked = false; status(`Sign-out revocation failed (${err.message}). Local token cleared; server session may remain until expiry — retry sign-in/out.`); }
    saasToken = '';
    clearBookingState();
    if (revoked) status('Signed out.');
    document.querySelector('#saas-workspaces').innerHTML = '<p class="mut">Signed out.</p>';
  });
  document.querySelector('#ws-create')?.addEventListener('click', async () => {
    try {
      await saasApi('/workspaces', {method: 'POST',
        body: {name: document.querySelector('#ws-name').value || 'Workspace'}});
      status('Workspace created.');
      loadWorkspaces();
    } catch (err) { status(err.message); }
  });
  document.querySelector('#acct-export')?.addEventListener('click', async () => {
    try {
      const data = await saasApi('/export');
      download('ai-twin-account-export.json', JSON.stringify(data, null, 2), 'application/json');
      status('Export downloaded.');
    } catch (err) { status(err.message); }
  });
  document.querySelector('#acct-delete')?.addEventListener('click', async () => {
    if (!confirm('Delete your account and workspace data? This cannot be undone.')) return;
    try {
      await saasApi('/account', {method: 'DELETE'});
      saasToken = '';
      clearBookingState();
      status('Account deleted.');
    } catch (err) { status(err.message); }
  });
  loadWorkspaces();
}


function viewNotifications() {
  return `<section class="card"><h1>Notifications</h1>
  ${previewBanner()}
  <p>Takeover, consent, completion and usage alerts. Nothing is sent to clients without your approval.</p>
  <button class="btn" id="notif-load" type="button">Load notifications</button>
  <button class="btn ghost" id="notif-read-all" type="button">Mark all read</button>
  <div id="notif-status" role="status" aria-live="polite"></div><div id="notif-list"></div></section>`;
}
function bindNotifications() {
  const status = (t) => { document.querySelector('#notif-status').textContent = t; };
  document.querySelector('#notif-load')?.addEventListener('click', async () => {
    try {
      const out = await backendFetch('/v1/notifications');
      const items = out.notifications || [];
      document.querySelector('#notif-list').innerHTML = items.length
        ? items.map((n) => `<article class="card"><strong>${esc(n.title || n.type)}</strong><p>${esc(n.body || '')}</p><small>${esc(n.created_at || '')}${n.read ? '' : ' · unread'}</small></article>`).join('')
        : '<p>No notifications yet.</p>';
      status(`${out.unread || 0} unread`);
    } catch (err) { status(err.message); }
  });
  document.querySelector('#notif-read-all')?.addEventListener('click', async () => {
    try { await backendFetch('/v1/notifications/read-all', {method: 'POST', body: {}}); status('All marked read.'); }
    catch (err) { status(err.message); }
  });
}


/* ---------- Admin console, support, legal, cookies ---------- */
function saasApi(path, options) {
  const opts = options || {};
  return backendFetch('/v1/saas' + path, {method: opts.method || 'GET',
    body: opts.body, allowAnonymous: true,
    tokenOverride: (saasToken || '') || ''});
}
function viewAdmin() {
  return `<section class="card"><h1>Admin Console</h1>
  <p>Owner only. Sign in on Account with your admin email first, connect the backend in Settings, then load.</p>
  <div class="actions"><button class="btn" id="admin-load" type="button">Load health &amp; metrics</button>
  <button class="btn ghost" id="admin-logs" type="button">Download logs (CSV)</button>
  <button class="btn ghost" id="admin-analytics" type="button">Analytics</button></div>
  <div id="admin-status" role="status" aria-live="polite"></div>
  <div id="admin-out"></div>
  <h2>Find a client / user fast</h2>
  <label for="admin-q">User ID, client ID, workspace ID or email
  <input id="admin-q" type="search" autocomplete="off"></label>
  <button class="btn" id="admin-lookup" type="button">Search errors, tickets &amp; orders</button>
  <h2>Errors (target under 0.5%)</h2>
  <button class="btn ghost" id="admin-errors" type="button">Load open errors</button>
  <h2>Orders &amp; invoices</h2>
  <button class="btn ghost" id="admin-orders" type="button">Load orders</button>
  <h2>Support tickets</h2>
  <button class="btn ghost" id="admin-tickets" type="button">Load tickets</button>
  </section>`;
}
function adminCards(pairs) {
  return '<div class="grid four">' + pairs.map(([label, value]) =>
    `<article class="card stat-card"><small>${esc(label)}</small><div class="big">${esc(String(value))}</div></article>`).join('') + '</div>';
}
function adminList(title, items, renderItem) {
  if (!items || !items.length) return `<h3>${esc(title)}</h3><p class="mut">None.</p>`;
  return `<h3>${esc(title)} (${items.length})</h3><div class="item-list">` +
    items.map(renderItem).join('') + '</div>';
}
function renderAdminOverview(data) {
  const m = data.metrics_24h || {};
  const c = data.counts || {};
  const rate = m.data_status === 'no_data' ? 'No data yet'
    : `${m.error_rate_pct}%`;
  const success = m.data_status === 'no_data' ? 'No data yet'
    : `${m.success_rate_pct}%`;
  return adminCards([
    ['Health', (data.health || {}).status || 'unknown'],
    ['Requests (24h)', m.requests_total ?? 0],
    ['Error rate', rate], ['Success rate', success],
    ['Users', c.users ?? 0], ['Workspaces', c.workspaces ?? 0],
    ['Orders', c.orders ?? 0], ['Open errors', m.open_errors ?? 0],
    ['Open tickets', m.open_tickets ?? 0],
    ['Sign-in failures', (m.signin || {}).failed ?? 0],
    ['Latency p95', (m.latency_ms || {}).p95 == null ? 'No data yet' : `${m.latency_ms.p95} ms`],
  ]);
}
function renderAdminErrors(data) {
  return adminList('Open errors', data.errors, (e) =>
    `<article class="item"><div class="item-head"><h3>${esc(e.kind || 'error')}</h3><span class="pill bad">${esc(String(e.status || ''))}</span></div><p>${esc(e.message || '')}</p><p class="small-text">${esc(e.route || '')} · ${esc(e.date || '')} · seen ${esc(String(e.occurrences || 1))}× · user ${esc(e.user_id || '—')} · workspace ${esc(e.workspace_id || '—')}</p></article>`);
}
function renderAdminOrders(data) {
  return adminList('Orders', data.orders, (o) =>
    `<article class="item"><div class="item-head"><h3>${esc(o.invoice_no || o.id)}</h3><span class="pill ${o.status === 'paid' ? 'ok' : 'bad'}">${esc(o.status)}</span></div><p>${esc(o.plan)} plan · workspace ${esc(o.workspace_id)} · ${esc(o.date || '')}</p></article>`);
}
function renderAdminTickets(data) {
  return adminList('Support tickets', data.tickets, (t) =>
    `<article class="item"><div class="item-head"><h3>${esc(t.subject)}</h3><span class="pill gold">${esc(t.status)}</span></div><p>${esc(t.body || '')}</p><p class="small-text">${esc(t.email || t.user_id || '')} · ${esc(t.priority)} priority · ${esc(t.category || 'general')}</p></article>`);
}
function renderAdminLookup(data) {
  return `<h3>Lookup: ${esc(data.query || '')}</h3>` +
    adminList('Users', data.users, (u) =>
      `<article class="item"><h3>${esc(u.email)}</h3><p class="small-text">ID ${esc(u.id)}</p></article>`) +
    renderAdminErrors({errors: data.errors}) +
    renderAdminTickets({tickets: data.tickets}) +
    renderAdminOrders({orders: data.orders});
}
function renderAdminAnalytics(data) {
  return adminCards([
    ['Signups', data.signups ?? 0], ['Active users', data.active_users ?? 0],
    ['Workspaces', data.workspaces ?? 0],
    ['Paid orders', data.paid_orders ?? 0],
    ['Usage minutes', data.usage_minutes ?? 0],
  ]) + adminList('Top events', data.top_events, (e) =>
    `<article class="item"><p>${esc(e.name)} — ${esc(String(e.c))}</p></article>`);
}
function bindAdmin() {
  const out = (html) => { document.querySelector('#admin-out').innerHTML = html; };
  const status = (t) => { document.querySelector('#admin-status').textContent = t; };
  const run = async (fn, render) => {
    try { out(render(await fn())); status('Done.'); }
    catch (err) { status(err.message); }
  };
  document.querySelector('#admin-load')?.addEventListener('click', () =>
    run(() => saasApi('/admin/overview'), renderAdminOverview));
  document.querySelector('#admin-analytics')?.addEventListener('click', () =>
    run(() => saasApi('/admin/analytics?days=30'), renderAdminAnalytics));
  document.querySelector('#admin-errors')?.addEventListener('click', () =>
    run(() => saasApi('/admin/errors?state=open'), renderAdminErrors));
  document.querySelector('#admin-orders')?.addEventListener('click', () =>
    run(() => saasApi('/admin/orders'), renderAdminOrders));
  document.querySelector('#admin-tickets')?.addEventListener('click', () =>
    run(() => saasApi('/admin/tickets'), renderAdminTickets));
  document.querySelector('#admin-lookup')?.addEventListener('click', () =>
    run(() => saasApi('/admin/lookup?q=' +
      encodeURIComponent(document.querySelector('#admin-q').value)),
      renderAdminLookup));
  document.querySelector('#admin-logs')?.addEventListener('click', async () => {
    try { const data = await saasApi('/admin/logs?format=csv');
      download(data.filename || 'ai-twin-logs.csv', data.content || '', 'text/csv');
      status('Logs downloaded.'); } catch (err) { status(err.message); }
  });
}
function viewSupport() {
  return `<section class="card"><h1>Support</h1>
  <p>Raise a ticket and we reply here. Include your user or workspace ID for the fastest fix.</p>
  <label for="ticket-subject">Subject <input id="ticket-subject" type="text"></label>
  <label for="ticket-category">Category <select id="ticket-category">
  <option>general</option><option>billing</option><option>meeting</option>
  <option>account</option><option>bug</option></select></label>
  <label for="ticket-priority">Priority <select id="ticket-priority">
  <option>normal</option><option>high</option><option>urgent</option>
  <option>low</option></select></label>
  <label for="ticket-body">Details <textarea id="ticket-body" rows="5"></textarea></label>
  <button class="btn" id="ticket-create" type="button">Create ticket</button>
  <button class="btn ghost" id="ticket-list" type="button">My tickets</button>
  <div id="ticket-status" role="status" aria-live="polite"></div>
  <div id="ticket-out"></div>
  <h2>Feedback</h2>
  <label for="feedback-rating">Rating (1–5) <select id="feedback-rating">
  <option>5</option><option>4</option><option>3</option><option>2</option><option>1</option></select></label>
  <label for="feedback-message">What should we improve? <textarea id="feedback-message" rows="3"></textarea></label>
  <button class="btn ghost" id="feedback-send" type="button">Send feedback</button>
  <div id="feedback-status" role="status" aria-live="polite"></div></section>`;
}
function bindSupport() {
  const status = (t) => { document.querySelector('#ticket-status').textContent = t; };
  document.querySelector('#ticket-create')?.addEventListener('click', async () => {
    try { const out = await saasApi('/support/tickets', {method: 'POST', body: {
      subject: document.querySelector('#ticket-subject').value,
      body: document.querySelector('#ticket-body').value,
      category: document.querySelector('#ticket-category').value,
      priority: document.querySelector('#ticket-priority').value}});
      status('Ticket created: ' + out.id); } catch (err) { status(err.message); }
  });
  document.querySelector('#feedback-send')?.addEventListener('click', async () => {
    const fb = document.querySelector('#feedback-status');
    try { await saasApi('/feedback', {method: 'POST', body: {
      rating: Number(document.querySelector('#feedback-rating').value),
      message: document.querySelector('#feedback-message').value}});
      fb.textContent = 'Thank you — feedback received.';
    } catch (err) { fb.textContent = err.message; }
  });
  document.querySelector('#ticket-list')?.addEventListener('click', async () => {
    try {
      const data = await saasApi('/support/tickets');
      document.querySelector('#ticket-out').innerHTML =
        renderAdminTickets(data);
    } catch (err) { status(err.message); }
  });
}
function legalView(title, body) {
  return `<section class="card"><h1>${title}</h1>${body}
  <p><a href="#/terms">Terms</a> · <a href="#/privacy">Privacy</a> ·
  <a href="#/cookies">Cookies</a> · <a href="#/support">Support</a></p></section>`;
}
function viewTerms() { return legalView('Terms of Service', `
  <p>AI Twin is a disclosed AI representative for scheduled meetings, studio
  content and training. It never impersonates a person, never attends
  interviews or exams for you, and every session identifies itself as AI.
  A human can take over or stop a session at any time.</p>
  <p>Accounts are passwordless (email code). You must be 18+, keep your email
  secure, and only upload a face or voice you own or have recorded consent
  for. Consent is revocable. Pricing, deadlines and contract terms discussed
  in a session are notes for your written follow-up, not binding offers.</p>
  <p>Plans are in INR with included monthly minutes; GST invoices are issued
  per charge and downloadable from your orders. Subscriptions renew monthly
  until cancelled. We may suspend accounts that break these rules, hide the
  AI disclosure, or record without consent. AI output can be wrong; verify
  before relying on it. Liability is capped at fees paid in the prior
  3 months, to the extent permitted by Indian law.</p>
  <p>Slot bookings are held only for the stated TTL and confirmed with the
  booking token issued at reservation; expired or cancelled holds release
  the slot. Refunds are reviewed against the original paid order, never
  exceed the amount paid, and a failed refund can be retried from Support;
  approved refunds return to the original payment method.</p>`); }
function viewPrivacy() { return legalView('Privacy Policy', `
  <p>We process account email, workspace data, approved knowledge, meeting
  notes and usage metering to run the service. Data is encrypted in transit; meeting records are encrypted at rest
  and workspace data is tenant-scoped. Data is never sold. We do not train models on
  your content; training opt-out is on by default.</p>
  <p>Under the DPDP Act, 2023 you can access, export, correct and delete
  your data from Account/Settings or via Support. Consent for face/voice
  and meeting notes is recorded with expiry and can be revoked anytime;
  revocation blocks further sessions. Invoices are retained as law requires.
  Sub-processors (hosting, email, speech, avatar and payment providers) only
  process data to deliver the service.</p>
  <p>Feedback you send is used to improve the product and is deleted with
  your account. Telemetry, expired bookings and delivered notifications are
  purged after the retention window; invoices are kept only as tax law
  requires, anonymised after account deletion.</p>`); }
function viewCookies() { return legalView('Cookie Policy', `
  <p>We use necessary storage for sign-in, security and your preferences.
  Analytics and marketing cookies run only if you accept them in the banner
  below; rejecting them never blocks the product.</p>
  <div class="actions"><button class="btn" id="cookie-accept" type="button">Accept all</button>
  <button class="btn ghost" id="cookie-reject" type="button">Necessary only</button></div>
  <div id="cookie-status" role="status"></div>`); }
function bindCookies() {
  const save = async (analytics, marketing) => {
    localStorage.setItem('cookie-consent', JSON.stringify(
      {necessary: true, analytics, marketing, at: new Date().toISOString()}));
    document.querySelector('#cookie-banner')?.remove();
    try { await saasApi('/consent/cookies', {method: 'POST',
      body: {analytics, marketing}}); } catch { /* local choice still saved */ }
    const el = document.querySelector('#cookie-status');
    if (el) el.textContent = 'Cookie choice saved.';
  };
  document.querySelector('#cookie-accept')?.addEventListener('click', () => save(true, true));
  document.querySelector('#cookie-reject')?.addEventListener('click', () => save(false, false));
}
function cookieBanner() {
  if (localStorage.getItem('cookie-consent')) return;
  const bar = document.createElement('aside');
  bar.id = 'cookie-banner'; bar.className = 'card';
  bar.setAttribute('role', 'region'); bar.setAttribute('aria-label', 'Cookie consent');
  bar.innerHTML = `<p>We use necessary cookies for sign-in and security.
    Analytics only with your consent. <a href="#/cookies">Cookie policy</a></p>
    <button class="btn small" id="banner-accept" type="button">Accept all</button>
    <button class="btn small ghost" id="banner-reject" type="button">Necessary only</button>`;
  document.body.appendChild(bar);
  bar.querySelector('#banner-accept').addEventListener('click', () => {
    localStorage.setItem('cookie-consent', JSON.stringify({necessary: true, analytics: true, marketing: true})); bar.remove(); });
  bar.querySelector('#banner-reject').addEventListener('click', () => {
    localStorage.setItem('cookie-consent', JSON.stringify({necessary: true, analytics: false, marketing: false})); bar.remove(); });
}

const ROUTES = {
  '/': { view: viewLanding, title: 'Viswatra AI Twin — Disclosed AI Avatar' },
  '/onboarding': { view: viewOnboarding, bind: bindOnboarding, title: 'Consent — Viswatra AI Twin' },
  '/studio': { view: viewStudio, title: 'Studio — Viswatra AI Twin' },
  '/meeting': { view: viewMeeting, bind: bindMeeting, title: 'Meetings — Viswatra AI Twin' },
  '/live': { view: viewLive, bind: bindLive, title: 'Live session preview — Viswatra AI Twin' },
  '/notes': { view: viewNotes, bind: bindNotes, title: 'Notes — Viswatra AI Twin' },
  '/script': { view: viewScript, bind: bindScript, title: 'Script — Viswatra AI Twin' },
  '/knowledge': { view: viewKnowledge, bind: bindKnowledge, title: 'Knowledge — Viswatra AI Twin' },
  '/render': { view: viewRender, bind: bindRender, title: 'Render preview — Viswatra AI Twin' },
  '/notifications': { view: viewNotifications, bind: bindNotifications, title: 'Notifications — Viswatra AI Twin' },
  '/account': { view: viewAccount, bind: bindAccount, title: 'Account — Viswatra AI Twin' },
  '/settings': { view: viewSettings, bind: bindSettings, title: 'Settings — Viswatra AI Twin' },
  '/admin': { view: viewAdmin, bind: bindAdmin, title: 'Admin Console — Viswatra AI Twin' },
  '/support': { view: viewSupport, bind: bindSupport, title: 'Support — Viswatra AI Twin' },
  '/terms': { view: viewTerms, title: 'Terms — Viswatra AI Twin' },
  '/privacy': { view: viewPrivacy, title: 'Privacy — Viswatra AI Twin' },
  '/cookies': { view: viewCookies, bind: bindCookies, title: 'Cookies — Viswatra AI Twin' }
};

let currentRoute = null;
let restoringHash = false;
function render() {
  /* Restoring the hash after a cancelled live-session leave fires
     hashchange again; swallow exactly that one event, no loop. */
  if (restoringHash) { restoringHash = false; return; }
  /* '#main' is the skip-link target, never a route: ignore it so it can
     never render the 404 view (the click handler focuses #main). */
  if (location.hash === '#main' && currentRoute !== null) return;
  const route = location.hash === '#main' ? '/' : ((location.hash.replace(/^#/, '').split('?')[0].replace(/\/$/, '')) || '/');
  /* Live preview navigate-away guard: leaving a running/paused preview
     with a conversation log asks first. Cancelling restores '#/live'
     and keeps the session, its timers and its log untouched. */
  if (currentRoute === '/live' && route !== '/live'
    && (liveState.status === 'live' || liveState.status === 'paused')
    && liveState.log.length > 0) {
    if (!confirm('Leave the live preview? The current session and its unsaved conversation will be discarded. End & save notes first to keep them.')) {
      restoringHash = true;
      location.hash = '#/live';
      return;
    }
  }
  /* Central cleanup: every view timer (session clock, delayed preview
     answers, render-preview progress) stops on route change, so nothing
     fires after the user has left the view that created it. */
  clearViewTimers();
  if (currentRoute === '/live' && route !== '/live') {
    liveState = { status: 'idle', activity: 'listening', meetingId: liveState.meetingId, log: [] };
  }
  currentRoute = route;
  const entry = ROUTES[route];
  try { main.innerHTML = entry ? entry.view() : viewNotFound(); } catch { main.innerHTML = '<section class="card"><h1>Something went wrong</h1><p>Your data could not be read. Export or clear local data in Settings.</p><a class="btn" href="#/settings">Open Settings</a></section>'; }
  document.title = entry ? entry.title : 'Page not found — Viswatra AI Twin';
  document.querySelectorAll('nav a').forEach((a) => {
    const active = a.getAttribute('href') === '#' + route;
    a.classList.toggle('active', active);
    if (active) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  const adminLink = document.querySelector('#nav-admin');
  if (adminLink) adminLink.hidden = !(saasToken || '');
  const nav = document.querySelector('#nav');
  const menu = document.querySelector('.menu');
  nav.classList.remove('open');
  menu.setAttribute('aria-expanded', 'false');
  menu.setAttribute('aria-label', 'Open menu');
  if (entry && entry.bind) entry.bind();
  bindTakeoverPanel();
  updateTakeoverPanel();
  window.scrollTo({ top: 0 });
  if (render._seen) { try { main.focus({preventScroll:true}); } catch {} }
  render._seen = true;
}

/* Skip link: move focus to <main> without touching the hash, so the
   hash router never sees '#main' and never renders a 404 for it. */
document.querySelector('.skip')?.addEventListener('click', (event) => {
  event.preventDefault();
  main.focus({ preventScroll: false });
});

const menuButton = document.querySelector('.menu');
function closeMenu(returnFocus) {
  const nav = document.querySelector('#nav');
  if (!nav.classList.contains('open')) return false;
  nav.classList.remove('open');
  menuButton.setAttribute('aria-expanded', 'false');
  menuButton.setAttribute('aria-label', 'Open menu');
  if (returnFocus) menuButton.focus();
  return true;
}
menuButton.addEventListener('click', () => {
  const nav = document.querySelector('#nav');
  const open = nav.classList.toggle('open');
  menuButton.setAttribute('aria-expanded', String(open));
  menuButton.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
  if (open) nav.querySelector('a')?.focus();
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') closeMenu(true);
});

/* Central frontend error reporting (H11): when a backend is
   configured, buffered + new client errors go to the admin error
   tracker. No backend configured = local buffer only, honestly. */
window.__aiTwinErrorSink = (entry) => {
  if (!backendConfig().url) return;
  backendFetch('/v1/saas/errors', {method: 'POST', allowAnonymous: true,
    tokenOverride: (saasToken || '') || '',
    body: {kind: entry.kind, message: entry.message, route: entry.route,
      client_id: entry.client_id || ''}}).catch(() => {});
};
if (window.__aiTwinErrors) {
  window.__aiTwinErrors().slice(-10).forEach((e) =>
    window.__aiTwinErrorSink(e));
}
window.addEventListener('hashchange', render);
render();
cookieBanner();

if ('serviceWorker' in navigator && location.protocol === 'https:') { navigator.serviceWorker.register('sw.js').catch(() => {}); }
