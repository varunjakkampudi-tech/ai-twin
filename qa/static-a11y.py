#!/usr/bin/env python3
"""Static accessibility / responsive / labelling checks (audit #2 item 17).

Dependency-free. This is NOT an axe/Lighthouse/Playwright run and does not
replace one: it checks the static properties those tools would also flag
(lang, landmarks, labels, focus style, reduced motion, breakpoints,
viewport, contrast of the core palette pairs, preview labelling).
Run: python3 qa/static-a11y.py   (exit 1 on any failure)
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent
html = (ROOT / "index.html").read_text(encoding="utf-8")
js = (ROOT / "assets" / "app.js").read_text(encoding="utf-8")
lib = "".join(
    (ROOT / "assets" / name).read_text(encoding="utf-8")
    for name in ("lib.js", "content.js", "control.js", "import-validate.js"))
css = (ROOT / "assets" / "app.css").read_text(encoding="utf-8")


def luminance(hex_color):
    rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    rgb = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def contrast(fg, bg):
    lo, hi = sorted([luminance(fg), luminance(bg)])
    return (hi + 0.05) / (lo + 0.05)


# Core text/background pairs from assets/app.css :root (WCAG AA normal text = 4.5)
pairs = {
    "ink-on-ivory": ("#191919", "#faf7f0"),
    "mut-on-ivory": ("#555b66", "#faf7f0"),
    "white-on-navy": ("#ffffff", "#071a3d"),
    "navy-on-gold": ("#071a3d", "#d4a020"),
    "gold-dark-on-ivory": ("#8a6508", "#faf7f0"),
    "bad-on-white": ("#b3261e", "#ffffff"),
    "ok-on-white": ("#177245", "#ffffff"),
}
for name, (fg, bg) in pairs.items():
    print(f"contrast {name}: {contrast(fg, bg):.2f}:1")

checks = {
    "html-lang": bool(re.search(r'<html lang="[a-z-]+">', html)),
    "page-title": bool(re.search(r"<title>[^<]+</title>", html)),
    "viewport-meta": 'name="viewport"' in html and "width=device-width" in html,
    "skip-link": 'class="skip" href="#main"' in html,
    "main-landmark": '<main id="main"' in html,
    "nav-aria-label": 'aria-label="Primary"' in html,
    "menu-aria": "aria-expanded" in html and "aria-controls" in html,
    "live-region-toast": 'role="status"' in html and 'aria-live="polite"' in html,
    "focus-visible-style": ":focus-visible" in css,
    "reduced-motion": "prefers-reduced-motion" in css,
    "images-have-alt": all("alt=" in t for t in re.findall(r"<img[^>]*", html + js + lib)),
    "svg-decorative-or-labelled": all(
        ('aria-hidden="true"' in t or 'role="img"' in t)
        for t in re.findall(r"<svg[^>]*", html + js)),
    "labels-for-inputs": all(
        f'for="{i}"' in js + html
        for i in re.findall(r'<(?:input|textarea|select) id="([^"]+)"', js + html)
        if i != "import-data"),  # import-data has aria-label instead
    "import-input-aria-label": 'aria-label="Import JSON file"' in js,
    "buttons-have-type": all(
        'type=' in t for t in re.findall(r"<button[^>]*", js + html)),
    "breakpoint-1380": "@media(max-width:1380px)" in css,
    "breakpoint-1180": "@media(max-width:1180px)" in css,
    "breakpoint-1020-menu": "@media(max-width:1020px)" in css and ".menu{display:block}" in css,
    "breakpoint-640": "@media(max-width:640px)" in css,
    "fluid-type-clamp": css.count("clamp(") >= 5,
    "no-fixed-body-width": not re.search(r"body\{[^}]*width:\d+px", css),
    "preview-banner-all-routes": js.count("previewBanner()") >= 12,
    "takeover-control": 'id="session-takeover"' in js,
    "resume-and-emergency-controls": 'id="session-resume"' in js
    and 'id="session-emergency"' in js,
    "control-ack-live-region": 'id="control-ack"' in js
    and 'aria-live="polite"' in js.split('id="control-ack"')[1][:120],
    "emergency-banner-alert": 'role="alert"' in js
    and "Emergency stop is latched" in js,
    # Skip link must focus <main>, never hash-route to a 404.
    "skip-link-focuses-main": "main.focus(" in js
    and "event.preventDefault()" in js
    and "location.hash === '#main'" in js,
    "main-focusable": '<main id="main" tabindex="-1">' in html,
    # Mobile menu: Escape closes and returns focus to the menu button.
    "menu-escape-returns-focus": "event.key === 'Escape'" in js
    and "closeMenu(true)" in js and "menuButton.focus()" in js,
    "live-navigate-away-guard": "Leave the live preview?" in js
    and "restoringHash" in js,
    "backend-panel-labelled": 'id="backend-title"' in js
    and 'for="backend-url"' in js and 'for="backend-token"' in js
    and 'for="backend-consent-subject"' in js
    and 'aria-live="polite"' in js,
    # Live status / usage / participant consent / persistent panel
    # (audit 2026-12-28): phase is a live region, panel is labelled
    # and outside the routed view, helpers load before app.js.
    "live-phase-live-region": 'id="live-phase"' in js
    and 'aria-live="polite"' in js.split('id="live-phase"')[1][:160],
    "live-phase-states": all(
        f"{phase}:" in (ROOT / "assets" / "live-status.js").read_text(encoding="utf-8")
        for phase in ("listening", "thinking", "speaking", "paused")),
    "usage-panel": 'id="usage-panel"' in js and "Remaining minutes" in js
    and "Estimated cost" in js,
    "participant-consent-panel": 'id="participant-list"' in js
    and "data-participant-consent" in js
    and "declined consent" in js,
    "takeover-panel-persistent": 'id="takeover-panel"' in html
    and 'aria-label="Session control"' in html
    and 'id="panel-takeover"' in html and 'id="panel-emergency"' in html
    and "updateTakeoverPanel()" in js,
    "live-status-loaded-before-app": 0 < html.find("assets/live-status.js")
    < html.find("assets/app.js"),
    "confidential-sync-note": "Confidential data: browser storage" in js
    and "no automatic or background sync" in js,
    "pwa-manifest": 'rel="manifest"' in html and (ROOT / "manifest.webmanifest").exists(),
    "feedback-labelled": 'for="feedback-rating"' in js
    and 'for="feedback-message"' in js
    and 'id="feedback-status"' in js,
    **{f"contrast-aa-{n}": contrast(fg, bg) >= 4.5 for n, (fg, bg) in pairs.items()},
}

for name, ok in checks.items():
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
passed = sum(checks.values())
print(f"{passed}/{len(checks)} static a11y/responsive checks passed")
sys.exit(0 if passed == len(checks) else 1)
