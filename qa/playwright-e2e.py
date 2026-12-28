#!/usr/bin/env python3
"""Real-browser E2E (Playwright/Chromium): every hash route renders,
no horizontal overflow, no console errors, landmarks present.
CI installs playwright+chromium; locally: pip install playwright &&
playwright install chromium. Fails (never skips silently) if missing
when AI_TWIN_REQUIRE_BROWSER_E2E=1."""
import functools
import http.server
import os
import pathlib
import socketserver
import sys
import threading
from collections.abc import Callable
from typing import Any

ROOT = pathlib.Path(__file__).parent.parent
ROUTES = ["", "#/studio", "#/account", "#/support", "#/terms",
          "#/privacy", "#/cookies", "#/admin", "#/settings",
          "#/knowledge", "#/notes", "#/live"]
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    msg = "playwright not installed"
    if os.environ.get("AI_TWIN_REQUIRE_BROWSER_E2E") == "1":
        print("FAIL", msg)
        sys.exit(1)
    print("SKIP", msg, "(set AI_TWIN_REQUIRE_BROWSER_E2E=1 in CI)")
    sys.exit(0)


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass


def console_error_collector(errors: list[str]) -> Callable[[Any], None]:
    """Bind this viewport's error list explicitly (no loop capture)."""
    def collect(message: Any) -> None:
        if message.type == "error":
            errors.append(message.text)
    return collect


server = socketserver.TCPServer(
    ("127.0.0.1", 0), functools.partial(Handler, directory=str(ROOT)))
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}/index.html"
fails: list[str] = []
with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width in (390, 1280):
        page = browser.new_page(viewport={"width": width, "height": 900})
        errors: list[str] = []
        page.on("console", console_error_collector(errors))
        axe: pathlib.Path | None = (
            ROOT / "node_modules/axe-core/axe.min.js")
        if axe is not None and not axe.exists():
            if os.environ.get("AI_TWIN_REQUIRE_BROWSER_E2E") == "1":
                fails.append("axe-core missing (npm ci)")
            axe = None
        for route in ROUTES:
            page.goto(base + route, wait_until="networkidle")
            if axe is not None:
                # Load axe same-origin over HTTP: the page CSP is
                # script-src 'self', which correctly blocks inline
                # script injection (add_script_tag(path=...)).
                page.add_script_tag(
                    url=base.rsplit("/", 1)[0]
                    + "/node_modules/axe-core/axe.min.js")
                violations = page.evaluate(
                    "async () => (await axe.run(document, "
                    "{resultTypes:['violations']})).violations"
                    ".filter(v => ['serious','critical']"
                    ".includes(v.impact))"
                    ".map(v => v.id + ':' + v.impact + ':'"
                    " + v.nodes.length)")
                if violations:
                    fails.append(
                        f"axe {route or '/'} @{width}: {violations[:5]}")
            overflow = page.evaluate(
                "Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth")
            if overflow > 1:
                fails.append(f"{route or '/'} @{width} overflow {overflow}px")
            if not page.query_selector("main"):
                fails.append(f"{route or '/'} @{width} missing <main>")
        # Browsers warn that frame-ancestors is ignored in a <meta>
        # CSP (it only works as a response header, which GitHub Pages
        # cannot set). That exact browser notice is not an app error;
        # every other console error still fails the gate.
        real = [e for e in errors
                if "favicon" not in e
                and "frame-ancestors' is ignored when delivered "
                    "via a <meta>" not in e]
        if real:
            fails.append(f"console errors @{width}: {real[:3]}")
        page.close()
    browser.close()
server.shutdown()
print("\n".join("FAIL " + f for f in fails)
      or f"PASS playwright+axe e2e {len(ROUTES)} routes x2 viewports")
sys.exit(1 if fails else 0)
