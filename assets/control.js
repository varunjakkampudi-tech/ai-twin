'use strict';
/* Viswatra AI Twin — human takeover / emergency-stop control contract.
   Pure helpers only: no DOM, no storage, no network. Loaded as a classic
   script before assets/app.js (see index.html); unit-checked by
   qa/control-check.mjs. Decision record: docs/adr/0003-takeover-control.md.

   Preferred backend contract (authenticated, owner-scoped):
     POST /v1/sessions/{session_id}/control
     { "action": "takeover" | "resume" | "emergency_stop",
       "source": "studio" }
     -> 200 { "acknowledged": true, "action": ..., "state": ...,
              "agent_acknowledged": true|false, "session_id": ... }
   "acknowledged" means the backend recorded the command; only
   "agent_acknowledged" means the live agent confirmed it stopped/resumed.
   Until that endpoint is deployed the studio falls back to the existing
   session event + lifecycle transition endpoints and reports the ack as
   backend-recorded / agent-pending — it never claims the agent stopped. */

const CONTROL_ACTIONS = ['takeover', 'resume', 'emergency_stop'];

const controlRequest = (action) => ({
  action,
  type: action,
  source: 'studio'
});

/* Existing-endpoint fallback used only when /control returns 404/405. */
const controlFallback = (action) => ({
  takeover: { eventType: 'takeover_requested', transitionTo: 'paused' },
  resume: { eventType: 'resume_requested', transitionTo: 'active' },
  emergency_stop: { eventType: 'emergency_stop_requested', transitionTo: 'terminated' }
}[action] || null);

/* Normalise a /control response into an honest ack state. Accepts the
   documented field names plus the agent's takeover_ack vocabulary
   (state: "takeover" | "resumed") so either side can ship first. */
function interpretControlAck(action, response) {
  const body = (response && typeof response === 'object') ? response : {};
  const state = typeof body.state === 'string' ? body.state
    : typeof body.status === 'string' ? body.status : '';
  const agentAck = body.agent_acknowledged === true
    || body.agent_ack === true
    || body.type === 'takeover_ack';
  const acknowledged = body.acknowledged === true || body.ack === true
    || body.ok === true || agentAck
    || (action === 'takeover' && (state === 'takeover' || body.takeover === true))
    || (action === 'resume' && (state === 'resumed' || state === 'active'))
    || (action === 'emergency_stop'
      && (state === 'terminated' || state === 'emergency_stopped'
        || body.emergency_stopped === true));
  return {
    acknowledged,
    agentAcknowledged: agentAck,
    state,
    detail: acknowledged
      ? (agentAck ? 'agent acknowledged' : 'backend acknowledged; agent ack pending')
      : 'not acknowledged'
  };
}

/* Persistent emergency-stop latch (stored by app.js in localStorage so it
   survives reload/navigation; never exported, never imported). A latch for
   a different backend session still blocks the local preview — fail closed
   — but is reported as belonging to that earlier session. */
function makeEmergencyStop(sessionId, atISO) {
  return { active: true, sessionId: sessionId || '', at: atISO || '' };
}
function parseEmergencyStop(value) {
  if (!value || typeof value !== 'object' || value.active !== true) return null;
  return {
    active: true,
    sessionId: typeof value.sessionId === 'string' ? value.sessionId : '',
    at: typeof value.at === 'string' ? value.at : ''
  };
}
