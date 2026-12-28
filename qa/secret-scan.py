#!/usr/bin/env python3
"""Gitleaks-style secret scan over tracked files (audit 2026-12-28).

Dependency-free. Scans `git ls-files` (or paths given on the command
line) for credential-shaped strings: private keys, cloud/API tokens,
JWTs and generic secret assignments. Placeholder values (example,
xxx, your-..., test/dummy, env lookups, template expressions) are
allowed; a real-looking value on a line can be exempted only with an
explicit ``secret-scan: allow`` marker on that same line, which code
review can see. Findings print file:line and the rule name only —
never the matched value.

Run: python3 qa/secret-scan.py [--self-test] [paths...]
"""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).parent.parent

# Patterns are assembled so this file does not match its own rules.
RULES = [
    ("private-key", re.compile(
        "BEGIN " + r"(?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY")),
    ("aws-access-key", re.compile(r"\bAKIA" + r"[0-9A-Z]{16}\b")),
    ("github-token", re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("openai-style-key", re.compile(r"\bsk-" + r"[A-Za-z0-9_-]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-" + r"[A-Za-z0-9-]{10,}\b")),
    ("google-api-key", re.compile(r"\bAIza" + r"[A-Za-z0-9_-]{20,}\b")),
    ("jwt", re.compile(
        r"\beyJ" + r"[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
        r"\.[A-Za-z0-9_-]{5,}\b")),
    ("bearer-literal", re.compile(
        r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{24,}")),
    ("generic-secret-assignment", re.compile(
        r"(?i)\b(?:api[_-]?key|secret|token|password|passwd|"
        r"client[_-]?secret|access[_-]?key)\b\s*[:=]\s*"
        r"['\"]([^'\"]{8,})['\"]")),
]

PLACEHOLDER = re.compile(
    r"(?i)example|placeholder|your[-_]|xxx|test|dummy|sample|"
    r"changeme|redacted|not[-_ ]?a[-_ ]?real|fake|"
    r"\$\{|process\.env|os\.environ|getenv|<[^>]+>|\.\.\.")

SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf",
                 ".woff", ".woff2", ".zip", ".gz"}
ALLOW_MARKER = "secret-scan: allow"


FIXTURE_MARKER = re.compile(
    r"(?i)wrong|test|fake|dummy|example|fixture|abcdef|secret|token")


def scan_text(text, path=None):
    """Return [(line_number, rule_name)] for one file's text.

    The generic-assignment rule alone is relaxed for obvious fixtures
    under a tests/ directory (values naming themselves wrong/test/
    secret/token fixtures). Credential-format rules (private keys,
    provider token shapes, JWTs) apply everywhere, tests included.
    """
    in_tests = bool(path) and "tests" in pathlib.Path(path).parts
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for name, pattern in RULES:
            match = pattern.search(line)
            if not match:
                continue
            value = match.group(1) if match.groups() else match.group(0)
            if PLACEHOLDER.search(value):
                continue
            if (name == "generic-secret-assignment" and in_tests
                    and FIXTURE_MARKER.search(value)):
                continue
            findings.append((number, name))
    return findings


def tracked_files():
    out = subprocess.run(
        [shutil.which("git") or "git", "ls-files", "-z"], cwd=ROOT,
        capture_output=True, text=True, check=True)
    return [ROOT / name for name in out.stdout.split("\0") if name]


def scan_paths(paths):
    findings = []
    scanned = 0
    for path in paths:
        if path.suffix.lower() in SKIP_SUFFIXES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary or unreadable: nothing text-shaped to leak
        scanned += 1
        for number, rule in scan_text(text, path):
            try:
                shown = path.relative_to(ROOT)
            except ValueError:
                shown = path
            findings.append(f"{shown}:{number}: {rule}")
    return scanned, findings


def self_test():
    # Fake secrets are assembled at runtime so no literal lands in git.
    fake = "sk-" + "A" * 24
    cases = {
        "detects api key": (f'key = "{fake}"\n', True),
        "detects private key": ("-----BEGIN " + "PRIVATE KEY-----\n", True),
        "detects generic assignment": (
            'pass' + 'word = "correct-horse-battery"\n', True),
        "allows placeholder": ('api_' + 'key = "your-api-key-here"\n', False),
        "allows example": ('tok' + 'en = "example-token-value"\n', False),
        "allows env lookup": ("token = os.environ['TOKEN']\n", False),
        "allows explicit marker": (
            f'key = "{fake}"  # {ALLOW_MARKER}\n', False),
        "clean code passes": ("def add(a, b):\n    return a + b\n", False),
    }
    failures = 0
    for name, (text, should_flag) in cases.items():
        flagged = bool(scan_text(text))
        ok = flagged == should_flag
        failures += 0 if ok else 1
        print(f"{'PASS' if ok else 'FAIL'}  secret-scan self-test: {name}")
    with tempfile.TemporaryDirectory() as tmp:
        probe = pathlib.Path(tmp) / "probe.txt"
        probe.write_text(f'key = "{fake}"\n', encoding="utf-8")
        _, found = scan_paths([probe])
        ok = len(found) == 1 and fake not in found[0]
        failures += 0 if ok else 1
        print(f"{'PASS' if ok else 'FAIL'}  secret-scan self-test: "
              "file scan reports rule without the value")
    return failures


def history_scan():
    """Scan added lines across git history (audit loop enforcement)."""
    import subprocess
    git = shutil.which("git")
    if git is None:
        print("secret-scan history: git not found on PATH")
        return 1
    out = subprocess.run([git, "log", "-p", "--no-color", "-U0"],
                         capture_output=True, text=True, cwd=ROOT)
    findings = []
    current = ""
    for line in out.stdout.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
        if line.startswith("+") and not line.startswith("+++"):
            for name, rule in RULES:
                if name == "generic-secret-assignment" and "/tests/" in current:
                    continue  # fixtures; credential-format rules still apply
                if rule.search(line) and ALLOW_MARKER not in line:
                    findings.append(f"history: {name}")
                    break
    print(f"secret-scan history: {len(findings)} finding(s)")
    return 1 if findings else 0


def main(argv):
    if "--history" in argv:
        return history_scan()
    if "--self-test" in argv:
        return 1 if self_test() else 0
    paths = [pathlib.Path(arg) for arg in argv] or tracked_files()
    scanned, findings = scan_paths(paths)
    for finding in findings:
        print(f"FAIL  secret-scan {finding}")
    print(f"secret-scan: {scanned} tracked text files scanned, "
          f"{len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
