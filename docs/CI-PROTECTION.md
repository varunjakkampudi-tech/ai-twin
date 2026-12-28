# CI and branch protection

Status as of 2026-12-28 (IST): workflow prepared and verified locally;
**not yet pushed, exact-head CI not yet green, branch protection not yet
applied**. The agent's GitHub token has no `workflows` permission and no
repository-admin access, so §4 is a browser checklist for the operator.
Nothing in this document is "done" until the verification in §5 passes.

Repository: `ai-twin` (recorded remote `varunjakkampudi-tech/ai-twin`;
confirm in the browser before applying settings — the local clone
currently has no `origin` remote configured, only stale remote refs).
Branches: only `main` (production) and `develop` (all work lands here).

## 1. The workflow: `.github/workflows/ci.yml`

One workflow (`CI`), one job. The job's status-check name is **`validate`**
(set explicitly via `name: validate`) — that exact string is what branch
protection must require.

Triggers: push to `main`/`develop`, pull request targeting
`main`/`develop`, and manual `workflow_dispatch`.

Hardening already in the file:

- `permissions: contents: read` — the job token cannot write anything.
- Checkout uses `persist-credentials: false`.
- Every action is pinned to a full commit SHA with the release in a
  trailing comment (tags can be moved; SHAs cannot):
  - `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` # v7.0.1
  - `actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` # v7.1.0
  - `actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` # v7.2.0

  These are the same pins the other projects in this workspace already
  run. Breaking changes across the skipped majors were reviewed against
  this workflow's inputs: checkout v6+ keeps the token out of
  `.git/config` and refuses fork checkouts only under
  `pull_request_target` (not used here); setup-node v5–v7 changes are
  package-manager auto-caching and the placeholder `NODE_AUTH_TOKEN`
  (no `package.json`, no npm publish here); setup-python v7 removed the
  `pip-install` input (not used here). If the first pushed run still
  fails at an action step, fall back by changing only that `uses:` line
  to the previous major tag (`actions/checkout@v5`,
  `actions/setup-python@v6`, `actions/setup-node@v5`) and re-pin once
  the cause is understood.
- Concurrency cancels superseded **pull-request** runs only. Push runs on
  `main`/`develop` are never cancelled: they are the exact-head evidence
  branch protection relies on.
- 15-minute job timeout. Python 3.12, Node 22. No secrets are referenced
  anywhere in the workflow, and no step makes a provider call — a CI run
  cannot burn live credits.

Steps, in order:

| # | Step | What it proves |
|---|------|----------------|
| 1 | `python3 scripts/validate.py` | Static site: disclosure, routes, no personal name/prices/secrets in UI (29 checks) |
| 2 | `node --check` on every tracked `*.js` | JS syntax across the whole tree, not one file |
| 3 | `python3 qa/static-a11y.py` | Static accessibility/responsive smoke incl. computed contrast ratios (35 checks). A regression smoke, not a WCAG audit |
| 4 | `node qa/lib-check.mjs` | Library helper behaviour (11 checks) |
| 5 | `python3 -m compileall -q agent/src agent/scripts backend scripts` | All Python compiles |
| 6 | `pip install -r agent/requirements.txt` | Pinned agent deps install (livekit-agents 1.8.13 + plugins, cryptography, python-dotenv) |
| 7 | `pip install -r backend/requirements.txt` | Pinned backend deps install (cryptography, livekit-api) |
| 8 | `python3 -m pip check` | Installed tree has no broken requirements |
| 9 | SDK adapter import check | `livekit.agents` + deepgram/cartesia/simli/openai/silero plugins import with no keys, no network |
| 10 | pip-audit 2.10.1 (isolated venv) on both requirement files | No known vulnerabilities; one scoped ignore, see below |
| 11 | `python3 -m unittest discover -s tests` (in `agent/`) | Agent unit tests |
| 12 | `python3 -m unittest discover -s backend/tests -t .` | Backend unit tests |
| 13 | `python3 agent/scripts/smoke_test.py` | Dry-run smoke, no keys |
| 14 | `python3 agent/scripts/live_gate_prep.py` | Live-gate prep dry-run, no keys |
| 15 | `provider_smoke.py` must exit 2 | Fail-closed with no keys, all providers |
| 16 | `smoke_test.py --live` must exit 2 | Live mode refuses to start without keys |

pip-audit ignore: `CVE-2026-137940` (pillow 13.0.0 transitive,
ImageMath crash on crafted TIFF; no fix release yet; unreachable here —
no TIFF/ImageMath input anywhere). The justification and removal
condition are inline in the workflow. Drop the ignore as soon as a
fixed pillow resolves; check on every dependency bump.

Dependency rules: `agent/requirements.txt` and
`backend/requirements.txt` are exact pins; upgrades are deliberate,
reviewed changes. `agent/pyproject.toml` mirrors the agent pins and
holds the dev-only pins (`pytest`, `pip-audit`) — keep them in sync.

