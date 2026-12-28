# QA evidence — 2026-12-27 (audit #2 item 17, stream C)

Base: `develop` @ `ecec1d6`, working tree uncommitted. Environment: this VM
(Node v24.22.1, Python 3.12). Honest tool availability first — nothing below
claims a browser run that did not happen.

## Tool availability (checked 2026-12-27)

| Tool | Status | Evidence |
|---|---|---|
| Playwright (CLI + Python) | **NOT_RUN — not installed** | `command -v playwright` empty; `import playwright` → ModuleNotFoundError |
| Chromium / Chrome | **NOT_RUN — not installed** | `command -v chromium chromium-browser google-chrome` all empty |
| Lighthouse | **NOT_RUN — not installed** | `command -v lighthouse` empty; no global npm packages |
| axe-core | **NOT_RUN — not installed** | `command -v axe` empty; no `axe_core_python` |
| Selenium | **NOT_RUN — not installed** | `find_spec('selenium')` → None |

No installs were attempted (no spend, and a browser download is a parent/
operator decision). Consequence: **no live-route rendering, screenshot,
Lighthouse score, or axe violation list was produced in this stream.**
Existing screenshots in `docs/screenshots/` (10 routes × desktop 1440×900 +
mobile 390×844, dated 2026-12-24) predate this change and were **not**
re-captured; they do not prove the current tree renders.

## What was run instead (static, dependency-free)

| Check | Command | Result |
|---|---|---|
| Site/policy validation | `python3 scripts/validate.py` | **22/22 PASS** (was 16/16; +lib load order, preview banner all routes, render labelling, takeover control, storage warnings, clear-all) |
| JS syntax | `node --check assets/app.js && node --check assets/lib.js` | PASS both |
| Pure-helper behaviour | `node qa/lib-check.mjs` | **11/11 PASS** (esc/nl2br/uid/nowISO/fmtDate, incl. XSS escaping cases) |
| Static a11y + responsive | `python3 qa/static-a11y.py` | **30/30 PASS** (see below) |

`qa/static-a11y.py` covers: `lang`, title, viewport meta, skip link, main
landmark, nav `aria-label`, menu `aria-expanded`/`aria-controls`, polite
live-region toast, `:focus-visible`, `prefers-reduced-motion`, `img alt`,
SVG decorative-or-labelled, label-for on every input/textarea/select
(import file input uses `aria-label`), `type=` on every button, CSS
breakpoints, fluid `clamp()` type, no fixed body width, preview banner on
all routes, takeover control, and WCAG AA contrast (≥4.5:1) for the core
palette pairs.

Contrast measured: ink/ivory 16.43, muted/ivory 6.38, white/navy 17.15,
navy/gold 7.23, bad/white 6.54, ok/white 5.95, gold-dark/ivory **4.10 →
fixed** by darkening `--gold-dark` `#9a7208` → `#8a6508` (**4.97:1**;
eyebrow/step-number text). That was a real AA failure found by this pass.

## Cross-device (static evidence only)

- Viewport meta: `width=device-width, initial-scale=1` present.
- Breakpoints in `assets/app.css`: 1380px (header badge hidden),
  1180px (header CTA hidden, nav compacts), 1020px (hamburger menu,
  hero/split/live grids → 1 column, grids → 2 columns),
  640px (all grids/field rows → 1 column, ask row stacks, bubbles 96%).
- Fluid sizing: `clamp()` for main padding, h1/h2, panel padding, meeting
  padding; `max-width:1320px` container, no fixed body width.
- NOT verified: actual rendering at 390/768/1440px, touch targets,
  horizontal overflow, menu open/close behaviour, 200% zoom. All need a
  real browser (Playwright/Chromium) — parent browser task.

## Still required for a real QA gate

1. Playwright (or browser task): all 10 routes + 404 render, desktop +
   mobile screenshots vs `docs/screenshots/`, consent flow, live preview
   start/pause/**takeover**/resume/end, notes CRUD + export, settings
   export/import/clear-all, reload with pre-existing `twin-*` data.
2. axe-core on each route; fix violations, record counts.
3. Lighthouse (mobile + desktop) on landing + live + render; record scores.
4. Screen-reader pass (NVDA/VoiceOver/TalkBack) — manual, owner devices.

Until then: static QA **30/30 + 22/22 + 11/11**, browser QA **NOT_RUN**.
