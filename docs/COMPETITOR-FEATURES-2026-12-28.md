# Competitor Features — implemented 2026-12-28

Companion to `COMPETITOR-REVERSE-ENGINEERING.md` (2026-12-27) and
`COMPETITOR-DEEPER-2026-12-28.md`. This round targeted the complaints
customers repeat about Tavus/HeyGen/Dupl/Otter/Fireflies and shipped
five offline, zero-credit features in `agent/src/meeting_toolkit.py`
(pure stdlib, deterministic, no provider SDK). Since main `c26ebff`,
the studio exposes action-item CSV, plain-text summary and usage forecast
alerts; remaining helpers are not integrated into the product.
Tests: `agent/tests/test_meeting_toolkit.py`.

## Fresh complaint evidence (web, 2026-12-28)

- **Export paywalls / lock-in.** Fireflies Free locks every file
  export (PDF/DOCX/SRT/CSV/JSON/MD/MP3) behind an upgrade modal and
  does not refund upload credits on delete; Otter free export is
  TXT/MP3 only with a 3-lifetime-import ceiling
  (https://finnlinnotes.com/reviews/fireflies-vs-otter-2026-free-plan-audit,
  https://www.globalpoetai.com/otter-ai-vs-fireflies-free-ai-notetaker-freelancers-privacy-test/).
- **Action items lose owners/dates.** Same-meeting tests: Otter
  generated no action items and dropped who sends what; Fireflies
  marked 3 of 4 actions "Unassigned", merged speakers, and varied
  its to-do count (5/7/5) across identical repeats
  (https://direktorium.org/otter-vs-fireflies/,
  https://toolfieldtest.com/2026/11/07/otter-vs-fireflies-noisy-meeting-test/).
- **Names/terms mangled.** Transcription errors cluster on proper
  nouns and domain terms (names spelled differently per tool;
  named-entity error rates several times the overall rate); a
  taught glossary/keyterm list is the standard fix
  (https://domer.io/blog/video-transcription-accuracy-complex-terminology,
  https://gregnote.com/blog/transcription-accuracy-tips,
  https://www.maximumthinking.com/essays/give-your-transcription-tool-a-glossary-before-the-call-star/).
- **Unpredictable bills.** HeyGen credit cost varies 5x by avatar
  generation on one plan, every regeneration re-charges, credits
  vanish on cancel/pause; Tavus Starter $59/mo + $0.37/min overage
  with per-replica training fees
  (https://agentcolumn.com/blog/ai-avatar-generators,
  https://toolgpa.com/compare/heygen-vs-tavus,
  https://toolverdict.org/guides/ai-avatars-2026-heygen-synthesia-did-tavus-compared/).
- **Consent delegated / litigated.** Unchanged from the deeper dive:
  Otter consent/voiceprint litigation, Dupl shifts recording-consent
  responsibility to the user, training-use opt-outs buried in terms
  (HeyGen trains on paid content until opt-out).

## Implemented (all in `agent/src/meeting_toolkit.py`)

### 1. Meeting summary export formats — no paywall, no lock-in
`action_items_to_csv` (task/owner/due/status; spreadsheet
formula-injection guarded; sensitive numbers redacted),
`transcript_to_srt` / `transcript_to_vtt` (speaker labels, VTT voice
tags + markup escaping, sequential timing fallback for untimed
turns, 42-char/2-line caption wrap), `action_items_to_ics`
(all-day events, day-before alarm, deterministic UIDs so re-import
updates instead of duplicating; undated/done items excluded), and
`summary_to_text` (WhatsApp/email-safe plain text with disclosure +
consent state at the top, so a forwarded summary stays honest).
Studio exports Markdown/JSON, action-item CSV and plain-text summary.
SRT/VTT/ICS are helper-only.

### 2. Action-item reminders
`reminder_schedule(action_items, today=..., lead_days=2)` buckets
open items overdue / due-today / due-soon / upcoming /
needs-review (undated or unparseable dates are flagged with the
reason, never dropped or guessed), flags unassigned owners, and
gives each item a `next_reminder_on`. `reminder_messages` drafts
per-owner reminder text with `auto_send: False` — a human sends,
matching the no-spam rule. Done items never remind.

### 3. Multilingual captions glossary
`Glossary`/`GlossaryTerm`: per-client canonical terms with known
STT mishearings plus Telugu/Hindi script forms. `keyterms()` merges
with the pipeline's built-in `STT_KEYTERMS` (deduped, capped) for
Deepgram keyterm boosting; `correct()` fixes only taught
mishearings (whole-phrase, longest-first, corrections reported);
`caption_cues()` returns timed, wrapped, glossary-corrected cues
with a per-cue language tag. `default_glossary()` seeds agency
vocabulary (Viswatra/Telugu/Hindi/quotation/WhatsApp/Hyderabad/
Bhimavaram mishearings). No machine translation is claimed or done.

### 4. Consent receipt
`build_consent_receipt(records, session_id=...)` from `ConsentRecord`
objects or stored dicts: every scope (meeting/notes/recording)
listed as granted / revoked / never-granted, with timestamps,
method, policy version, revocation instructions, no-training
statement, and subject as SHA-256 hash only (raw identifiers never
appear). A SHA-256 fingerprint detects accidental changes (`verify_consent_receipt`);
it is not a signature and cannot prove authenticity against deliberate
replacement.
`consent_receipt_to_text(..., language="en"|"te"|"hi")` renders the
plain-language receipt with a Telugu/Hindi disclosure line. This is
the sendable proof rivals don't give: Dupl delegates consent, Otter
is sued over it.

### 5. Usage forecast alerts
`forecast_usage(included_minutes, used_minutes, period_start,
period_end, today, daily_minutes=None,
overage_rate_inr_per_minute=None)`: burn rate = higher of
period-average and last-7-day average (errs early), projected total
/ overage (minutes and optional ₹), projected exhaustion date,
50/80/95% thresholds crossed, alert level
ok/watch/warning/critical/exhausted with a recommended action, and
an honest `confidence` (low under 3 days elapsed or zero usage —
no exhaustion date promised). Method is stated in the result.

## Wiring status and remaining work

- Notes finish (`agent/src/notes.py` consumers): attach CSV/ICS/text
  exports + consent receipt next to the existing JSON/Markdown.
- Studio `#/notes`: CSV/plain-text exports are wired; ICS/SRT/VTT remain
  helper-only.
- Pipeline STT setup: `default_glossary().keyterms(extra=STT_KEYTERMS)`
  plus per-client glossary from tenant config when that exists.
- Studio usage forecast (`assets/app.js` `usageForecast`) consumes the
  SaaS usage summary; daily history is not yet wired.
- Reminder job: daily `reminder_schedule` over open items →
  owner-approved send through existing notification channels.

## Honest limits

- The Python toolkit remains independently tested. Only the three
  studio features identified above are user-facing at this commit.
- Glossary correction is only as good as taught mishearings; it
  does not improve raw STT accuracy by itself (keyterm boosting
  helps at recognition time, unmeasured here).
- Forecast is linear; bursty usage can still surprise, which is why
  confidence and method are reported with every result.
- Consent receipt proves what the store recorded; it is not a
  legal opinion and does not replace the legal-pack approval gate.
