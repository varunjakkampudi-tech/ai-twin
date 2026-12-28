'use strict';
/* Viswatra AI Twin — live-session status helpers (audit 2026-12-28).
   Pure functions only: no DOM, no storage, no network. Loaded as a
   classic script before assets/app.js (see index.html) and exposed as
   window.TwinLive; unit-checked by qa/live-check.mjs.

   Honesty rules baked in here:
   - The phase is derived from the preview's own state machine
     (listening / thinking / speaking / paused). It is simulated-preview
     state, never live-agent telemetry, and the UI labels it as such.
   - Remaining minutes come from the plan preference saved in this
     browser minus locally recorded session seconds. Billing is not
     enabled, so this is a planning estimate, not a balance.
   - The per-minute figure is the provider-COGS planning rate from
     docs/BUDGET-PRICING.md (desktop rig). It is an owner-side cost
     estimate, never a client price and never billed from this page. */

window.TwinLive = (() => {
  const PHASES = {
    idle: { label: 'Not started', detail: 'Start the preview to rehearse the session flow.' },
    listening: { label: 'Listening', detail: 'Twin is listening — disclosure stays on screen.' },
    thinking: { label: 'Thinking', detail: 'Twin is preparing an answer from approved knowledge.' },
    speaking: { label: 'Speaking', detail: 'Twin is speaking — disclosure stays on screen.' },
    paused: { label: 'Paused', detail: 'Twin is paused — disclosure stays on screen.' },
    takeover: { label: 'Paused — human takeover', detail: 'A human has taken over; the twin is not speaking.' },
    stopped: { label: 'Stopped — emergency stop', detail: 'Emergency stop is latched; the twin is stopped.' }
  };

  /* Map the session status + in-session activity to one display phase.
     Paused/takeover/stopped always win over activity so the indicator
     can never claim "speaking" while a human has taken over. */
  function phaseFor(status, activity) {
    if (status === 'paused') return 'paused';
    if (status === 'takeover') return 'takeover';
    if (status === 'stopped') return 'stopped';
    if (status !== 'live') return 'idle';
    return activity === 'thinking' || activity === 'speaking' ? activity : 'listening';
  }

  const PLAN_MINUTES = { starter: 250, pro: 750, team: 2000 };
  const PLAN_LABELS = { starter: 'Starter', pro: 'Pro', team: 'Team' };
  /* Provider COGS planning rate, desktop rig (docs/BUDGET-PRICING.md). */
  const EST_COST_PER_MINUTE_INR = 5.6;

  const finiteSeconds = (value) => {
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? n : 0;
  };

  /* Usage estimate from locally recorded sessions. remainingMinutes is
     null when no plan preference is saved (never invent a balance). */
  function usage(planId, recordedSeconds, sessionSeconds) {
    const includedMinutes = PLAN_MINUTES[planId] || 0;
    const recordedMinutes = finiteSeconds(recordedSeconds) / 60;
    const sessionMinutes = finiteSeconds(sessionSeconds) / 60;
    const usedMinutes = recordedMinutes + sessionMinutes;
    return {
      planId: includedMinutes ? planId : '',
      planLabel: includedMinutes ? PLAN_LABELS[planId] : 'No plan preference',
      includedMinutes,
      recordedMinutes,
      sessionMinutes,
      usedMinutes,
      remainingMinutes: includedMinutes
        ? Math.max(0, includedMinutes - usedMinutes) : null,
      overMinutes: includedMinutes
        ? Math.max(0, usedMinutes - includedMinutes) : 0,
      sessionCostInr: sessionMinutes * EST_COST_PER_MINUTE_INR,
      usedCostInr: usedMinutes * EST_COST_PER_MINUTE_INR,
      costPerMinuteInr: EST_COST_PER_MINUTE_INR
    };
  }

  const formatMinutes = (minutes) => {
    if (minutes === null || minutes === undefined) return '—';
    const rounded = Math.round(minutes * 10) / 10;
    return `${Number.isInteger(rounded) ? rounded : rounded.toFixed(1)} min`;
  };
  const formatCostInr = (value) => `₹${(Number(value) || 0).toFixed(2)}`;

  /* ---------- Participant consent ---------- */
  const CONSENT_STATES = ['pending', 'given', 'declined'];
  const MAX_PARTICIPANTS = 50;
  const EMAIL_RE = /[^\s<>,;]+@[^\s<>,;]+\.[^\s<>,;]+/;

  /* Parse "Name <email>", "email" or "Name" lines (comma/semicolon/newline
     separated) into participant records. New participants always start
     as consent pending with disclosure not sent — never assumed given. */
  function parseParticipants(text) {
    const seen = new Set();
    const participants = [];
    for (const raw of String(text || '').split(/[\n;,]+/)) {
      const entry = raw.trim();
      if (!entry) continue;
      const emailMatch = entry.match(EMAIL_RE);
      const email = emailMatch ? emailMatch[0].toLowerCase() : '';
      const name = entry.replace(EMAIL_RE, '').replace(/[<>()]/g, '')
        .replace(/\s+/g, ' ').trim().slice(0, 120);
      const key = email || name.toLowerCase();
      if (!key || seen.has(key)) continue;
      seen.add(key);
      participants.push({
        name: name || email, email, consent: 'pending', disclosureSent: false
      });
      if (participants.length >= MAX_PARTICIPANTS) break;
    }
    return participants;
  }

  /* Coerce stored/imported participant data into the safe shape; anything
     unrecognised becomes pending (fail closed, never "given"). */
  function normalizeParticipants(value) {
    if (!Array.isArray(value)) return [];
    return value.slice(0, MAX_PARTICIPANTS)
      .filter((p) => p && typeof p === 'object')
      .map((p) => ({
        name: String(p.name || p.email || 'Participant').slice(0, 120),
        email: typeof p.email === 'string' ? p.email.slice(0, 200) : '',
        consent: CONSENT_STATES.includes(p.consent) ? p.consent : 'pending',
        disclosureSent: p.disclosureSent === true
      }));
  }

  function participantSummary(value) {
    const list = normalizeParticipants(value);
    const summary = {
      total: list.length, given: 0, pending: 0, declined: 0, disclosureSent: 0
    };
    for (const p of list) {
      summary[p.consent] += 1;
      if (p.disclosureSent) summary.disclosureSent += 1;
    }
    summary.allGiven = summary.total > 0 && summary.given === summary.total;
    summary.anyDeclined = summary.declined > 0;
    return summary;
  }

  return {
    PHASES, phaseFor, PLAN_MINUTES, PLAN_LABELS, EST_COST_PER_MINUTE_INR,
    usage, formatMinutes, formatCostInr,
    CONSENT_STATES, MAX_PARTICIPANTS,
    parseParticipants, normalizeParticipants, participantSummary
  };
})();
