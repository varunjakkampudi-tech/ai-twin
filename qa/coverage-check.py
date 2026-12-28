#!/usr/bin/env python3
"""Coverage report + ratchet over the three Python test suites.

Runs the agent, backend and ops unit suites under coverage.py
(sources: agent/src, backend, ops; test files omitted), prints the
per-file report, appends a Markdown summary to $GITHUB_STEP_SUMMARY
when set, and fails when total coverage drops below --fail-under.

The suites already run as plain CI steps; this step re-runs them
under coverage so the number is measured, never estimated. No keys,
no network: same offline suites, same fail-closed behaviour.

Usage: python3 qa/coverage-check.py [--fail-under 85]
       [--per-file-floor 55]
Requires: coverage (pinned in .github/workflows/ci.yml).

Threshold parsing is strict (argparse): an unknown/misspelled flag,
a missing value, or a value outside 0-100 is an error, never a
silently disabled ratchet. ``--fail-under=85`` and ``--fail-under
85`` are both accepted. The per-file floor applies to backend/
modules (agent/ops are covered by the total ratchet); it fails
closed when no backend files were measured at all.
"""
import argparse
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).parent.parent
SOURCES = ",".join(str(ROOT / name) for name in ("agent/src", "backend", "ops"))
OMIT = "*/tests/*"
SUITES = [
    ("agent", ROOT / "agent", ["-m", "unittest", "discover", "-s", "tests"]),
    ("backend", ROOT,
     ["-m", "unittest", "discover", "-s", "backend/tests", "-t", "."]),
    ("ops", ROOT, ["-m", "unittest", "discover", "-s", "ops/tests"]),
]


def _threshold(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"threshold must be a number, got {text!r}")
    if not 0.0 <= value <= 100.0:
        raise argparse.ArgumentTypeError(
            f"threshold must be between 0 and 100, got {value}")
    return value


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Coverage report + ratchet over the Python suites.")
    parser.add_argument("--fail-under", type=_threshold, default=0.0,
                        help="minimum total coverage %% (0-100)")
    parser.add_argument("--per-file-floor", type=_threshold, default=0.0,
                        help="minimum coverage %% for each backend/ "
                             "module (0-100)")
    return parser.parse_args(argv)


def backend_files_below(files, floor):
    """(below, measured): backend modules under ``floor`` and how
    many backend modules were measured. ``measured == 0`` means the
    floor would pass vacuously and must be treated as a failure."""
    bad, measured = [], 0
    for name, info in files.items():
        normalized = name.replace("\\", "/")
        is_backend = (normalized.startswith("backend/")
                      or "/backend/" in normalized)
        if (is_backend and "/tests/" not in normalized
                and not normalized.endswith(("__main__.py", "__init__.py"))):
            measured += 1
            pct = info.get("summary", {}).get("percent_covered", 0)
            if pct < floor:
                bad.append(f"{name} {pct:.1f}%")
    return sorted(bad), measured


def main(argv):
    args = parse_args(argv)
    fail_under = args.fail_under
    per_file_floor = args.per_file_floor
    with tempfile.TemporaryDirectory() as tmp:
        data_file = str(pathlib.Path(tmp) / ".coverage")
        # Ops (and some agent) tests exercise scripts as subprocesses;
        # coverage.process_startup via sitecustomize makes those child
        # processes record into the same data file instead of showing
        # a misleading 0% for ops/.
        rc_file = pathlib.Path(tmp) / "coveragerc"
        rc_file.write_text(
            "[run]\n"
            f"data_file = {data_file}\n"
            f"source = {SOURCES}\n"
            f"omit = {OMIT}\n"
            "parallel = True\n", encoding="utf-8")
        # Guard: the suite process itself is `coverage run` (argv[0] is
        # the coverage entry point) and must not double-start; only
        # child scripts the tests spawn (ops/*.py etc.) record here.
        (pathlib.Path(tmp) / "sitecustomize.py").write_text(
            "import sys\n"
            "if 'coverage' not in sys.argv[0]:\n"
            "    import coverage\n"
            "    coverage.process_startup()\n",
            encoding="utf-8")
        env = dict(os.environ)
        env["COVERAGE_PROCESS_START"] = str(rc_file)
        env["PYTHONPATH"] = tmp + os.pathsep + env.get("PYTHONPATH", "")
        for name, cwd, args in SUITES:
            command = [sys.executable, "-m", "coverage", "run",
                       "--parallel-mode",
                       f"--data-file={data_file}",
                       f"--source={SOURCES}", f"--omit={OMIT}"]
            command += args
            print(f"coverage: running {name} suite", flush=True)
            proc = subprocess.run(command, cwd=cwd, env=env)
            if proc.returncode != 0:
                print(f"FAIL  coverage: {name} suite failed under "
                      f"coverage (exit {proc.returncode})")
                return proc.returncode
        combine = subprocess.run(
            [sys.executable, "-m", "coverage", "combine",
             f"--data-file={data_file}"],
            cwd=tmp, capture_output=True, text=True)
        if combine.returncode != 0:
            # Reporting from a partially combined data file could
            # pass the ratchet on one suite's numbers alone.
            print(combine.stdout, end="")
            print(combine.stderr, end="", file=sys.stderr)
            print("FAIL  coverage: combine failed; refusing to report "
                  "from partial data")
            return 1
        report = subprocess.run(
            [sys.executable, "-m", "coverage", "report",
             f"--data-file={data_file}", "--skip-covered",
             f"--fail-under={fail_under}"],
            cwd=ROOT, capture_output=True, text=True)
        print(report.stdout, end="")
        if report.stderr:
            print(report.stderr, end="", file=sys.stderr)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write("## Python coverage "
                             "(agent/src + backend + ops)\n\n```\n")
                handle.write(report.stdout)
                handle.write("```\n")
        if report.returncode != 0:
            print(f"FAIL  coverage: total below {fail_under}% ratchet")
            return 1
        if per_file_floor:
            import json as _json
            js = subprocess.run(
                [sys.executable, "-m", "coverage", "json",
                 f"--data-file={data_file}", "-o", "-"],
                cwd=ROOT, capture_output=True, text=True)
            if js.returncode != 0:
                print(js.stderr, end="", file=sys.stderr)
                print("FAIL  coverage: coverage json failed; per-file "
                      "floor cannot be verified")
                return 1
            try:
                files = _json.loads(js.stdout).get("files", {})
            except Exception:
                print("FAIL  coverage: could not parse coverage json")
                return 1
            bad, measured = backend_files_below(files, per_file_floor)
            if measured == 0:
                print("FAIL  coverage: no backend files measured; "
                      "per-file floor would pass vacuously")
                return 1
            if bad:
                print(f"FAIL  coverage: backend files below {per_file_floor}%: "
                      + ", ".join(sorted(bad)))
                return 1
            print(f"coverage: all backend files >= {per_file_floor}%")
    print("coverage: report above; ratchet passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
