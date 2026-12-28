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
# Split modules (content/control/import-validate) are UI files too.
modules = {
    name: (ROOT / "assets" / name).read_text(encoding="utf-8")
    for name in ("content.js", "control.js", "import-validate.js")
}
all_js = js + lib + "".join(modules.values())
css = (ROOT / "assets" / "app.css").read_text(encoding="utf-8")
ui = html + all_js + css
docs_text = "\n".join(
    f.read_text(encoding="utf-8", errors="ignore")
    for f in sorted((ROOT / "docs").rglob("*.md"))
) + (ROOT / "README.md").read_text(encoding="utf-8")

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

export_keys_block = (
    modules["import-validate.js"].split("EXPORT_KEYS = [")[1].split("]")[0])

checks = {
    "disclosure-badge": "Disclosed AI Avatar" in html,
    "disclosure-banner": "AI Avatar — Disclosed" in js,
    "not-a-live-person": "Not a live person" in all_js,
    "no-impersonation": "never for impersonation" in all_js,
    "no-interviews-policy": "cannot take part in interviews" in js,
    "no-pricing-policy": "do not share pricing" in js,
    "routes-all-10": all(f"'{route}'" in js for route in ROUTES),
    "nav-links": all(
        f'href="#{route}"' in html for route in ROUTES if route != "/"
    ),
    "esc-helper": "const esc =" in lib and "&lt;" in lib and "&quot;" in lib,
    "lib-loaded-before-app": 0 < html.find("assets/lib.js") < html.find("assets/app.js"),
    "modules-loaded-before-app": all(
        0 < html.find(f"assets/{name}") < html.find("assets/app.js")
        for name in modules),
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
    # Network only to the user-configured backend, only from backendFetch:
    # exactly one fetch call site, no XHR, no hardcoded http(s) endpoint.
    "network-only-configured-backend": js.count("fetch(") == 1
    and "fetch(base + path" in js
    and "XMLHttpRequest" not in all_js
    and not re.search(r"fetch\(\s*['\"]https?://", js),
    "backend-endpoints": all(
        ep in js for ep in (
            "'/health'", "'/v1/metrics'", "'/v1/notes'", "'/v1/knowledge'",
            "'/v1/consents'", "'/v1/sessions'", "/events",
            "consent_subject",
        ))
    and "takeover_requested" in modules["control.js"]
    and "/control" in js and "controlRequest(action)" in js,
    # Tokens memory-only (backend/SaaS/booking): never web storage or
    # export; only the backend URL/session id use sessionStorage, and
    # any legacy sessionStorage token is purged on load.
    "tokens-memory-only": "let backendToken = ''" in js
    and "const bookingTokens = new Map()" in js
    and "sessionSet(LEGACY_BACKEND_TOKEN_KEY, '')" in js
    and not re.search(
        r"(?:local|session)Storage\.setItem\([^)]*token", js, re.I)
    and "sessionSet(BACKEND_TOKEN_KEY" not in js
    and not re.search(r"localStorage\.(?:setItem|getItem)\([^)]*backend", js)
    and "backend" not in export_keys_block
    and "emergencyStop" not in export_keys_block,
    "backend-honest-status": "Not connected — local preview" in js
    and "agent data channel / OBS" in js,
    "skip-link-focuses-main": "main.focus(" in js
    and "location.hash === '#main'" in js,
    "menu-escape-returns-focus": "event.key === 'Escape'" in js
    and "closeMenu(true)" in js and "menuButton.focus()" in js,
    "live-navigate-away-guard": "Leave the live preview?" in js
    and "restoringHash" in js,
    "storage-failures-surfaced": "Storage full/blocked — changes may not save" in js
    and "storageParseWarned" in js and "return false; }" in js,
    "architecture-doc": (ROOT / "docs" / "ARCHITECTURE.md").exists(),
    "smoke-test-doc": (ROOT / "docs" / "SMOKE-TEST.md").exists(),
    "screen-map-doc": (ROOT / "docs" / "SCREEN-MAP.md").exists(),
    # Takeover/emergency-stop: ack state shown, resume fail-closed,
    # emergency latch persistent and import-proof.
    "takeover-ack-state": 'id="control-ack"' in js
    and "agent ack pending" in modules["control.js"]
    and "interpretControlAck" in js,
    "resume-fail-closed": "Resume not acknowledged" in js
    and 'id="session-resume"' in js,
    "emergency-stop-persistent": 'id="session-emergency"' in js
    and "twin-emergencyStop" in js
    and "Emergency stop is latched" in js
    and "latch" in js.split("function applyImportedData")[1].split("function clearAllLocalData")[0],
    # No real meeting links in public docs/README (placeholder xxx-xxxx-xxx
    # and the abc-defg-hij audit example are fine; a real code is not).
    "no-real-meeting-link-in-docs": not re.search(
        r"meet\.google\.com/(?!xxx-xxxx-xxx|abc-defg-hij)[a-z]{3}-[a-z]{4}-[a-z]{3}",
        docs_text),
    "adr-index": (ROOT / "docs" / "adr" / "README.md").exists(),
    "env-leak-gate": (ROOT / "qa" / "env-leak-check.py").exists(),
    "notifications-route": "'/notifications'" in js and "/v1/notifications" in js,
    "sbom-present": (ROOT / "docs" / "sbom.cdx.json").exists()
    and (ROOT / "docs" / "SBOM.md").exists(),
}

for name, ok in checks.items():
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
passed = sum(checks.values())
print(f"{passed}/{len(checks)} checks passed")
sys.exit(0 if passed == len(checks) else 1)
