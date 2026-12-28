# Privacy Policy — AI Twin

> **TEMPLATE — not lawyer-approved, not published.** Fill every
> `[PLACEHOLDER]`, owner-approve, and obtain legal review before this
> page goes live. See `docs/LEGAL-DPDP.md`.

**Effective date:** [DATE] · **Version:** [1.0]
**Operator:** [LEGAL ENTITY NAME], [REGISTERED ADDRESS], India
("AI Twin", "we", "us").
**Grievance Officer:** [NAME], [GRIEVANCE EMAIL], [PHONE — business number only]

## 1. What AI Twin is

AI Twin is a disclosed AI representative for scheduled business
meetings, studio content, and training. Every session identifies
itself as an AI representative (on-screen banner and spoken/written
disclosure). AI Twin is never used to impersonate a person
undisclosed, and never for job interviews.

## 2. Personal data we process

| Category | Examples | Why |
|---|---|---|
| Account data | Name, email, workspace, role | Sign-in (email OTP / OIDC), workspace access |
| Billing data | Plan, invoices, payment status (card/UPI details stay with the payment provider; we never store them) | Subscriptions, GST invoicing |
| Twin setup data | Display name, role, languages, approved knowledge, scripts | Configuring your AI representative |
| Likeness/voice data | Face/voice samples you provide for your twin, consent record | Rendering your twin, only with your explicit consent |
| Meeting data | Audio/transcript, notes, requirements, action items | Running the meeting and producing notes for you |
| Usage data | Minutes used, session timestamps, provider usage counters | Metering, cost caps, abuse prevention |
| Technical data | IP address, device/browser, error logs (no secrets, no meeting content in logs) | Security, reliability |

We do not sell personal data. We do not use your meeting content,
likeness, or voice to train models, and we configure our AI providers
with training opt-outs where available (see §6).

## 3. Consent and lawful basis

We process personal data with your consent (account creation, twin
likeness/voice, meeting participation) and for legitimate uses
permitted under the Digital Personal Data Protection Act, 2023
("DPDP Act"), such as performing the service you requested, security,
and legal compliance. The consent notice shown before a twin is
created or a meeting starts describes the specific data and purpose
(`consent-notice.md`). You may withdraw consent at any time from
settings or by contacting us; withdrawal stops future processing and
triggers erasure as described in §7, without affecting processing
already lawfully done.

Meeting participants who are not account holders are informed in the
invite and at session start that an AI representative is present and
that notes/transcription may be produced for the meeting owner.
Participants may ask the host to stop the session or contact us about
their data (§8).

## 4. How we use data

- Provide meetings, notes, and studio features you request.
- Meter minutes, enforce plan limits, bill and invoice.
- Secure accounts (OTP/OIDC sign-in, rate limits, audit logs).
- Support, grievance handling, and legal compliance.
- Improve reliability using aggregated, de-identified statistics only.

## 5. Who can see your data

Your workspace members according to their roles (owner/admin/operator/
member). Our staff access is limited, logged, and only for support,
security, or legal reasons. Meeting notes belong to the workspace that
created them; other customers cannot access them.

## 6. Service providers (processors)

We use vetted providers for: cloud hosting [PROVIDER, REGION], real-time
media [PROVIDER], avatar rendering [PROVIDER], speech-to-text
[PROVIDER], text-to-speech [PROVIDER], language model [PROVIDER],
transactional email [PROVIDER], and payments [PROVIDER]. Each processes
data only on our instructions under contract. Some providers may
process data outside India; we disclose the current list at
[SUBPROCESSOR URL] and check DPDP cross-border restrictions before
adding a provider or country. Face/voice samples are uploaded to the
avatar/voice provider only after your consent and after training
opt-out is confirmed for the account.

## 7. Retention and erasure

- Meeting notes/transcripts: retained until you delete them or the
  workspace retention period expires (default [30] days for session
  data), whichever is earlier.
- Likeness/voice data: until consent is withdrawn or the twin is
  deleted; we then delete our copies and request provider deletion.
- Account data: until account deletion, then erased/anonymised.
- Billing/invoice records: retained as required by Indian tax law
  ([8] years), even after account deletion.
- Backups: encrypted, rotated ([14] daily copies), and purged on the
  same schedule; deleted data disappears from backups as they rotate.

## 8. Your rights (DPDP Act)

You may request: a summary of your personal data and processing,
correction of inaccurate data, erasure, grievance redressal, and
nomination of another person to exercise rights if you die or become
incapacitated. Use in-product export/delete where available, or write
to [GRIEVANCE EMAIL]. We respond within [7] days and resolve within
[30] days, or explain why a legal exception applies. If unresolved,
you may complain to the Data Protection Board of India.

## 9. Children

AI Twin is for users aged 18 and above. We do not knowingly process
personal data of children. If you believe a child has provided data,
contact us and we will delete it.

## 10. Security

Encryption in transit (TLS) and at rest for stored records, hashed
sign-in codes and session tokens, tenant isolation, least-privilege
access, audit logging, and tested backups. No system is perfectly
secure; if a personal data breach occurs we will notify the Data
Protection Board of India and affected users as required by the DPDP
Act, without delay.

## 11. Changes

We will post changes here with a new version/effective date and notify
workspace owners by email for material changes before they take effect.

**Contact:** [SUPPORT EMAIL] · [LEGAL ENTITY NAME], [ADDRESS]

## Feedback and retention
Feedback is deleted with the account. Telemetry, expired bookings and delivered outbox events are purged after retention; dead-letter events are kept for operator action. Invoices are retained anonymised as tax law requires.
