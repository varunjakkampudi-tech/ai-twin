#!/usr/bin/env python3
"""Dependency-free browser-surface E2E: serve staged public assets over
HTTP, fetch every referenced asset/route shell, assert CSP/a11y markers.
Not a substitute for Playwright/NVDA certification (documented)."""
import functools,http.server,pathlib,re,socketserver,threading,urllib.request,sys
ROOT=pathlib.Path(__file__).parent.parent
class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*a): pass
srv=socketserver.TCPServer(("127.0.0.1",0),functools.partial(H,directory=str(ROOT)))
threading.Thread(target=srv.serve_forever,daemon=True).start()
base=f"http://127.0.0.1:{srv.server_address[1]}"
def get(path):
    with urllib.request.urlopen(base+path,timeout=5) as r: return r.status,r.read().decode("utf-8","ignore")
fails=[]
status,html=get("/index.html")
if status!=200: fails.append("index not 200")
for marker in ('lang="en"','Skip to content','aria-label="Primary"','Content-Security-Policy',"worker-src 'self'",'role="status"'):
    if marker not in html: fails.append(f"missing {marker}")
for ref in sorted(set(re.findall(r'(?:src|href)="(assets/[^"]+)"',html))):
    st,_=get("/"+ref)
    if st!=200: fails.append(f"{ref} {st}")
st,sw=get("/sw.js")
if st!=200: fails.append("sw.js not served")
srv.shutdown()
print("\n".join("FAIL "+f for f in fails) or "PASS browser e2e shell/assets/CSP/a11y")
sys.exit(1 if fails else 0)