## 2. Local verification (2026-12-28)

Every workflow command was run locally against the committed `develop`
HEAD (`a9923d7`, exported with `git archive` so a parallel workstream's
uncommitted edits in the shared tree could not contaminate the result).
Local Python 3.12.3 / Node 24; CI uses Python 3.12 / Node 22.

| Check | Result |
|-------|--------|
| `scripts/validate.py` | 29/29 PASS |
| `node --check` tracked JS | 2 files OK |
| `qa/static-a11y.py` | 35/35 PASS (lowest contrast 4.97:1) |
| `qa/lib-check.mjs` | 11/11 PASS |
| `compileall` | OK |
| Pins installed exactly + `pip check` | livekit-agents 1.8.13, livekit-api 1.2.3, cryptography 51.0.1, python-dotenv 1.2.4; no broken requirements |
| SDK imports | 6/6 PASS |
| pip-audit 2.10.1, agent requirements | No known vulnerabilities (1 ignored: CVE-2026-137940) |
| pip-audit 2.10.1, backend requirements | No known vulnerabilities |
| Agent unit tests | 245/245 OK |
| Backend unit tests | 56/56 OK |
| Smoke dry-run / live-gate prep (no keys) | exit 0 |
| Provider smoke / live smoke (no keys) | exit 2 as required (fail-closed) |
| Workflow YAML parses; job id/name `validate` | OK |

Honest limits of this evidence:

- A fresh `pip install` into an empty environment was **not** re-run
  locally (the agent venv already holds the exact pins). pip-audit did
  resolve both requirement files fresh against PyPI, which proves the
  pins resolve; the first GitHub run is the first true clean-install
  proof and the first real timing measurement against the 15-minute cap.
- Smoke scripts default to `agent/.env`; locally they were run with
  `--env-file /dev/null` and a clean environment to mirror the runner,
  which has no `.env` (gitignored) and no secrets.
- No actionlint available locally; YAML structure was parsed and the
  `uses:` pins cross-checked against the pins already running in the
  sibling projects.

To re-verify locally after any change, run the commands in §1 in order,
using the agent venv (`agent/.venv/bin/python`) for steps 6–16 and
`--env-file /dev/null` on the smoke scripts so real keys in
`agent/.env` are never touched.

## 3. Branch protection: exact settings

Apply the **same** rule to `main` and to `develop`. Classic branch
protection (Settings → Branches → Add branch protection rule) with
branch name pattern exactly `main`, then repeat with `develop`:

| Setting | Value | Why |
|---------|-------|-----|
| Require a pull request before merging | **On** | No direct pushes to either branch |
| Required approvals | **0** | Single-operator repo; GitHub forbids approving your own PR, so 1 deadlocks every merge. PR + green checks are the gate. Raise to 1 (with "Dismiss stale pull request approvals when new commits are pushed") only when a second reviewer exists |
| Require review from Code Owners | **Off** | No `CODEOWNERS` file; enabling it blocks merges |
| Require approval of the most recent reviewable push | **Off** | Same self-approval deadlock |
| Require status checks to pass before merging | **On**, required check: **`validate`** | The CI job in §1 |
| Require branches to be up to date before merging | **On** (strict) | The checked head is the merged head |
| Require conversation resolution before merging | **On** | Review threads cannot be silently ignored |
| Require signed commits | **Off** | Agent/local commits are unsigned; enabling it blocks all merges until signing is set up everywhere |
| Require linear history | **Off** | `develop` → `main` promotion is a merge commit |
| Require deployments to succeed | **Off** | No deployment environments exist yet |
| Lock branch | **Off** | Would make the branch read-only |
| Do not allow bypassing the above settings | **On** if the operator accepts losing the emergency bypass; otherwise **Off** and treat bypass as operator-only, documented here | Decide once, explicitly |
| Restrict who can push to matching branches | **Off** (redundant with PR requirement + no bypass); if bypass is allowed, restrict pushes to the operator only | — |
| Allow force pushes | **Off** | History on both branches is append-only |
| Allow deletions | **Off** | `main`/`develop` cannot be deleted |

Rulesets alternative (Settings → Rules → Rulesets → New branch
ruleset), equivalent configuration: target branches `main` and
`develop` (include by name, one ruleset can cover both), enforcement
**Active**, rules: *Require a pull request before merging* (required
approvals 0, require conversation resolution), *Require status checks
to pass* (check `validate`, require branches up to date), *Block force
pushes*, *Restrict deletions*. Do not enable both a classic rule and a
ruleset for the same branches — pick one mechanism so the effective
policy stays readable.

Repository Actions settings (Settings → Actions → General):

- Actions permissions: allow actions created by GitHub (`actions/*`)
  at minimum; the workflow uses nothing else.
