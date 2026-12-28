# Competitor issues → AI Twin fix (reverse engineering)

| Industry issue (Dupl/Otter/Read/HeyGen/Tavus/Anam/Beyond/Sarvam) | AI Twin fix in code |
|---|---|
| Awkward latency, overlapping speech | Per-stage latency tracking, interruption handling, endpointing tuned, median/P95 gates, honest measured numbers |
| Lip-sync drift, frozen avatar | Provider health + fail-closed degraded notification; stock face labelled, clone final step with regression |
| Hallucinated business facts | Approved-knowledge-only answers, unknown → follow-up, prompt-injection adversarial tests |
| Accidental pricing/contract commitments | Hard guardrail: no pricing in meetings, requirements captured for written follow-up |
| Unauthorised recording / consent | Consent-first, participant consent + revocation receipt, disclosure invariant, agent-only ack, emergency stop |
| Surprise overage bills | Session + monthly caps fail-closed, cost ledger, usage threshold notification, per-minute COGS model |
| Meeting join failures / platform policy | OBS supervised rig first, native bot only with consent gates, meeting-link validation hardening |
| Notes nobody acts on | Requirement OS: structured brief → proposal outline, tasks, CRM export, follow-up draft for approval |
| English-only / weak regional language | Telugu/Hindi/English switching, keyterm boosting, language guardrails |
| Generic avatar, no workflow moat | Disclosed representative + requirement capture + INR agency pricing; moat is workflow, not face |
| Takeover that doesn't stop the bot | Operator-only control, bound command_id ack, split takeover/revocation ack, honest agent-pending state |
| Data leakage across tenants | Tenant isolation, encrypted at rest, RBAC, hashed cache keys, env-leak gate, audit chain |

Positioning: disclosed AI business representative for Indian agencies —
attends approved meetings, answers from authorised knowledge, captures
requirements, prepares follow-ups under human supervision. Not a cheap
transcription tool; not an undisclosed impersonator.
