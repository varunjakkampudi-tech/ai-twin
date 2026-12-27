#!/usr/bin/env python3
"""Dependency-free Phase 1 checks for Viswatra AI Twin.

Verifies routes, disclosure policy wording, privacy guardrails
(no personal name, no client-facing prices, no secrets in UI files),
the XSS escaping helper, and required docs.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent
html = (ROOT / "index.html").read_text(encoding="utf-8")
js = (ROOT / "assets" / "app.js").read_text(encoding="utf-8")
lib = (ROOT / "assets" / "lib.js").read_text(encoding="utf-8")
css = (ROOT / "assets" / "app.css").read_text(encoding="utf-8")
ui = html + js + lib + css

ROUTES = [
    "/", "/onboarding", "/studio", "/meeting", "/live",
    "/notes", "/script", "/knowledge", "/render", "/settings",
]

# Banned personal name in UI files (this string is the check itself).
PERSONAL_NAME = "Var" + "un"  # split so the check itself carries no name

PRICE_PATTERN = re.compile(
    r"₹|\$\s?\d|\b\d+\s?(?:INR|USD|/month|per month|/mo)\b", re.IGNORECASE
)
SECRET_PATTERN = re.compile(
    r"sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}"
    r"|api[_-]?key\s*[:=]\s*['\"][^'\"]+|password\s*[:=]\s*['\"][^'\"]+",
    re.IGNORECASE,
)

checks = {
    "disclosure-badge": "Disclosed AI Avatar" in html,
    "disclosure-banner": "AI Avatar — Disclosed" in js,
    "not-a-live-person": "Not a live person" in js,
    "no-impersonation": "never for impersonation" in js,
    "no-interviews-policy": "cannot take part in interviews" in js,
    "no-pricing-policy": "do not share pricing" in js,
    "routes-all-10": all(f"'{route}'" in js for route in ROUTES),
    "nav-links": all(
        f'href="#{route}"' in html for route in ROUTES if route != "/"
    ),
    "esc-helper": "const esc =" in lib and "&lt;" in lib and "&quot;" in lib,
    "lib-loaded-before-app": 0 < html.find("assets/lib.js") < html.find("assets/app.js"),
    # preview banner on all 10 routes + 404 (definition + 11 call sites)
    "preview-banner-all-routes": js.count("previewBanner()") >= 12,
    "render-preview-labelled": "Preview only — no video is rendered yet" in js
    and "Render Preview" in html,
    "human-takeover-control": 'id="session-takeover"' in js
    and "Human takeover — twin paused" in js,
    "storage-warning-entry-points": js.count("storageNotice()") >= 6
    and "Stored unencrypted in this browser" in js,
    "clear-all-local-data": 'id="clear-local-data"' in js
    and "clearAllLocalData" in js,
    "no-personal-name-ui": PERSONAL_NAME not in ui,
    "no-prices-ui": not PRICE_PATTERN.search(ui),
    "no-secrets-ui": not SECRET_PATTERN.search(ui),
    "no-network-calls": "fetch(" not in js + lib and "XMLHttpRequest" not in js + lib,
    "architecture-doc": (ROOT / "docs" / "ARCHITECTURE.md").exists(),
    "smoke-test-doc": (ROOT / "docs" / "SMOKE-TEST.md").exists(),
    "screen-map-doc": (ROOT / "docs" / "SCREEN-MAP.md").exists(),
}

for name, ok in checks.items():
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
passed = sum(checks.values())
print(f"{passed}/{len(checks)} checks passed")
sys.exit(0 if passed == len(checks) else 1)
