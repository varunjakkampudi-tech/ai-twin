# SBOM and lockfiles

`docs/sbom.cdx.json` is a CycloneDX 1.5 SBOM generated deterministically
(no timestamp) from the pinned manifests:

```bash
python3 scripts/generate_sbom.py           # regenerate after any pin change
python3 scripts/generate_sbom.py --check   # CI gate: fails if stale
```

Sources: `agent/requirements.txt`, `backend/requirements.txt`,
`package.json` (dev tooling only).

## Lockfile status

| Ecosystem | Manifest | Lock status |
|---|---|---|
| Agent (Python) | `agent/requirements.txt` + `agent/pyproject.toml` | Direct pins exact; transitive tree **not** locked/hashed yet |
| Backend (Python) | `backend/requirements.txt` | Direct pins exact; transitive tree **not** locked/hashed yet |
| Studio tooling (JS) | `package.json` | Fully locked by committed `package-lock.json` (`npm ci`) |

The studio itself has no runtime JS dependencies. The Python transitive
gap means two installs can resolve different transitive versions; CI
mitigates with `pip check` + `pip-audit` on the resolved tree. Closing
the gap needs a hashed lockfile (pip-tools/uv) owned by the
backend/agent streams — tracked in ADR 0004. When pins change in any
stream, regenerate the SBOM in the same change or CI `--check` fails.
