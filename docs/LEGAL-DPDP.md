# Legal & DPDP pack — AI Twin

Status: **templates and preparation only. Nothing here is
lawyer-approved, filed, or published.** These drafts exist so the owner
(Varun) can self-approve the product wording and take the pack to a
lawyer when company registration / public launch makes that necessary.
Muse acts as reviewer/preparer, never as a licensed lawyer, and no
document here claims human legal sign-off.

## Templates in this pack

| Document | File | Purpose |
|---|---|---|
| Privacy policy | `docs/legal/privacy-policy.md` | What personal data we process, why, rights, retention, grievance contact |
| Terms of service | `docs/legal/terms.md` | Account, acceptable use, disclosed-AI rules, billing, liability |
| Data processing addendum | `docs/legal/dpa.md` | B2B customer (controller/fiduciary) ↔ AI Twin (processor) terms |
| Consent notice | `docs/legal/consent-notice.md` | Point-of-consent notice for twin owners and meeting participants |

Every template uses `[PLACEHOLDER]` fields (legal entity name, address,
grievance officer, domain, dates). Placeholders are filled only when
the entity exists and the owner approves the final text. Until then
these files must not be published as live legal pages.

## Product facts the law has to match (verified behaviour)

- **Disclosed AI, always.** Persistent banner + spoken/written
  disclosure; never impersonation, never interviews, never undisclosed
  calls (`docs/adr/0001-disclosed-only.md`). Legal text must promise
  exactly this and nothing weaker.
- **No pricing/deadline/contract commitments by the twin** in meetings;
  requirements are recorded for written human follow-up.
- **Consent-first, revocable.** Twin likeness/voice use needs recorded
  consent with scope + expiry; revocation blocks sessions and triggers
  deletion workflow. Human takeover is always available.
- **Data minimisation in code:** hashed OTP codes/session tokens,
  encrypted notes, retention cleanup (default 30 days for session
  data), account export + deletion, training opt-out by default,
  provider keys server-side only.
- **Standalone brand** until the owner re-adds AI Twin under the parent
  brand: legal pages carry the AI Twin entity placeholders only.

## India DPDP alignment (design targets, verify at launch)

The Digital Personal Data Protection Act, 2023 (DPDP Act) is the
primary framework, alongside the IT Act/SPDI Rules where still
applicable, consumer protection law for paid plans, and GST law for
invoicing. DPDP commencement/rules are phased — **re-verify which
provisions and rules are in force on the launch date**; this pack is
written to the Act's core duties:

- **Roles:** the customer/workspace is typically the Data Fiduciary for
  meeting content; AI Twin acts as Data Processor for that content and
  as Data Fiduciary for account/billing data. The DPA template states
  this split explicitly.
- **Consent:** free, specific, informed, unambiguous, by clear
  affirmative action; notice in plain language (English + available
  Indian languages on request — Telugu/Hindi first for our users)
  describing data, purpose, and how to withdraw. Withdrawal as easy as
  giving consent; processing stops and data is erased unless another
  law requires retention.
- **Purpose limitation & minimisation:** collect only what the meeting
  product needs; no sale of personal data; no model training on
  customer content by default (provider opt-outs verified per vendor,
  `docs/PROVIDERS.md`).
- **Rights of Data Principals:** access summary, correction, erasure,
  grievance redressal, nomination. Templates give a named grievance
  contact and response timelines; the product must actually support
  export/delete before these are promised publicly.
- **Children:** service is for adults/business use; no knowing
  processing of under-18 data without verifiable guardian consent —
  terms set 18+ and the pilot invites adults only.
- **Breach:** notify the Data Protection Board of India and affected
  Data Principals as required, without delay; internal runbook owner
  and templates to be added before public launch.
- **Retention/erasure:** erase when purpose is served or consent is
  withdrawn, unless retention is legally required (e.g. tax/invoice
  records). Retention schedule in the privacy template must match the
  ops defaults (`OPS_RETENTION_DAYS`, notes retention).
- **Cross-border:** AI providers may process data outside India;
  disclose categories/countries in the privacy policy, keep DPAs with
  each provider, and check the government's restricted-country list at
  launch. Prefer India-region hosting where the stack allows
  (`docs/MULTIUSER-PRODUCT.md` §6).
- **Biometric/likeness data:** face/voice clones are sensitive in
  practice even where DPDP has no separate "sensitive" tier: explicit
  separate consent, provider training opt-out before upload, deletion
  on revocation including provider-side deletion requests, never used
  for identification of third parties.

## Other India launch items (checklist, not advice)

- [ ] Entity + GST registration decided/complete before charging
      (company registration is prep-only until the owner confirms
      structure; moonlighting/employment-contract review before filing
      or trading — never promise zero risk).
- [ ] Razorpay KYC in the entity's name; GST invoicing configured
      (`docs/RESEND-RAZORPAY-SETUP.md`).
- [ ] Refund/cancellation policy published and matching behaviour.
- [ ] Grievance officer named with a monitored email (IT Rules /
      consumer expectations for Indian online services).
- [ ] Provider DPAs + training opt-outs on file per vendor
      (avatar, TTS, STT, LLM, LiveKit, email, payments).
- [ ] Meeting-recording consent: host/participant notice in invites,
      disclosure script, and consent notice template aligned.
- [ ] No interview/impersonation use in terms, marketing, and product
      guardrails — one consistent story everywhere.
- [ ] Lawyer review of final filled templates before public
      registration opens (owner decision; templates are self-approval
      drafts until then).

## Approval flow

1. Muse prepares/updates templates (this pack).
2. Varun self-approves product wording and fills entity placeholders
   when the entity exists.
3. ChatGPT second review for the final launch pack (standing rule).
4. Lawyer review before public launch / first enterprise DPA.
5. Publish at stable URLs (`/legal/privacy`, `/legal/terms`, …),
   version + effective date on each page, change-notice process in
   the terms. Keep prior versions archived.
