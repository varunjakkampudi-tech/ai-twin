# ADR 0001 — Disclosed AI representative only

Date: 2026-12-28 · Status: accepted

## Context
AI Twin joins scheduled client meetings, studio content and training as a
representative. Undisclosed use would deceive participants and destroy
trust in the brand.

## Decision
Every session carries a persistent disclosure banner and a spoken/written
disclosure first. AI Twin is never used for impersonation, interviews or
undisclosed calls, never commits on pricing/deadlines/contracts in a
meeting, and a human can take over at any time (ADR 0003). Consent is
recorded before a session and is revocable, with local data deletion.

## Consequences
Features that would hide the AI nature (undisclosed voice/face cloning,
interview mode) are out of scope regardless of technical feasibility.
Guardrails, consent gates and disclosure checks are release blockers.
