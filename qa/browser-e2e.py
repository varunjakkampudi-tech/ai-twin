#!/usr/bin/env python3
"""Dependency-free browser-surface E2E: serve staged public assets over
HTTP, fetch every referenced asset/route shell, assert CSP/a11y markers.
Not a substitute for Playwright/NVDA certification (documented)."""
import functools
import http.client
import http.server
import pathlib
import re
import socketserver
import sys
import threading

ROOT = pathlib.Path(__file__).parent.parent


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass


server = socketserver.TCPServer(
    ("127.0.0.1", 0), functools.partial(Handler, directory=str(ROOT)))
threading.Thread(target=server.serve_forever, daemon=True).start()
port = int(server.server_address[1])


def get(path: str) -> tuple[int, str]:
    # Loopback-only fetch of a same-origin path via http.client: no URL
    # scheme is ever taken from input, so file:/custom schemes cannot
    # be reached (SAST S310 avoided by construction, not suppression).
    if not path.startswith("/") or "://" in path:
        raise ValueError(f"refusing non-local path {path!r}")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read().decode("utf-8", "ignore")
    finally:
        conn.close()


fails: list[str] = []
status, html = get("/index.html")
if status != 200:
    fails.append("index not 200")
for marker in ('lang="en"', "Skip to content", 'aria-label="Primary"',
               "Content-Security-Policy", "worker-src 'self'",
               'role="status"'):
    if marker not in html:
        fails.append(f"missing {marker}")
for ref in sorted(set(re.findall(r'(?:src|href)="(assets/[^"]+)"', html))):
    ref_status, _ = get("/" + ref)
    if ref_status != 200:
        fails.append(f"{ref} {ref_status}")
sw_status, _sw = get("/sw.js")
if sw_status != 200:
    fails.append("sw.js not served")
server.shutdown()
print("\n".join("FAIL " + f for f in fails)
      or "PASS browser e2e shell/assets/CSP/a11y")
sys.exit(1 if fails else 0)
