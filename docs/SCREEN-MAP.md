# Stitch 10/10 → build

Design source: Stitch project `13537605023522044378` (10/10 screens, verified
2026-12-23). Screenshots of the built app: `docs/screenshots/`
(`<route>-desktop.png` 1440×900, `<route>-mobile.png` 390×844).

| Stitch screen | Built route | Notes |
|---|---|---|
| Cover | — | Brand mark (navy V, gold slash) in header + `assets/favicon.svg` |
| Design system | `assets/app.css` | Navy `#071a3d` / gold `#d4a020` / ivory tokens, serif display type |
| Landing desktop | `#/` | Hero, disclosure badge, platforms, latency budget, trust |
| Landing mobile | `#/` | Same route, responsive + mobile menu |
| Onboarding consent | `#/onboarding` | 3-check consent gate, name/role/languages |
| Studio | `#/studio` | Dashboard, counts, recent meetings/notes, quick actions |
| Script editor | `#/script` | Editor + 4 professional templates, speaking time |
| Meeting mode | `#/meeting` + `#/live` | Prep + disclosure message; live session with persistent banner |
| Render / share | `#/render` | Local queue, progress, history |
| Settings / states | `#/settings` | Consent, provenance, blocked uses, export/import, revoke |

## Routes added beyond the Stitch set (2026-12-24)

| Route | Why |
|---|---|
| `#/live` | Live session preview split out of meeting mode: Q&A, latency, notes capture |
| `#/notes` | Notes / requirements / action items / open questions with `.md` export |
| `#/knowledge` | Approved Q&A the twin may answer from (seeded, no prices) |
| 404 | Unknown hash routes show a recovery page |
