# Deploy — Viswatra AI Twin (prepared 2026-12-24, nothing deployed yet)

Status at preparation: local git only (`main` + `develop`), **no remote, nothing pushed, nothing live**.
Shell `gh` CLI is **not logged in** on this machine, so repo creation/push/Pages setup must go
through the Muse GitHub connection or the browser (expect one Allow/approval tap from Varun,
queued once — do not ask repeatedly). Muse GitHub App has no workflows permission, so any
`.github/workflows/*` file (CI already exists locally; a Pages workflow would be new) must be
added via the browser, same as other projects.

**Update 2026-12-27:** the GitHub repo now exists (`varunjakkampudi-tech/ai-twin`):
remote-tracking refs show `origin/main` at `c222560` (PR #2 merge) and
`origin/develop` at `d67ab32`. Local `develop` is ahead of `origin/develop`
and fast-forwards it, but this VM has **no remote URL configured**
(`git remote -v` is empty), so a shell push cannot work from here. Correct
push route: Muse GitHub connection or browser, one batched Allow tap. The
local commits also change `.github/workflows/ci.yml`, which the GitHub
connection cannot push (no workflows permission) — that file goes via the
browser, or the push is split so non-workflow files land first. Exact-head
Actions status can only be confirmed after that push; do not claim CI green
for local commits. Nothing is deployed/live yet.

**Brand rule (Varun, 2026-12-24): AI Twin is standalone until complete — do not list/show it
under Viswatra, and do not put it on a viswatra.com subdomain, until Varun adds it back.**
That rules out a public launch URL today; preview must be private/unlisted.

## Recommended path

### 1. Preview today (recommended): Muse Space / artifact
- Parent agent builds a web artifact from this static app (`index.html` + `assets/`) and shares
  the link in chat. Zero spend, no public repo, no DNS, Varun-only visibility, hash routing
  (`#/studio` etc.) works as-is because all asset paths are relative.
- This is the fastest honest way for Varun to click every route today.

### 2. Preview next (after Varun approval): GitHub repo + GitHub Pages
Sibling precedent: FixHub24 runs a Pages preview from `develop`
(`.github/workflows/pages.yml`: build → `upload-pages-artifact` → `deploy-pages`,
permissions `contents: read, pages: write, id-token: write`).
AI Twin is simpler — pure static, no build step, hash routes, relative assets — so Pages can
serve the repo root directly; no SPA 404 fallback or base-path rewrite needed.

Decision needed from Varun first:
- **Private repo:** Pages from a private repo requires a paid GitHub plan (Pro/Team) — verify
  the account plan before promising it. If unavailable, private repo + Muse artifact preview.
- **Public repo:** free Pages, but the whole disclosed-avatar product (code, PLAN.md, roadmap)
  becomes world-visible and indexable. Only with Varun's explicit approval; see pre-publish
  cleanup below. Other projects are public-for-now by his rule, but AI Twin's standalone-until-
  complete rule makes public exposure a separate decision.

Exact steps once approved (browser/GitHub connection, since shell `gh` is unauthenticated):
1. Create repo `ai-twin` under the existing GitHub account (check first that no `ai-twin` /
   `viswatra-ai-twin` repo already exists — could not be verified from shell without auth).
2. Push `develop` and `main` (only these two branches, per repo standard); protect `main`.
3. Settings → Pages → Source: GitHub Actions. Add `.github/workflows/pages.yml` via browser
   (workflow-permission limit), modelled on FixHub24's, minus the build step:
   checkout → `actions/upload-pages-artifact` with `path: .` → `actions/deploy-pages`,
   trigger on push to `develop` + `workflow_dispatch`.
4. Preview URL will be `https://<account>.github.io/ai-twin/` — verify every hash route,
   mobile viewport, and that the disclosure banner shows; screenshot before reporting.
5. Keep Dependabot/in-GitHub notifications on, notification emails off (standing rule).

### 3. Production later (only when complete + Varun re-adds under Viswatra)
- Own domain or approved subdomain, HTTPS, Search Console + sitemap, legal/privacy pages,
  provider/auth/backend connected. Static hosting (Pages or any static host) is enough for the
  web shell; the real product needs backend services (auth OTP, encrypted storage, consent
  ledger, render jobs, meeting integration) — that is when a server earns its place.

## Oracle VM option — not recommended for this app now
Memory: trial VM `apps-hyderabad-trial-01`, no PAYG, **delete by 2027-01-18**, best-3 isolated
(shared VM+Caddy only), never mix projects.
- Static files on the VM = overkill: adds Caddy site-block/DNS/TLS upkeep and couples AI Twin to
  a trial box that disappears in ~3 weeks, for zero benefit over Pages/artifact.
- It also risks implying a Viswatra production presence before the standalone rule lifts.
- Revisit only when the backend phase starts, in its own isolated service, with a migration
  plan off the trial VM before 2027-01-18. No PAYG/region change without Varun approval.

## Pre-publish cleanup (before any public repo/Pages)
Verified 2026-12-24 by grep over the repo (excluding `.git`):
- ✅ No secrets: no API keys, tokens, passwords, private keys, OTPs, `.env` files
  (`.gitignore` already covers `.env*`). Only hit was the word "tokens" = design tokens.
- ✅ No personal name, phone, or email in UI files (`index.html`, `assets/`).
- ⚠️ Owner's first name appears in `PLAN.md` ("No spending without … approval") and in
  `scripts/validate.py` (the no-personal-name check itself). Replace with "owner approval" /
  a split string before any public push, per the never-name-in-product rule.
- ⚠️ `PLAN.md` has an uncommitted local edit (locked-plan line) — commit or discard before push.
- Public-repo risk beyond names: roadmap/provider strategy in `PLAN.md`/`README.md` becomes
  public; competitors can read the disclosed-avatar positioning. Accept explicitly or go private.

## Rollback
- Artifact preview: delete/unshare the artifact — nothing else exists to roll back.
- Pages preview: disable Pages (Settings → Pages → None) or revert the `develop` commit and
  re-run the Pages workflow; the site is static with no data, so rollback is instant and lossless.
- Repo: making it private or deleting it removes public exposure of current state, but assume
  anything once public may have been cloned/indexed — hence approval before, not after.

## Approval needed from Varun
1. Public vs private GitHub repo for AI Twin (cost/plan check if private + Pages).
2. One Allow tap for repo creation/push/Pages workflow via browser, when queued.
3. Later: domain/subdomain + re-adding AI Twin under Viswatra once complete.
No spending is required for the artifact preview or public Pages path.

## Current state (2026-12-28)

- **Frontend (live):** https://varunjakkampudi-tech.github.io/ai-twin/ —
  GitHub Pages, auto-deploys on every push to `main`
  (`.github/workflows/pages.yml`, studio files only: `index.html` + `assets/`).
  Always deploy `main`; `develop` is integration only.
- **Backend + agent (live, private):** Oracle Hyderabad VM, isolated
  `~/ai-twin`, systemd user services `ai-twin-backend` (localhost
  `127.0.0.1:18787`) and `ai-twin-agent` (LiveKit worker). No public
  backend URL until a domain is bought and connected (TLS + reverse
  proxy then; backend already sends full security headers).
- **Redeploy backend from main:** on the VM run
  `ops/deploy-oracle.sh` (clones/fetches `main`, syncs code only —
  `.env`, sessions and data preserved — restarts both services,
  health-checks). `--dry-run` previews.
- **Security:** backend headers in `backend/security.py` (CSP, HSTS,
  nosniff, frame deny, referrer, permissions); Pages studio carries CSP
  + referrer meta (Pages cannot set response headers). CI gates:
  secret scan, env-leak, overflow guard, SAST, Ruff/mypy, ESLint,
  pip-audit, SBOM, OpenAPI contract, ops tests, load smoke,
  coverage ≥85%. Browser E2E/axe and live meeting validation are
  NOT in CI yet — do not claim them.
- **Error/console/log monitoring:** studio `assets/error-monitor.js`
  captures window errors, unhandled rejections and console.error/warn
  into a capped local ring buffer (`window.__aiTwinErrors()`) and,
  when a backend is configured in Settings, reports them centrally
  to `POST /v1/saas/errors` for the admin console. Backend/agent logs: `journalctl --user -u
  ai-twin-backend -u ai-twin-agent` on the VM; ops health/backup/
  retention/usage timers in `ops/` (see OPS-AUTOMATION.md).
- **Domain:** deferred by owner decision 2026-12-28 until the app is
  complete (candidate meetrep.in ~₹648/yr was available then). On
  purchase: point DNS, add TLS reverse proxy to `127.0.0.1:18787`,
  set studio backend URL, re-verify headers + CORS allowlist.
