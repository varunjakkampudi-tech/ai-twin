#!/usr/bin/env python3
"""Public Pages asset allowlist: only index/sw + known assets ship."""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent
ALLOWED = {"app.css", "app.js", "content.js", "control.js",
           "error-monitor.js", "favicon.svg", "import-validate.js",
           "lib.js", "live-status.js"}
actual = {p.name for p in (ROOT / "assets").iterdir() if p.is_file()}
html = (ROOT / "index.html").read_text(encoding="utf-8")
refs = set(re.findall(r'(?:src|href)="(assets/[^"]+)"', html))
fails: list[str] = []
if actual != ALLOWED:
    fails.append(
        f"asset allowlist drift extra={actual - ALLOWED} "
        f"missing={ALLOWED - actual}")
for ref in refs:
    if not (ROOT / ref).is_file():
        fails.append(f"missing referenced {ref}")
for bad in (".env", "docs/", "agent/"):
    if bad in html:
        fails.append(f"public html references {bad}")
workflow = ROOT / ".github/workflows/pages.yml"
if workflow.exists():
    text = workflow.read_text(encoding="utf-8")
    if "cp assets/*" in text:
        fails.append("pages workflow copies assets/* (not allowlist)")
    for name in ALLOWED:
        if f"assets/{name}" not in text:
            fails.append(f"pages workflow missing assets/{name}")
print("\n".join("FAIL " + f for f in fails) or "PASS public assets allowlist")
sys.exit(1 if fails else 0)
