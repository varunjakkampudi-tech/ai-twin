# ADR 0005 — Branches and CI

Date: 2026-12-28 · Status: accepted

## Context
One operator, several parallel work streams, and paid provider credits
that CI must never burn.

## Decision
Only `main` (production) and `develop` (work) exist. The single required
status check is the `validate` job in `.github/workflows/ci.yml`;
actions are pinned to full commit SHAs, the job is read-only and every
step runs offline/fail-closed (no secrets, no provider calls). Push runs
on `main`/`develop` are never cancelled — they are the exact-head
evidence branch protection relies on. Details: `docs/CI-PROTECTION.md`.

## Consequences
New quality gates (lint, typecheck, SBOM freshness, ops tests) are added
as steps in the same `validate` job rather than new required checks, so
branch protection never needs re-wiring for them.