- Workflow permissions: **Read repository contents permission**
  (the workflow already declares `contents: read`; this makes read-only
  the default for any future workflow).
- Fork pull request workflows: require approval for **all** outside
  collaborators (or first-time contributors at minimum).
- If the account/organisation offers "require actions to be pinned to
  a full-length commit SHA", enable it — the workflow already complies.

Optional but recommended (outside the workflow directory, operator
adds): `.github/dependabot.yml` so SHA pins and pip pins get reviewed
update PRs instead of silently ageing:

```yaml
version: 2
updates:
  - package-ecosystem: github-actions
    directory: /
    schedule:
      interval: weekly
  - package-ecosystem: pip
    directory: /agent
    schedule:
      interval: weekly
  - package-ecosystem: pip
    directory: /backend
    schedule:
      interval: weekly
```

Dependabot PRs must still pass `validate` and be merged by a human;
never enable auto-merge for them. Note the pillow CVE ignore in §1
when reviewing the first pip PRs.

## 4. Browser steps for the operator (agent cannot do these)

The agent token has no `workflows` permission and no admin access.
In order:

1. **Push `develop`, including `.github/workflows/ci.yml`, via the
   browser** (or an Allow-approved route with workflow scope).
   Sequence the push so the workflow file is not silently dropped or
   rejected: if a plain push of the branch is rejected because of the
   workflow file, push the rest first, then add/update `ci.yml` through
   the GitHub web editor on `develop` with the exact content from the
   local commit. Current topology (2026-12-28): local `develop`
   `a9923d7` is 49 commits ahead of `origin/develop` `d67ab32`, 0
   behind — a fast-forward, no force needed. **Never force-push.**
2. **Confirm CI green on the exact pushed `develop` head**: Actions tab
   → CI → the run for that commit → job `validate` green. Record the
   run duration (first clean-install timing vs the 15-minute cap). If
   it fails, fix on `develop` and repeat; do not proceed to protection
   with a red or missing check, because the required-check picker only
   lists checks that have run.
3. **Apply branch protection** per §3 to `main` and `develop`
   (classic rules or one ruleset — not both), plus the Actions
   settings. Required check name: `validate`.
4. **Promote `develop` → `main` by pull request** (§5). Never
   direct-push or force-push `main`. Warning: local `main` (`5b428dc`)
   is an old ancestor of `develop` and must **not** be pushed;
   `origin/main` (`c222560`) has an unrelated root merged with the
   `develop` history. Merge base is `d67ab32`; `origin/main` is 2
   commits past it, `develop` is 49 past it, so the PR should merge
   cleanly.
5. **Confirm CI green on the exact merged `main` head** (Actions tab,
   run for the merge commit).
6. **Re-sync local `main`** to the new `origin/main` (fetch, then reset
   the local branch pointer). The old local `main` commits remain
   reachable inside `develop` history; nothing is lost. Also configure
   the local `origin` remote if it is still missing.
7. Optionally add `.github/dependabot.yml` (§3) via the web editor.
8. Run the verification in §6 and record results in this file.

## 5. `develop` → `main` promotion, every time

1. `develop` is green: latest push run of `validate` on the exact
   `develop` head passed.
2. Open PR: base `main`, compare `develop`. Title states what is being
   promoted (e.g. `Promote develop to main: <summary>`); body lists the
   notable changes and any gate that is still open (live tests, legal,
   clone capture) so `main` never overclaims readiness.
3. Wait for the PR's `validate` check. With strict up-to-date
   protection, if `main` moved since the PR opened, update the branch
   (merge `main` into the PR branch via the "Update branch" button or
   locally on `develop`) and let CI re-run on the new head.
4. Resolve every review conversation.
5. Merge with **Create a merge commit** (not squash, not rebase —
   `develop` history stays intact and the merge base stays meaningful
   for the next promotion). Do not delete `develop` after merging.
6. Confirm CI green on the merged `main` head before calling the
   promotion done.

Day-to-day work after protection is on: branch from `develop` (short
-lived feature branches are fine; only `main`/`develop` are protected
and permanent), PR into `develop`, `validate` green, merge. Direct
pushes to `develop` will be rejected — that is the point.

## 6. Verification once protection is set

Record date + result for each, in this file:

- [ ] Direct push to `develop` from a non-admin route is rejected.
- [ ] Direct push to `main` is rejected; force push to either branch
      is rejected; deleting either branch is rejected.
- [ ] A PR with a deliberately failing `validate` check cannot merge
      (use a throwaway branch/PR, close it after).
- [ ] A PR whose branch is behind the base cannot merge until updated
      (strict up-to-date is really on).
- [ ] `develop` → `main` promotion PR merged; CI green on merged
      `main` head; local `main` re-synced.
- [ ] Actions settings match §3 (read-only workflow permissions, fork
      approval, SHA-pinning policy if available).

Until every box is checked, CI/protection status is **prepared, not
enforced** — report it that way.
