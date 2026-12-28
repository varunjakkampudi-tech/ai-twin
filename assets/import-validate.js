'use strict';
/* Viswatra AI Twin — strict import validation extracted from app.js
   (move-don't-rewrite). Pure functions only: no DOM, no storage, no network.
   PLATFORMS / NOTE_TYPES come from assets/content.js and are read at call
   time. Loaded before assets/app.js (see index.html). */

/* Only these keys are ever exported or accepted on import. Anything else
   in browser storage — including anything credential-like — is never
   written out or read in. */
const EXPORT_KEYS = ['profile', 'name', 'consent', 'consentAt', 'meetings', 'notes', 'script', 'kb', 'renders', 'sessions'];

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
  /* Optional mode/template/invite/link/participants mirror what the
     meeting form saves today, so an export re-imports cleanly.
     Participants are bounded and consent fails closed to pending. */
  meetings: (m) => {
    if (!isPlainObject(m)
      || !hasExactKeys(m, ['id', 'platform', 'when', 'client', 'goal', 'agenda', 'createdAt'],
        ['mode', 'template', 'invite', 'link', 'participants'])
      || !isValidId(m.id) || !PLATFORMS.includes(m.platform)
      || !isBoundedString(m.when, 64) || !isBoundedString(m.client, IMPORT_LIMITS.shortText)
      || !isBoundedString(m.goal, IMPORT_LIMITS.mediumText)
      || !isBoundedString(m.agenda, IMPORT_LIMITS.longText)
      || !isIsoDate(m.createdAt)
      || (m.mode !== undefined && !isBoundedString(m.mode, 64))
      || (m.template !== undefined && !isBoundedString(m.template, 64))
      || (m.invite !== undefined && !isBoundedString(m.invite, IMPORT_LIMITS.longText))
      || (m.link !== undefined && !isBoundedString(m.link, IMPORT_LIMITS.mediumText))) return null;
    let participants;
    if (m.participants !== undefined) {
      if (!Array.isArray(m.participants) || m.participants.length > 50) return null;
      participants = [];
      for (const participant of m.participants) {
        if (!isPlainObject(participant)
          || !hasExactKeys(participant, ['name', 'email', 'consent', 'disclosureSent'])
          || !isBoundedString(participant.name, 120)
          || !isBoundedString(participant.email, 200)
          || !['pending', 'given', 'declined'].includes(participant.consent)
          || typeof participant.disclosureSent !== 'boolean') return null;
        participants.push({
          name: participant.name, email: participant.email,
          consent: participant.consent, disclosureSent: participant.disclosureSent
        });
      }
    }
    const clean = {
      id: m.id, platform: m.platform, when: m.when, client: m.client,
      goal: m.goal, agenda: m.agenda, createdAt: m.createdAt
    };
    if (m.mode !== undefined) clean.mode = m.mode;
    if (m.template !== undefined) clean.template = m.template;
    if (m.invite !== undefined) clean.invite = m.invite;
    if (m.link !== undefined) clean.link = m.link;
    if (participants !== undefined) clean.participants = participants;
    return clean;
  },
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

function hasDangerousNested(value, depth) {
  if (depth > 8) return true;
  if (Array.isArray(value)) return value.some((v) => hasDangerousNested(v, depth + 1));
  if (isPlainObject(value)) return Object.entries(value).some(([k, v]) =>
    ['__proto__','constructor','prototype'].includes(k) ||
    /pass|secret|token|credential|api[-_]?key/i.test(k) || hasDangerousNested(v, depth + 1));
  return typeof value === 'string' && /(bearer\s+\S+|re_[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{8,})/.test(value);
}
function validateImportData(parsed) {
  if (hasDangerousNested(parsed, 0)) return { ok: false, reason: 'the file contains fields that must never be stored here' };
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

