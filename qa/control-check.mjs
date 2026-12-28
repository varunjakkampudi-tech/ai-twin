#!/usr/bin/env node
/* Behavioural check for assets/control.js (takeover / emergency-stop
   contract, docs/adr/0003-takeover-control.md). Loads the classic script
   in a vm context and exercises ack parsing, fallback mapping and the
   persistent emergency-stop latch shape.
   Run: node qa/control-check.mjs   (exit 1 on any failure) */
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const src = readFileSync(new URL('../assets/control.js', import.meta.url), 'utf8');
const ctx = vm.createContext({});
vm.runInContext(src + '\n;globalThis.__ctl = { CONTROL_ACTIONS, controlRequest,'
  + ' controlFallback, interpretControlAck, makeEmergencyStop, parseEmergencyStop };', ctx);
const ctl = ctx.__ctl;

let pass = 0, fail = 0;
const check = (name, cond) => { console.log(`${cond ? 'PASS' : 'FAIL'}  ${name}`); cond ? pass++ : fail++; };

check('actions are takeover/resume/emergency_stop',
  JSON.stringify(ctl.CONTROL_ACTIONS) === '["takeover","resume","emergency_stop"]');
check('controlRequest carries action+source',
  ctl.controlRequest('takeover').action === 'takeover'
  && ctl.controlRequest('takeover').source === 'studio');
check('fallback takeover -> event + paused',
  ctl.controlFallback('takeover').eventType === 'takeover_requested'
  && ctl.controlFallback('takeover').transitionTo === 'paused');
check('fallback resume -> event + active',
  ctl.controlFallback('resume').eventType === 'resume_requested'
  && ctl.controlFallback('resume').transitionTo === 'active');
check('fallback emergency -> event + terminated',
  ctl.controlFallback('emergency_stop').eventType === 'emergency_stop_requested'
  && ctl.controlFallback('emergency_stop').transitionTo === 'terminated');
check('fallback unknown action -> null', ctl.controlFallback('bogus') === null);

const full = ctl.interpretControlAck('takeover',
  { acknowledged: true, agent_acknowledged: true, state: 'takeover' });
check('full ack: backend + agent', full.acknowledged && full.agentAcknowledged);
const backendOnly = ctl.interpretControlAck('takeover', { acknowledged: true });
check('backend-only ack is not agent ack',
  backendOnly.acknowledged && !backendOnly.agentAcknowledged
  && backendOnly.detail.includes('agent ack pending'));
const agentVocab = ctl.interpretControlAck('takeover',
  { type: 'takeover_ack', takeover: true, state: 'takeover' });
check('agent takeover_ack vocabulary accepted',
  agentVocab.acknowledged && agentVocab.agentAcknowledged);
check('empty response is unacknowledged',
  !ctl.interpretControlAck('takeover', {}).acknowledged
  && !ctl.interpretControlAck('takeover', null).acknowledged);
check('resume ack via state', ctl.interpretControlAck('resume', { state: 'resumed' }).acknowledged);
check('emergency ack via state',
  ctl.interpretControlAck('emergency_stop', { state: 'terminated' }).acknowledged);
check('wrong-state response is unacknowledged',
  !ctl.interpretControlAck('takeover', { state: 'active' }).acknowledged);

const latch = ctl.makeEmergencyStop('session-1', '2026-12-28T00:00:00.000Z');
check('latch round-trips', JSON.stringify(ctl.parseEmergencyStop(latch)) === JSON.stringify(latch));
check('inactive/missing latch -> null',
  ctl.parseEmergencyStop(null) === null
  && ctl.parseEmergencyStop({ active: false }) === null
  && ctl.parseEmergencyStop('yes') === null);
check('latch fields coerced to strings',
  ctl.parseEmergencyStop({ active: true, sessionId: 7 }).sessionId === '');

console.log(`${pass}/${pass + fail} control checks passed`);
process.exit(fail ? 1 : 0);
