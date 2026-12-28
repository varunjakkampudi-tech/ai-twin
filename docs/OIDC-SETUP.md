# OIDC / social login setup — AI Twin

Status: **setup pack only. No provider account is created, no client
secret exists, and no code is changed by this document.** OIDC is the
planned second sign-in method next to the existing passwordless email
OTP; it lands only when the pilot needs it (`docs/INVITATION-PILOT.md`).

## Where we are today (verified in code)

- `backend/saas.py` implements passwordless **email OTP**: hashed codes,
  10-minute expiry, 5 attempts, hashed session tokens (7-day expiry,
  revocation on logout/delete). Resend is an interface (`EmailSender`)
  that fails closed without a live key — see
  `docs/RESEND-RAZORPAY-SETUP.md`.
- There is **no OIDC/social login code yet** (`docs/SAAS.md` lists it as
  remaining for public launch). The operator bearer-token slice in
  `backend/app.py` is not user identity and must never be presented as
  such (`docs/MULTIUSER-PRODUCT.md` gap 1).
- Workspaces/roles already exist (owner/admin/operator/member), so OIDC
  only has to answer "who is this user" — authorisation stays ours.

## Decision: keep email OTP primary, add OIDC as an option

- Email OTP stays the default: no third-party account dependency, works
  for every pilot invitee, and matches the sibling-product Resend
  pattern. OIDC (Google first, Microsoft second if B2B demand appears)
  is a convenience, never the only door.
- One user record, multiple sign-in methods: link an OIDC identity to
  the existing `users` row by verified email, with an explicit
  account-linking step (see security rules). Never create a silent
  duplicate account for the same person.
- Enterprise SSO (SAML/OIDC federation per customer IdP) is a paid
  Team/Enterprise feature later, not pilot scope.

## Provider registration checklist (when approved)

Do this in the provider console at setup time; values below are
placeholders. Client secrets go straight into the host secret store /
env (mode 0600), never into the repo, chat, or this doc.

| Setting | Value |
|---|---|
| App name | AI Twin (standalone brand until the owner re-adds it under the parent brand) |
| Authorised redirect URI (prod) | `https://<app-domain>/auth/oidc/<provider>/callback` |
| Authorised redirect URI (staging) | `https://<staging-domain>/auth/oidc/<provider>/callback` |
| Authorised JavaScript origins | Only if the chosen flow needs them; prefer server-side code flow |
| Scopes | `openid email profile` — nothing more |
| Grant type | Authorization code with PKCE (S256), even for a confidential client |

- Separate client registrations for staging and production; never share
  a client secret across environments.
- Consent screen: accurate app name, support email, privacy policy and
  terms URLs (`docs/legal/privacy-policy.md`, `docs/legal/terms.md`
  once published), minimal scopes. A vague consent screen is a trust
  and provider-review failure.
- Google: verify domain ownership, publish the consent screen before
  inviting external pilot users (testing-mode user caps will bite).
- Microsoft: decide single-tenant vs multi-tenant deliberately; pilot
  default is multi-tenant + personal accounts only if B2B invitees need
  work accounts — record the choice here when made.

## Environment placeholders (host-only)

```text
OIDC_GOOGLE_CLIENT_ID=
OIDC_GOOGLE_CLIENT_SECRET=
OIDC_MICROSOFT_CLIENT_ID=
OIDC_MICROSOFT_CLIENT_SECRET=
OIDC_REDIRECT_BASE_URL=https://<app-domain>
```

Blank = provider disabled, sign-in button hidden, OTP unaffected
(fail-closed, same pattern as Resend/Razorpay). Rotating a secret:
create the new secret in the console, update host env, restart backend,
verify sign-in, then delete the old secret in the console.

## Implementation contract (for the code change that follows)

- Server-side authorization-code flow with PKCE; `state` and `nonce`
  generated per attempt, stored server-side, single-use, short expiry.
- Validate the ID token fully: signature against provider JWKS (cached,
  key-rotation tolerant), `iss`, `aud`, `exp`, `nonce`. Never trust an
  unverified token or userinfo response alone.
- Require `email_verified=true` before linking to an existing account
  by email. Unverified email → treat as a new, separate identity or
  refuse with a clear message; never auto-merge.
- Account linking: signed-in user explicitly connects a provider from
  settings; or first OIDC sign-in with a verified email matching an
  existing OTP account prompts an OTP confirmation before linking.
- Session issuance reuses the existing hashed session tokens (7-day
  expiry, revocable). OIDC proves identity once; our session rules
  govern afterwards. No provider token is stored unless a feature
  needs it — and then encrypted, scoped, and documented.
- Store per identity: provider, provider subject (`sub`), user id,
  linked-at, last-login-at. `sub` is the stable key, never email.
- Logout revokes our session; provider-side logout is optional and must
  not be promised as "signed out everywhere".
- Rate-limit auth endpoints, log auth outcomes without tokens/codes,
  and alert on repeated failures (existing ops alerting pattern).
- Deletion: account deletion removes OIDC identity rows with the user
  (existing deletion flow anonymises email and revokes tokens).

## Test checklist (staging, test accounts only)

- [ ] Happy path: new user via Google → workspace created, trial plan.
- [ ] Returning user → same account, no duplicate.
- [ ] Verified-email match with OTP account → linking prompt, then one account.
- [ ] Unverified email → no auto-merge.
- [ ] Tampered `state`/`nonce`, expired code, wrong redirect URI → refused.
- [ ] Provider disabled (blank env) → button hidden, OTP still works.
- [ ] Logout/delete revokes session; deleted user cannot sign back in
      silently (fresh signup is a new account, by design).
- [ ] Consent/disclosure flow unchanged: OIDC sign-in never skips the
      twin consent gate (`docs/legal/consent-notice.md`).

## Open decisions (owner)

1. Google only for pilot, or Google + Microsoft?
2. App domain for redirect URIs (standalone-brand rule applies).
3. Allow OIDC sign-up for anyone, or invitation-only during pilot
   (recommended: invitation-only, matching `docs/INVITATION-PILOT.md`)?
