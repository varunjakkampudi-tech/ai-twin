#!/usr/bin/env python3
"""SAST gate: Ruff security rules (S) with a baseline ratchet.

Runs ``ruff check --select S`` over all non-test Python
(agent/src, agent/scripts, backend, ops, scripts, qa) and compares
finding counts per file+rule against qa/sast-baseline.json:

- a new finding, or more findings of a rule in a file than baselined,
  fails CI;
- fewer findings than baselined passes with a warning to shrink the
  baseline (the ratchet only tightens).

The baseline holds the pre-existing findings this gate was added
with (S310 urlopen on operator-configured URLs, S110/S112
try/except/pass in fail-closed paths). Fixing one means deleting its
baseline entry in the same change; adding an entry needs review
justification, exactly like a gitleaks allowlist entry.

Baseline justifications:
- backend/saas.py:S310 x1 -- _http_json builds a urllib Request only
  after _assert_outbound_url enforces https + OUTBOUND_HOSTS
  allowlist (api.resend.com/api.razorpay.com/api.stripe.com) + no
  credentials/private hosts; both call sites are literal https URLs
  and redirects are never followed (_urlopen_no_redirect).

Usage: python3 qa/sast-check.py [--ruff PATH] [--update-baseline]
"""
import collections
import contextlib
import json
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent.parent
BASELINE = ROOT / "qa" / "sast-baseline.json"
TARGETS = ["agent/src", "agent/scripts", "backend", "ops", "scripts", "qa"]


def run_ruff(ruff):
    proc = subprocess.run(
        # S603 (subprocess call audit) is ignored: every call site here
        # uses an argv list without shell=True, which S602 still catches.
        [ruff, "check", "--select", "S", "--ignore", "S603",
         "--output-format", "json",
         "--exclude", "*/tests/*", *TARGETS],
        cwd=ROOT, capture_output=True, text=True)
    if proc.returncode not in (0, 1):
        print(proc.stdout)
        print(proc.stderr, file=sys.stderr)
        raise SystemExit(f"ruff failed to run (exit {proc.returncode})")
    counts = collections.Counter()
    for finding in json.loads(proc.stdout or "[]"):
        path = pathlib.Path(finding["filename"])
        with contextlib.suppress(ValueError):
            path = path.relative_to(ROOT)
        counts[f"{path}:{finding['code']}"] += 1
    return dict(sorted(counts.items()))


def main(argv):
    ruff = shutil.which("ruff") or "ruff"
    if "--ruff" in argv:
        ruff = argv[argv.index("--ruff") + 1]
    current = run_ruff(ruff)
    if "--update-baseline" in argv:
        BASELINE.write_text(json.dumps(current, indent=2) + "\n",
                            encoding="utf-8")
        print(f"sast: baseline updated ({sum(current.values())} findings)")
        return 0
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    failures = []
    warnings = []
    for key in sorted(set(baseline) | set(current)):
        allowed = baseline.get(key, 0)
        found = current.get(key, 0)
        if found > allowed:
            failures.append(
                f"{key}: {found} finding(s), baseline allows {allowed}")
        elif found < allowed:
            warnings.append(
                f"{key}: {found} finding(s), baseline allows {allowed} "
                "— shrink qa/sast-baseline.json")
    for warning in warnings:
        print(f"WARN  sast {warning}")
    for failure in failures:
        print(f"FAIL  sast {failure}")
    print(f"sast: {sum(current.values())} finding(s), "
          f"{sum(baseline.values())} baselined, "
          f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
