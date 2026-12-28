#!/usr/bin/env python3
"""Real-browser E2E (Playwright/Chromium): every hash route renders,
no horizontal overflow, no console errors, landmarks present.
CI installs playwright+chromium; locally: pip install playwright &&
playwright install chromium. Fails (never skips silently) if missing
when AI_TWIN_REQUIRE_BROWSER_E2E=1."""
import functools, http.server, os, pathlib, socketserver, sys, threading
ROOT = pathlib.Path(__file__).parent.parent
ROUTES = ["", "#/studio", "#/account", "#/support", "#/terms",
          "#/privacy", "#/cookies", "#/admin", "#/settings",
          "#/knowledge", "#/notes", "#/live"]
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    msg = "playwright not installed"
    if os.environ.get("AI_TWIN_REQUIRE_BROWSER_E2E") == "1":
        print("FAIL", msg); sys.exit(1)
    print("SKIP", msg, "(set AI_TWIN_REQUIRE_BROWSER_E2E=1 in CI)"); sys.exit(0)
class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
srv = socketserver.TCPServer(("127.0.0.1", 0),
    functools.partial(H, directory=str(ROOT)))
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}/index.html"
fails = []
with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width in (390, 1280):
        page = browser.new_context(viewport={"width": width, "height": 900},bypass_csp=True).new_page()
        errors = []
        page.on("console", lambda m: errors.append(m.text)
                if m.type == "error" else None)
        axe = ROOT / "node_modules/axe-core/axe.min.js"
        if not axe.exists() and os.environ.get("AI_TWIN_REQUIRE_BROWSER_E2E") == "1":
            fails.append("axe-core missing (npm ci)"); axe = None
        for route in ROUTES:
            page.goto(base + route, wait_until="networkidle")
            if axe:
                page.add_script_tag(path=str(axe))
                violations = page.evaluate(
                    "async () => (await axe.run(document, {resultTypes:['violations']})).violations"
                    ".filter(v => ['serious','critical'].includes(v.impact))"
                    ".map(v => v.id + ':' + v.impact + ':' + v.nodes.length)")
                if violations:
                    fails.append(f"axe {route or '/'} @{width}: {violations[:5]}")
            overflow = page.evaluate(
                "document.documentElement.scrollWidth - innerWidth")
            if overflow > 1:
                fails.append(f"{route or '/'} @{width} overflow {overflow}px")
            if not page.query_selector("main"):
                fails.append(f"{route or '/'} @{width} missing <main>")
        real = [e for e in errors if "favicon" not in e and "frame-ancestors" not in e]
        if real:
            fails.append(f"console errors @{width}: {real[:3]}")
        page.close()
    browser.close()
srv.shutdown()
print("\n".join("FAIL " + f for f in fails)
      or f"PASS playwright+axe e2e {len(ROUTES)} routes x2 viewports")
sys.exit(1 if fails else 0)
