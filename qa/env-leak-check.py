#!/usr/bin/env python3
"""Env-leak gate: no .env tracked, no secret values in UI/Pages files,
no env names with assigned values outside .env.example templates."""
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent.parent
git = shutil.which("git")
if git is None:
    print("FAIL env-leak check: git not found on PATH")
    sys.exit(1)
tracked = subprocess.check_output(
    [git, "ls-files"], cwd=ROOT, text=True).splitlines()
bad = []
for name in tracked:
    base = pathlib.PurePath(name).name
    if base.startswith(".env") and not base.endswith(".example"):
        bad.append(f"tracked env file: {name}")
    if name.endswith((".pem", ".key", ".p12")):
        bad.append(f"tracked key file: {name}")
SECRET = re.compile(
    r"(re_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{16,}"
    r"|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
ASSIGNED = re.compile(
    r"^(RESEND_API_KEY|BACKEND_API_TOKEN|BACKEND_AGENT_TOKEN"
    r"|LIVEKIT_API_SECRET|REDIS_URL|.*_SECRET|.*_PASSWORD)"
    r"\s*=\s*\S+", re.M)
for name in tracked:
    path = ROOT / name
    if not path.is_file() or path.suffix in (".png", ".jpg", ".lock"):
        continue
    text = path.read_text(encoding="utf-8", errors="ignore")
    if SECRET.search(text):
        bad.append(f"secret-shaped value in {name}")
    if not name.endswith(".example") and ASSIGNED.search(text) and "test" not in name:
        # Code reading env (os.environ.get) is fine; literal assignment is not.
        for line in text.splitlines():
            if ASSIGNED.match(line.strip()) and "..." not in line and "<" not in line:
                bad.append(f"literal env assignment in {name}")
# Pages artifact = index.html + assets only; env names must not carry values there.
for name in ["index.html"] + [f"assets/{p.name}" for p in (ROOT / "assets").iterdir()]:
    text = (ROOT / name).read_text(encoding="utf-8", errors="ignore")
    if SECRET.search(text) or ASSIGNED.search(text):
        bad.append(f"Pages file leak risk: {name}")
for item in sorted(set(bad)):
    print("FAIL", item)
print(f"env-leak check: {'FAIL' if bad else 'PASS'} ({len(tracked)} tracked files)")
sys.exit(1 if bad else 0)
