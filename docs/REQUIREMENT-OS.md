# Client Requirement OS

The killer feature agreed with the external reviewer: every disclosed
meeting ends as a structured client brief, not a transcript dump.

## What it produces (deterministic, offline, zero provider credits)

From meeting notes/transcript (`agent/src/requirement_os.py`):
scope, budget mentions + parsed INR amount, timeline mentions,
decision-maker, objections, approvals, next actions, open questions,
evidence-weighted confidence (0–100) and human-review flags.
Budget/timeline are captured for owner review — the twin never commits
on price or dates.

Outputs: proposal outline (agency-template sections), follow-up draft,
task list (team + owner-review), CRM export JSON
(`ai-twin.crm-export/v1`, vendor-neutral).

## Agency templates

`web`, `ads`, `branding`, `support` — scope keywords, discovery
questions (wired into the agent prompt), proposal sections.
Auto-detected from transcript, or set `AGENCY_TEMPLATE`.

## Meeting modes wired end-to-end

`MEETING_MODE=listen|participate|present` (agent config → system
prompt), studio meeting form mode + template selects, saved-meeting
labels. Listen mode speaks only disclosure/escalation.

## Calendar pre-brief

Paste invite text in studio (or `POST /v1/prebrief`): title, attendees,
platform, agenda, template and language detected; rendered brief keeps
disclosure + never-commit rules.

## Meeting memory search

`POST /v1/memory/search` over the owner's encrypted backend notes
(decrypted server-side, owner-scoped, ranked, redacted snippets).
Studio notes search + Requirement OS panel generate brief/.md/CRM JSON
from captured notes locally.

## Backend API

- `POST /v1/brief` `{transcript|from_notes, client, template}` →
  brief + proposal outline + follow-up draft + tasks + CRM export
- `POST /v1/memory/search` `{query}` → ranked results
- `POST /v1/prebrief` `{invite_text, mode}` → rendered pre-brief

All authenticated, owner-scoped, rate-limited like the rest of `/v1`.
