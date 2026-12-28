#!/usr/bin/env python3
"""Static H01 gate: no horizontal overflow guards present."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).parent.parent
css = (ROOT / "assets" / "app.css").read_text(encoding="utf-8")
checks = {
    "no-page-overflow-clipping": "overflow-x:clip" not in css and "body{overflow-x:hidden" not in css,
    "nav-scrolls": "overflow-x:auto" in css and "min-width:0" in css,
    "media-max-width": "img,svg,video,canvas{max-width:100%}" in css,
    "grid-min-width-0": ".grid>*" in css,
    "flex-children-min-width-0": ".actions>*" in css,
    "long-strings-wrap": "a,button,.btn{max-width:100%;overflow-wrap:anywhere}" in css,
    "form-controls-shrink": "input,select,textarea{min-width:0}" in css,
    "booking-panel-wraps": ".booking-item{min-width:0;overflow-wrap:anywhere}" in css
    and ".booking-recovery" in css,
    "latency-tracks-shrink": "minmax(0,190px)" in css
    and "minmax(0,1fr)" in css,
    "toolbar-grow-capped": "min-width:min(220px,100%)" in css,
}
for name, ok in checks.items():
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
sys.exit(0 if all(checks.values()) else 1)
