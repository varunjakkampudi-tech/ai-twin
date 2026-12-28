# ADR 0004 — Pinned dependencies, SBOM, lockfile policy

Date: 2026-12-28 · Status: accepted

## Context
Provider SDKs change quickly; unpinned installs make CI and live sessions
non-reproducible and hide supply-chain changes.

## Decision
Python direct dependencies are pinned exactly (`==`) in
`agent/requirements.txt` (mirrored in `agent/pyproject.toml`) and
`backend/requirements.txt`; upgrades are deliberate, reviewed changes.
JS lint tooling is pinned in `package.json` with a committed
`package-lock.json` (the studio itself has no runtime JS dependencies).
`scripts/generate_sbom.py` deterministically generates the CycloneDX
SBOM at `docs/sbom.cdx.json` from those manifests; CI runs `--check` so
a stale SBOM fails the build. See `docs/SBOM.md`.

## Consequences
Known gap: the Python manifests pin direct dependencies only, not the
full transitive tree with hashes. Closing it (a hashed lockfile, e.g.
via pip-tools/uv) is backend/agent-stream work; until then pip-audit in
CI covers known vulnerabilities in the resolved tree.
