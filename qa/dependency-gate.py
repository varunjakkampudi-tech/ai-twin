#!/usr/bin/env python3
"""Dependency gate: pip-audit ignores must carry an expiry, npm lock
must exist, SBOM must cover every manifest pin (incl. npm transitive).
Offline; CI additionally runs pip-audit + npm audit live."""
import datetime
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent
# Scoped pip-audit ignores with mandatory review expiry (audit loop).
IGNORES = {"CVE-2026-137940": "2027-01-31"}


def main() -> int:
    today = datetime.date.today()
    fails = []
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    for cve, expiry in IGNORES.items():
        exp = datetime.date.fromisoformat(expiry)
        if today > exp:
            fails.append(f"pip-audit ignore {cve} expired {expiry} — re-review")
        elif (exp - today).days > 120:
            fails.append(f"pip-audit ignore {cve} expiry {expiry} exceeds 120-day max window")
        if cve not in ci:
            fails.append(f"pip-audit ignore {cve} stale: not present in ci.yml")
    if "npm audit" not in ci:
        fails.append("CI missing npm audit gate")
    if "secret-scan.py --history" not in ci:
        fails.append("CI missing secret history scan")
    lock = json.loads((ROOT / "package-lock.json").read_text())
    sbom = json.loads((ROOT / "docs/sbom.cdx.json").read_text())
    purls = {c["purl"] for c in sbom["components"]}
    for path, meta in (lock.get("packages") or {}).items():
        if not path.startswith("node_modules/") or not meta.get("version"):
            continue
        name = path.split("node_modules/")[-1]
        if f"pkg:npm/{name}@{meta['version']}" not in purls:
            fails.append(f"SBOM missing npm transitive {name}@{meta['version']}")
    for req in ("agent/requirements.txt", "backend/requirements.txt"):
        for line in (ROOT / req).read_text().splitlines():
            m = re.match(r"^([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==([^\s;]+)", line.strip())
            if m and f"pkg:pypi/{m.group(1).lower().replace('_','-')}@{m.group(3)}" not in purls:
                fails.append(f"SBOM missing {req} pin {line.strip()}")
    for f in fails:
        print("FAIL ", f)
    print(f"dependency-gate: {'FAIL' if fails else 'PASS'} ({len(purls)} SBOM components)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
