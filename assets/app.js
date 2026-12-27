'use strict';
/* Viswatra AI Twin — disclosed AI representative.
   Phase 1 web app: consent, meeting preparation, live session preview,
   notes / requirements, scripts, knowledge base and render queue.
   Data stays in this browser (localStorage) unless the user connects a
   backend in Settings; then only the actions they press (test, sync,
   create session, takeover event) call that backend. The backend URL and
   token live in sessionStorage only — never localStorage, never export. */

const main = document.querySelector('#main');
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

/* ---------- Backend connection (sessionStorage only) ----------
   URL + token are kept for this tab session only: never localStorage,
   never in the JSON export, and cleared with all local data. "Connected"
   is claimed only after a successful test in this page load; otherwise
   the studio is honestly a local preview. */
const BACKEND_URL_KEY = 'twin-backend-url';
const BACKEND_TOKEN_KEY = 'twin-backend-token';
const BACKEND_SESSION_KEY = 'twin-backend-session';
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
function backendConfig() {
  return { url: sessionGet(BACKEND_URL_KEY), token: sessionGet(BACKEND_TOKEN_KEY) };
}
function normalizeBackendUrl(raw) {
  const value = String(raw || '').trim().replace(/\/+$/, '');
  if (!value) return '';
  let parsed;
  try { parsed = new URL(value); } catch { return null; }
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
  return value;
}
async function backendFetch(path, options) {
  const { url, token } = backendConfig();
  const base = normalizeBackendUrl(url);
  if (!base) throw new Error('Enter a valid backend URL (https://…) in Settings first');
  if (!token) throw new Error('Enter the backend token in Settings first');
  const opts = options || {};
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  let response;
  try {
    response = await fetch(base + path, {
      method: opts.method || 'GET',
      headers: {
        Authorization: 'Bearer ' + token,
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
    throw new Error(`Backend returned ${response.status}${detail ? ' — ' + detail : ''}`);
  }
  return data || {};
}
/* uid, nowISO, fmtDate live in assets/lib.js, loaded first. */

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

/* ---------- Seed knowledge base (generic, no prices) ---------- */
const KB_SEED = [
  { q: 'What services does Viswatra offer?', a: 'Viswatra builds websites, web applications and AI products for businesses — from a professional online presence to customer-facing tools that help you get enquiries, bookings and repeat customers. Tell me about your business and I will note exactly what you need.', tags: 'services offer build website app product' },
  { q: 'Who are you? Are you a real person?', a: 'I am a disclosed AI representative of Viswatra Technologies. I am not a live person and I never pretend to be one. I can explain our services, answer questions from approved information, and record your requirements for the team to follow up.', tags: 'who ai real person human identity disclosed' },
  { q: 'How does the process work?', a: 'First we understand your requirement in a short discovery call. Then we share a clear plan — scope, timeline and next steps — in writing. Development happens in stages with regular updates, and you review before anything goes live.', tags: 'process how work steps start begin' },
  { q: 'How long will my project take?', a: 'Timelines depend on scope. A focused business website is usually faster than a full application with logins and payments. Share your requirement and the team will confirm a realistic timeline in writing before work begins.', tags: 'time long timeline duration weeks delivery' },
  { q: 'What do you need from us to start?', a: 'Three things help most: what your business does, who your customers are, and what result you want — more calls, bookings, orders or enquiries. Any existing logo, photos or content you already have is a bonus; we can guide you on the rest.', tags: 'need start requirements information logo content' },
  { q: 'Can you redesign our existing website?', a: 'Yes. We review your current site first — speed, mobile experience, search visibility and how easily customers can contact you — then rebuild what is holding it back while keeping what already works.', tags: 'redesign existing website improve revamp' },
  { q: 'Will our website work on mobile phones?', a: 'Yes. Every site is designed mobile-first and checked on phones, tablets and desktops, because most customers will first find you on a phone.', tags: 'mobile phone responsive tablet' },
  { q: 'Can customers book or order through the website?', a: 'Yes — booking forms, enquiry forms, WhatsApp contact, online ordering and payments can be built in, depending on what your business needs. I can record your exact requirement for the team.', tags: 'booking order payment enquiry whatsapp customers' },
  { q: 'Do you help after the website goes live?', a: 'Yes. Support, updates and improvements continue after launch, and we track whether the site is actually bringing enquiries — a website should work as a sales system, not just an online brochure.', tags: 'support after launch maintenance help updates' },
  { q: 'How do we contact the team directly?', a: 'Share your name, business and requirement here and I will save it as a follow-up note for the team. You can also reach Viswatra Technologies, Hitech City, Hyderabad through the contact details shared with your meeting invite.', tags: 'contact reach team call email follow up' }
];
function knowledge() {
  if (!store.has('kb')) {
    store.set('kb', KB_SEED.map((item) => ({ id: uid(), ...item })));
  }
  const kb = store.get('kb', []);
  return Array.isArray(kb) ? kb : [];
}

/* ---------- Script templates ---------- */
const SCRIPT_TEMPLATES = [
  {
    id: 'intro', title: 'Introduction & disclosure',
    body: 'Hello, and thank you for your time. I am the disclosed AI representative of Viswatra Technologies — I am not a live person, and I will always be clear about that. I can explain what we build, answer your questions, and record your requirements carefully so the team can follow up with a clear plan. Shall we begin with a little about your business?'
  },
  {
    id: 'pitch', title: 'Services pitch',
    body: 'Viswatra builds websites and AI products that work as sales systems, not just online brochures. We focus on three outcomes: customers find you easily, customers can contact or book you in seconds, and customers come back. Everything is designed mobile-first, loads fast, and is checked on every screen size before it goes live.'
  },
  {
    id: 'discovery', title: 'Discovery questions',
    body: 'To understand your requirement, may I ask a few questions? What does your business do, and who are your customers? How do customers reach you today — calls, WhatsApp, walk-ins? What is the one result you want most from a website or app? And is there a date you are working towards? I will note everything for the team.'
  },
  {
    id: 'closing', title: 'Closing & next steps',
    body: 'Thank you — I have recorded your requirements and questions from this meeting. The next step is simple: the team will review these notes and share a clear written plan covering scope, timeline and next steps. If anything else comes to mind, please share it now and I will add it to the notes.'
  }
];

/* ---------- Avatar mark (abstract, premium) ---------- */
const avatarSVG = `
<svg viewBox="0 0 300 360" role="img" aria-label="Abstract disclosed AI avatar mark">
  <defs>
    <linearGradient id="twinGold" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#e8bc4a"/><stop offset="1" stop-color="#b8860b"/>
    </linearGradient>
    <linearGradient id="twinNavy" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#123a7d"/><stop offset="1" stop-color="#071a3d"/>
    </linearGradient>
  </defs>
  <circle cx="150" cy="146" r="112" fill="none" stroke="url(#twinGold)" stroke-width="2.5"/>
  <circle cx="150" cy="146" r="94" fill="none" stroke="rgba(7,26,61,.18)" stroke-width="1.5"/>
  <circle cx="150" cy="146" r="80" fill="url(#twinNavy)"/>
  <path d="M104 96l46 102L196 96h-24l-22 52-22-52Z" fill="#ffffff"/>
  <path d="M178 96h17l-36 80-9-21Z" fill="url(#twinGold)"/>
  <path d="M52 322c30-28 62-42 98-42s68 14 98 42" stroke="#071a3d" stroke-width="9" fill="none" stroke-linecap="round" opacity=".85"/>
  <circle cx="150" cy="34" r="4" fill="#d4a020"/>
  <circle cx="262" cy="146" r="4" fill="#d4a020"/>
  <circle cx="38" cy="146" r="4" fill="#d4a020"/>
</svg>`;

const shieldSVG = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M12 3l7 3v5c0 4.6-3 8.4-7 10-4-1.6-7-5.4-7-10V6Z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><path d="M9 12l2 2 4-4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';

const PLATFORMS = ['Zoom', 'Microsoft Teams', 'Google Meet'];
const MEETING_MODES = [
  { id: 'listen', label: 'Listen — capture only' },
  { id: 'participate', label: 'Participate — answer + capture' },
  { id: 'present', label: 'Present — script + Q&A' }
];
const AGENCY_TEMPLATES = [
  { id: 'web', label: 'Website / web app' },
  { id: 'ads', label: 'Ads / lead generation' },
  { id: 'branding', label: 'Branding / identity' },
  { id: 'support', label: 'Support / maintenance' }
];
const modeLabel = (id) => (MEETING_MODES.find((m) => m.id === id) || MEETING_MODES[1]).label;
const templateLabel = (id) => (AGENCY_TEMPLATES.find((t) => t.id === id) || AGENCY_TEMPLATES[0]).label;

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
const NOTE_TYPES = [
  { id: 'note', label: 'Note' },
  { id: 'requirement', label: 'Requirement' },
  { id: 'action', label: 'Action item' },
  { id: 'question', label: 'Open question' }
];
const noteTypeLabel = (id) => (NOTE_TYPES.find((t) => t.id === id) || NOTE_TYPES[0]).label;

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
let liveState = { status: 'idle', meetingId: '', log: [] };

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
        <label for="live-meeting-select" style="color:#fff">Linked meeting</label>
        <select id="live-meeting-select">
          <option value="">General session (no linked meeting)</option>
          ${ms.map((m) => `<option value="${esc(m.id)}" ${liveState.meetingId === m.id ? 'selected' : ''}>${esc(m.client || 'Client meeting')} · ${esc(m.platform || '')}</option>`).join('')}
        </select>
        <div class="form-actions">
          <button class="btn gold" type="button" id="session-start">Start preview</button>
          <button class="btn ghost" type="button" id="session-pause" style="color:#fff;border-color:#fff" disabled>Pause</button>
          <button class="btn ghost" type="button" id="session-takeover" style="color:#fff;border-color:#fff" disabled>Human takeover</button>
          <button class="btn ghost" type="button" id="session-end" style="color:#fff;border-color:#fff" disabled>End &amp; save notes</button>
        </div>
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
          Human takeover pauses this local preview immediately and cancels any pending answer; the disclosure stays on screen. If a backend session exists, a takeover_requested event is also sent to the backend — taking over an external Zoom/Teams/Meet call still needs the agent data channel / OBS bridge, which this page cannot do by itself. Resume only when ready.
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
  const endBtn = root.querySelector('#session-end');
  const askForm = root.querySelector('#ask-form');
  const askInput = root.querySelector('#ask-input');
  const askSubmit = root.querySelector('#ask-submit');
  const meetingSelect = root.querySelector('#live-meeting-select');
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

  const setStatus = (status, label) => {
    liveState.status = status;
    pill.textContent = label;
    pill.className = 'pill' + (status === 'live' ? ' ok' : status === 'paused' ? ' gold' : '');
    const active = status === 'live';
    askInput.disabled = !active;
    askSubmit.disabled = !active;
    startBtn.disabled = status === 'live' || status === 'paused';
    pauseBtn.disabled = !(status === 'live' || status === 'paused');
    takeoverBtn.disabled = status !== 'live';
    pauseBtn.textContent = status === 'paused' ? 'Resume' : 'Pause';
    endBtn.disabled = status === 'idle';
  };
  const tick = () => {
    seconds += 1;
    timerEl.textContent = String(Math.floor(seconds / 60)).padStart(2, '0') + ':' + String(seconds % 60).padStart(2, '0');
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
    clearTrackedTimer(speakingTimer);
    speakingTimer = trackTimeout(() => root.classList.remove('speaking'), ms || 2600);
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
    const started = performance.now();
    const answer = answerQuestion(q);
    const localAnswerMs = Math.max(1, Math.round(performance.now() - started));
    const simulatedLatency = simulatePreviewLatency();
    speak(Math.min(4200, 1400 + answer.text.length * 9));
    const answerGeneration = generation;
    const answerTimer = trackTimeout(() => {
      pendingAnswerTimers.delete(answerTimer);
      if (answerGeneration !== generation || liveState.status !== 'live' || !root.isConnected) return;
      addBubble('twin', `${displayName()} · Disclosed AI · ${answer.source}`, answer.text);
      showSimulatedLatency(simulatedLatency);
      liveState.log.push({ q, a: answer.text, source: answer.source, simulatedLatencyMs: simulatedLatency.total, localAnswerMs, at: nowISO() });
    }, 450);
    pendingAnswerTimers.add(answerTimer);
  };

  meetingSelect.addEventListener('change', () => { liveState.meetingId = meetingSelect.value; });
  startBtn.addEventListener('click', () => {
    if (!consentActive()) { say('Complete consent before starting a session'); location.hash = '#/onboarding'; return; }
    stopSessionTimers();
    liveState = { status: 'live', meetingId: meetingSelect.value, log: [] };
    seconds = 0; timerEl.textContent = '00:00';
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
      clearTrackedTimer(sessionTimer); sessionTimer = null;
      cancelPendingAnswers();
      clearTrackedTimer(speakingTimer); speakingTimer = null;
      root.classList.remove('speaking');
      setStatus('paused', 'Paused — disclosure stays on screen');
    } else if (liveState.status === 'paused') {
      sessionTimer = trackInterval(tick, 1000);
      setStatus('live', 'Preview running — disclosure on screen');
    }
  });
  takeoverBtn.addEventListener('click', async () => {
    if (liveState.status !== 'live') return;
    /* Local pause first, immediately — never wait on the network. */
    clearTrackedTimer(sessionTimer); sessionTimer = null;
    cancelPendingAnswers();
    clearTrackedTimer(speakingTimer); speakingTimer = null;
    root.classList.remove('speaking');
    setStatus('paused', 'Human takeover — twin paused, disclosure stays on screen');
    if (!backendState.sessionId) {
      say('Human takeover — local preview paused (no backend session; external meetings need the agent data channel / OBS bridge)');
      return;
    }
    try {
      await backendFetch(`/v1/sessions/${encodeURIComponent(backendState.sessionId)}/events`, {
        method: 'POST',
        body: { type: 'takeover_requested', payload: { source: 'studio' } }
      });
      say('Human takeover — preview paused and takeover_requested sent to backend (external meeting still needs agent data channel / OBS)');
    } catch (err) {
      say(`Human takeover — preview paused, but backend event failed: ${err.message}`);
    }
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
    liveState = { status: 'idle', meetingId: meetingSelect.value, log: [] };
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
  setStatus('idle', 'Not started');
}

/* ================= Notes / requirements ================= */
let noteFilter = { search: '', type: 'all' };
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
/* Only these keys are ever exported or accepted on import. Anything else
   in browser storage — including anything credential-like — is never
   written out or read in. */
const EXPORT_KEYS = ['profile', 'name', 'consent', 'consentAt', 'meetings', 'notes', 'script', 'kb', 'renders', 'sessions'];

function exportData() {
  const data = {};
  EXPORT_KEYS.forEach((key) => { if (store.has(key)) data[key] = store.get(key, null); });
  return { app: 'viswatra-ai-twin', version: 1, exportedAt: nowISO(), data };
}

/* Strict import validation. The whole file is checked and a clean copy
   built before anything in browser storage is touched, so an invalid
   file can never partially replace current data. */
const IMPORT_LIMITS = { shortText: 500, mediumText: 2000, longText: 20000, scriptText: 100000, items: 5000, fileBytes: 5 * 1024 * 1024 };
const isPlainObject = (value) => typeof value === 'object' && value !== null && !Array.isArray(value);
const isBoundedString = (value, max) => typeof value === 'string' && value.length <= max;
const isValidId = (value) => typeof value === 'string' && value.length > 0 && value.length <= 100;
const isIsoDate = (value) => typeof value === 'string' && value.length <= 64 && !Number.isNaN(Date.parse(value));
const hasExactKeys = (obj, required, optional) => {
  const allowed = new Set([...required, ...(optional || [])]);
  return required.every((key) => Object.prototype.hasOwnProperty.call(obj, key))
    && Object.keys(obj).every((key) => allowed.has(key));
};

function validateCollection(value, validateItem) {
  if (!Array.isArray(value) || value.length > IMPORT_LIMITS.items) return null;
  const ids = new Set();
  const clean = [];
  for (const item of value) {
    const checked = validateItem(item);
    if (!checked || ids.has(checked.id)) return null;
    ids.add(checked.id);
    clean.push(checked);
  }
  return clean;
}

const IMPORT_ITEM_VALIDATORS = {
  meetings: (m) => (isPlainObject(m)
    && hasExactKeys(m, ['id', 'platform', 'when', 'client', 'goal', 'agenda', 'createdAt'])
    && isValidId(m.id) && PLATFORMS.includes(m.platform)
    && isBoundedString(m.when, 64) && isBoundedString(m.client, IMPORT_LIMITS.shortText)
    && isBoundedString(m.goal, IMPORT_LIMITS.mediumText) && isBoundedString(m.agenda, IMPORT_LIMITS.longText)
    && isIsoDate(m.createdAt))
    ? { id: m.id, platform: m.platform, when: m.when, client: m.client, goal: m.goal, agenda: m.agenda, createdAt: m.createdAt }
    : null,
  notes: (n) => (isPlainObject(n)
    && hasExactKeys(n, ['id', 'type', 'title', 'body', 'meetingId', 'done', 'createdAt'])
    && isValidId(n.id) && NOTE_TYPES.some((t) => t.id === n.type)
    && isBoundedString(n.title, IMPORT_LIMITS.shortText) && isBoundedString(n.body, IMPORT_LIMITS.longText)
    && isBoundedString(n.meetingId, 100) && typeof n.done === 'boolean' && isIsoDate(n.createdAt))
    ? { id: n.id, type: n.type, title: n.title, body: n.body, meetingId: n.meetingId, done: n.done, createdAt: n.createdAt }
    : null,
  kb: (item) => (isPlainObject(item)
    && hasExactKeys(item, ['id', 'q', 'a', 'tags'])
    && isValidId(item.id) && isBoundedString(item.q, IMPORT_LIMITS.mediumText)
    && isBoundedString(item.a, IMPORT_LIMITS.longText) && isBoundedString(item.tags, IMPORT_LIMITS.shortText))
    ? { id: item.id, q: item.q, a: item.a, tags: item.tags }
    : null,
  renders: (job) => (isPlainObject(job)
    && hasExactKeys(job, ['id', 'title', 'chars', 'createdAt', 'status'], ['scriptPreview'])
    && isValidId(job.id) && isBoundedString(job.title, IMPORT_LIMITS.shortText)
    && Number.isInteger(job.chars) && job.chars >= 0 && job.chars <= IMPORT_LIMITS.scriptText
    && isIsoDate(job.createdAt) && ['preview-complete', 'ready', 'cancelled'].includes(job.status)
    && (job.scriptPreview === undefined || isBoundedString(job.scriptPreview, IMPORT_LIMITS.mediumText)))
    /* Legacy scriptPreview text is dropped on import, not kept. */
    ? { id: job.id, title: job.title, chars: job.chars, createdAt: job.createdAt, status: job.status }
    : null,
  sessions: (s) => (isPlainObject(s)
    && hasExactKeys(s, ['id', 'meetingId', 'seconds', 'exchanges', 'endedAt'])
    && isValidId(s.id) && isBoundedString(s.meetingId, 100)
    && typeof s.seconds === 'number' && s.seconds >= 0 && s.seconds <= 86400
    && Number.isInteger(s.exchanges) && s.exchanges >= 0 && s.exchanges <= IMPORT_LIMITS.items
    && isIsoDate(s.endedAt))
    ? { id: s.id, meetingId: s.meetingId, seconds: s.seconds, exchanges: s.exchanges, endedAt: s.endedAt }
    : null
};

function validateImportData(parsed) {
  const fail = (reason) => ({ ok: false, reason });
  if (!isPlainObject(parsed) || !hasExactKeys(parsed, ['app', 'version', 'exportedAt', 'data'])) {
    return fail('this is not an AI Twin export file');
  }
  if (parsed.app !== 'viswatra-ai-twin' || parsed.version !== 1 || !isIsoDate(parsed.exportedAt)) {
    return fail('this export version is not supported');
  }
  const data = parsed.data;
  if (!isPlainObject(data) || Object.keys(data).length === 0) {
    return fail('the export contains no data');
  }
  for (const key of Object.keys(data)) {
    if (/pass|secret|token|credential|api[-_]?key/i.test(key)) {
      return fail('the file contains fields that must never be stored here');
    }
    if (!EXPORT_KEYS.includes(key)) return fail('the file contains unsupported fields');
  }
  const clean = {};
  for (const [key, value] of Object.entries(data)) {
    if (key === 'profile') {
      const languagesOk = isPlainObject(value) && Array.isArray(value.languages)
        && value.languages.length >= 1 && value.languages.length <= 3
        && value.languages.every((l) => ['English', 'Telugu', 'Hindi'].includes(l))
        && new Set(value.languages).size === value.languages.length;
      if (!isPlainObject(value) || !hasExactKeys(value, ['name', 'role', 'languages'])
        || !isBoundedString(value.name, IMPORT_LIMITS.shortText)
        || !isBoundedString(value.role, IMPORT_LIMITS.shortText) || !languagesOk) {
        return fail('the profile in this file is not in the expected format');
      }
      clean.profile = { name: value.name, role: value.role, languages: [...value.languages] };
    } else if (key === 'name') {
      if (!isBoundedString(value, IMPORT_LIMITS.shortText)) return fail('the display name in this file is not valid');
      clean.name = value;
    } else if (key === 'consent') {
      if (typeof value !== 'boolean') return fail('the consent value in this file is not valid');
      clean.consent = value;
    } else if (key === 'consentAt') {
      if (!isIsoDate(value)) return fail('the consent date in this file is not valid');
      clean.consentAt = value;
    } else if (key === 'script') {
      if (!isBoundedString(value, IMPORT_LIMITS.scriptText)) return fail('the script in this file is not valid');
      clean.script = value;
    } else {
      const checked = validateCollection(value, IMPORT_ITEM_VALIDATORS[key]);
      if (!checked) return fail(`the ${key} in this file are not in the expected format`);
      clean[key] = checked;
    }
  }
  if (clean.consent === true
    && (!clean.profile || !clean.profile.name.trim() || !clean.consentAt)) {
    return fail('the consent record in this file is incomplete');
  }
  return { ok: true, data: clean };
}

/* Replace stored data in one step. A snapshot is taken first; if any
   write fails, the previous data is restored before returning false. */
function applyImportedData(data) {
  const snapshot = {};
  Object.keys(localStorage).filter((k) => k.startsWith('twin-'))
    .forEach((k) => { snapshot[k] = localStorage.getItem(k); });
  try {
    Object.keys(snapshot).forEach((k) => localStorage.removeItem(k));
    Object.entries(data).forEach(([key, value]) =>
      localStorage.setItem('twin-' + key, JSON.stringify(value)));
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
  /* Backend URL/token/session are session-only, but clearing everything
     must forget them too. */
  sessionSet(BACKEND_URL_KEY, '');
  sessionSet(BACKEND_TOKEN_KEY, '');
  sessionSet(BACKEND_SESSION_KEY, '');
  backendState.connected = false;
  backendState.health = null;
  backendState.metrics = null;
  backendState.sessionId = '';
  backendState.consentSubject = '';
  backendState.lastError = '';
  backendState.message = '';
  /* Empty markers only, so starter answers do not reappear after a clear. */
  store.set('kb', []);
  store.set('consent', false);
  editingNoteId = ''; editingKbId = '';
  liveState = { status: 'idle', meetingId: '', log: [] };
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
    create backend sessions. The URL and token are kept in this tab's session storage only —
    never in local storage, never in the JSON export, and forgotten when the tab closes or
    you clear all data. Without a tested connection this studio is a local preview only.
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
          placeholder="${backend.token ? 'Saved for this tab — leave blank to keep' : 'Paste the backend token'}">
        <p class="hint">Session storage only. Never exported.</p>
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
  /* Read the form into sessionStorage. A blank token field keeps the
     token already saved for this tab (it is never rendered back). */
  const saveBackendForm = () => {
    const urlInput = document.querySelector('#backend-url');
    const tokenInput = document.querySelector('#backend-token');
    const url = normalizeBackendUrl(urlInput ? urlInput.value : '');
    if (url === null) throw new Error('Enter a valid backend URL starting with https:// (or http:// for local testing)');
    if (!url) throw new Error('Enter the backend URL first');
    const typedToken = tokenInput ? tokenInput.value.trim() : '';
    const token = typedToken || sessionGet(BACKEND_TOKEN_KEY);
    if (!token) throw new Error('Enter the backend token first');
    if (!sessionSet(BACKEND_URL_KEY, url) || !sessionSet(BACKEND_TOKEN_KEY, token)) {
      throw new Error('Session storage is blocked — the connection cannot be kept for this tab');
    }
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
    sessionSet(BACKEND_TOKEN_KEY, '');
    sessionSet(BACKEND_SESSION_KEY, '');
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
      liveState = { status: 'idle', meetingId: '', log: [] };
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
  '/settings': { view: viewSettings, bind: bindSettings, title: 'Settings — Viswatra AI Twin' }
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
  const route = location.hash === '#main' ? '/' : (location.hash.replace(/^#/, '') || '/');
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
    liveState = { status: 'idle', meetingId: liveState.meetingId, log: [] };
  }
  currentRoute = route;
  const entry = ROUTES[route];
  main.innerHTML = entry ? entry.view() : viewNotFound();
  document.title = entry ? entry.title : 'Page not found — Viswatra AI Twin';
  document.querySelectorAll('nav a').forEach((a) => {
    const active = a.getAttribute('href') === '#' + route;
    a.classList.toggle('active', active);
    if (active) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  const nav = document.querySelector('#nav');
  const menu = document.querySelector('.menu');
  nav.classList.remove('open');
  menu.setAttribute('aria-expanded', 'false');
  menu.setAttribute('aria-label', 'Open menu');
  if (entry && entry.bind) entry.bind();
  window.scrollTo({ top: 0 });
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
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') closeMenu(true);
});

window.addEventListener('hashchange', render);
render();
