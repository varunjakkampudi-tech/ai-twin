# ADR 0003 — Takeover / emergency-stop control contract

Date: 2026-12-28 · Status: accepted

## Context
Human takeover must stop the twin immediately and honestly: the operator
needs to know whether the backend recorded the command and, separately,
whether the live agent confirmed it stopped. The agent already accepts
authorised `{"type":"takeover"|"resume"}` room data messages and replies
`takeover_ack`; the studio previously only posted a `takeover_requested`
event and could not show an ack state. Emergency stop must also survive
a browser reload.

## Decision
Preferred backend contract (authenticated, owner-scoped):

    POST /v1/sessions/{session_id}/control
    { "action": "takeover" | "resume" | "emergency_stop", "source": "studio" }
    -> 200 { "acknowledged": true, "action": ..., "state": ...,
             "agent_acknowledged": true|false, "session_id": ... }

- The studio halts locally first, immediately, never waiting on the
  network, then sends the command and shows the ack state
  (sending / backend acknowledged, agent ack pending / agent
  acknowledged / unacknowledged / local only).
- Until `/control` is deployed, a 404/405 falls back to the existing
  endpoints: `POST .../events` (`takeover_requested` /
  `resume_requested` / `emergency_stop_requested`) plus
  `POST .../transition` (`paused` / `active` / `terminated`). That ack is
  reported as backend-recorded with agent ack pending — never as the
  agent having stopped.
- Resume is fail-closed: with a backend session the twin resumes locally
  only after acknowledgement. Manual pause is a separate state and can
  never resume a takeover.
- Emergency stop latches in localStorage (`twin-emergencyStop`) across
  reload/navigation, blocks start/resume, is never exported or imported
  (import preserves it), and is cleared only by an explicit operator
  confirmation or clearing all local data.
- Taking over an external Zoom/Teams/Meet call still needs the agent
  data channel / OBS bridge; the studio says so instead of implying
  otherwise.

## Consequences
Backend work should implement `/control` to this contract (including
forwarding to the agent and surfacing its `takeover_ack` as
`agent_acknowledged`); the studio needs no change when it lands.
`qa/control-check.mjs` pins the ack-parsing behaviour.
