# ADR 0002 — Static studio; backend token in sessionStorage only

Date: 2026-12-28 · Status: accepted

## Context
The web studio must stay reviewable and deployable anywhere without a
build pipeline, while still talking to the authenticated backend.

## Decision
`index.html` + `assets/` are dependency-free classic scripts loaded in
order (`lib.js`, `content.js`, `control.js`, `import-validate.js`,
`app.js`); there is no bundler and no runtime JS dependency
(`package.json` pins lint tooling only). Studio data lives in
localStorage; the backend URL/token/session id live in sessionStorage
only — never localStorage, never in the JSON export/import. The only
network call site is `backendFetch` to the user-configured backend.
Until a backend session exists the studio is honestly labelled a local
preview; it never claims a live agent joined a meeting.

## Consequences
New studio code goes into the existing modules (pure helpers in
`lib`/`control`, static data in `content`, validation in
`import-validate`) instead of growing `app.js`. Anything needing a build
step or a runtime dependency needs a superseding ADR.
