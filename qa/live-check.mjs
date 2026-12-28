#!/usr/bin/env node
/* Behavioural check for assets/live-status.js (live phase, remaining
   minutes / estimated cost, participant consent parsing).
   Run: node qa/live-check.mjs   (exit 1 on any failure) */
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const src = readFileSync(new URL('../assets/live-status.js', import.meta.url), 'utf8');
const ctx = vm.createContext({ window: {} });
vm.runInContext(src, ctx);
const live = ctx.window.TwinLive;

let pass = 0, fail = 0;
const check = (name, cond) => { console.log(`${cond ? 'PASS' : 'FAIL'}  ${name}`); cond ? pass++ : fail++; };

check('phases cover listening/thinking/speaking/paused',
  ['listening', 'thinking', 'speaking', 'paused']
    .every((p) => live.PHASES[p] && live.PHASES[p].label));
check('live + no activity -> listening', live.phaseFor('live', '') === 'listening');
check('live + thinking -> thinking', live.phaseFor('live', 'thinking') === 'thinking');
check('live + speaking -> speaking', live.phaseFor('live', 'speaking') === 'speaking');
check('paused wins over speaking', live.phaseFor('paused', 'speaking') === 'paused');
check('takeover wins over speaking', live.phaseFor('takeover', 'speaking') === 'takeover');
check('stopped wins over thinking', live.phaseFor('stopped', 'thinking') === 'stopped');
check('idle/unknown -> idle',
  live.phaseFor('idle', 'speaking') === 'idle' && live.phaseFor('bogus', '') === 'idle');

const usage = live.usage('starter', 3600, 600);
check('starter includes 250 minutes', usage.includedMinutes === 250);
check('used = recorded + session minutes', usage.usedMinutes === 70);
check('remaining = included - used', usage.remainingMinutes === 180);
check('session cost uses COGS planning rate',
  Math.abs(usage.sessionCostInr - 56) < 0.001 && usage.costPerMinuteInr === 5.6);
check('no plan -> remaining is null, never invented',
  live.usage('', 3600, 0).remainingMinutes === null
  && live.usage('bogus', 0, 0).planLabel === 'No plan preference');
check('over-plan usage clamps remaining at 0 and reports overage',
  live.usage('starter', 250 * 60 + 600, 0).remainingMinutes === 0
  && live.usage('starter', 250 * 60 + 600, 0).overMinutes === 10);
check('negative/garbage seconds are ignored',
  live.usage('pro', -50, 'x').usedMinutes === 0);
check('formatMinutes / formatCostInr',
  live.formatMinutes(180) === '180 min' && live.formatMinutes(null) === '—'
  && live.formatCostInr(56) === '₹56.00');

const parsed = live.parseParticipants(
  'Asha Rao <asha@example.com>\nbala@example.com, Asha Rao <asha@example.com>\nChitra');
check('participants parsed and de-duplicated', parsed.length === 3);
check('new participants start pending, disclosure not sent',
  parsed.every((p) => p.consent === 'pending' && p.disclosureSent === false));
check('participant name/email extracted',
  parsed[0].name === 'Asha Rao' && parsed[0].email === 'asha@example.com'
  && parsed[2].name === 'Chitra' && parsed[2].email === '');
check('empty participant text -> empty list', live.parseParticipants('  \n ').length === 0);

const summary = live.participantSummary([
  { name: 'A', email: '', consent: 'given', disclosureSent: true },
  { name: 'B', email: '', consent: 'pending', disclosureSent: true },
  { name: 'C', email: '', consent: 'declined', disclosureSent: false },
  { name: 'D', email: '', consent: 'yes-please', disclosureSent: 'yes' }
]);
check('summary counts each consent state',
  summary.total === 4 && summary.given === 1 && summary.pending === 2
  && summary.declined === 1 && summary.disclosureSent === 2);
check('unknown consent coerced to pending (fail closed)',
  live.normalizeParticipants([{ name: 'X', consent: 'given-ish' }])[0].consent === 'pending');
check('allGiven / anyDeclined flags',
  live.participantSummary([{ name: 'A', consent: 'given' }]).allGiven === true
  && summary.anyDeclined === true && summary.allGiven === false);

console.log(`${pass}/${pass + fail} live-status checks passed`);
process.exit(fail ? 1 : 0);
