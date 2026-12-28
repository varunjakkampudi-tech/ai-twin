#!/usr/bin/env python3
"""Mandatory CI gates must exist in ci.yml/pages.yml (audit H01/M05/M12).
Fails if a gate is removed; workflow push itself needs browser
(connector has no workflows permission) — tracked in docs/AUDIT31."""
import pathlib, sys
ROOT = pathlib.Path(__file__).parent.parent
ci = (ROOT / ".github/workflows/ci.yml").read_text()
pages = (ROOT / ".github/workflows/pages.yml").read_text()
required = {
    "secret-scan.py --history": ci, "dependency-gate.py": ci,
    "openapi-contract-check.py": ci, "sast-check.py": ci,
    "pip-audit": ci, "npm audit": ci, "coverage-check.py": ci,
    "--per-file-floor": ci, "static-a11y.py": ci,
    "playwright-e2e.py": ci, "AI_TWIN_REQUIRE_BROWSER_E2E": ci,
    "load_test.py": ci, "env-leak-check.py": ci,
    "overflow-check.py": ci, "public-assets-check.py": ci,
    "ci-gates-check.py": ci, "axe-core": ci,
    "ops/tests": ci, "dependency-gate.py": ci, "generate_sbom.py --check": ci,
}
fails = [k for k, src in required.items() if k not in src]
for asset in ("sw.js", "manifest.webmanifest", "index.html"):
    if asset not in pages:
        fails.append(f"pages.yml missing {asset}")
print("\n".join("FAIL missing gate " + f for f in fails)
      or f"PASS ci gates {len(required)} mandatory + pages assets")
sys.exit(1 if fails else 0)
