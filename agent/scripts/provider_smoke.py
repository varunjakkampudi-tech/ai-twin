#!/usr/bin/env python3
"""Per-provider smoke checks - fail-closed, free, keys never printed.

Default (dry): presence booleans + exact owner paste-steps for anything
missing. No network. Exit 0 if all selected providers ready, else 2.

--live (only when keys present): minimal free auth probes that consume no
session minutes - Deepgram/Cartesia HTTPS auth check (status code only),
LiveKit local token mint (SDK), Simli/LLM/notes config validation (the
real Simli session-start probe stays in smoke_test.py --live so free
minutes are spent in exactly one place). Any missing key = NOT_MEASURED
with paste-steps, no network call for that provider. Exit 1 on auth FAIL.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AGENT_DIR))

from src.config import merge_env  # noqa: E402
from src.live_gates import PROVIDERS, missing_key_message, provider_status  # noqa: E402
from smoke_test import load_env_file  # noqa: E402  (same dir when run as script)


def _auth_probe(url, headers):
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception as exc:  # network/DNS - report type only
        return f"error:{type(exc).__name__}"


def live_probe(provider, env):
    if provider == "deepgram":
        code = _auth_probe("https://api.deepgram.com/v1/projects",
                           {"Authorization": f"Token {env['DEEPGRAM_API_KEY']}"})
    elif provider == "cartesia":
        code = _auth_probe("https://api.cartesia.ai/voices",
                           {"X-API-Key": env["CARTESIA_API_KEY"],
                            "Cartesia-Version": "2024-06-10"})
    elif provider == "livekit":
        try:
            from livekit import api
            api.AccessToken(env["LIVEKIT_API_KEY"], env["LIVEKIT_API_SECRET"]) \
                .with_identity("smoke-test").to_jwt()
            return {"status": "PASS", "detail": "local token mint ok (no room joined, 0 minutes)"}
        except ImportError:
            return {"status": "NOT_MEASURED",
                    "detail": "LiveKit SDK not installed; pip install -r agent/requirements.txt"}
        except Exception as exc:
            return {"status": "FAIL", "detail": f"token mint {type(exc).__name__}"}
    elif provider == "simli":
        return {"status": "NOT_MEASURED",
                "detail": "keys present; session-start probe is smoke_test.py --live "
                          "(single place that spends free Simli minutes)"}
    elif provider == "notes":
        from src.config import Config, ConfigError
        try:
            Config.from_env(env).require_live()
        except ConfigError as exc:
            if "NOTES_ENCRYPTION_KEY" in str(exc) and "Missing" not in str(exc):
                return {"status": "FAIL", "detail": "notes key is not base64 32-byte"}
        return {"status": "PASS", "detail": "notes encryption key format ok"}
    else:  # llm: no free auth probe without spending tokens
        return {"status": "NOT_MEASURED",
                "detail": "key present; first LLM call happens in smoke_test.py --live"}
    if code == 200:
        return {"status": "PASS", "detail": "auth probe HTTP 200 (no minutes/credits spent)"}
    if code in (401, 403):
        return {"status": "FAIL", "detail": f"auth probe HTTP {code} - key rejected"}
    return {"status": "NOT_MEASURED", "detail": f"auth probe result {code}"}


def exit_code_for(results) -> int:
    """FAIL (1) dominates NOT_MEASURED (2): an auth failure must never be
    masked as a mere skip by a later unmeasured provider."""
    statuses = {r["status"] for r in results.values()}
    if "FAIL" in statuses:
        return 1
    if "NOT_MEASURED" in statuses:
        return 2
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default="all",
                        choices=["all", *PROVIDERS])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--env-file", default=str(AGENT_DIR / ".env"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    env = merge_env(load_env_file(Path(args.env_file)), os.environ)
    status = provider_status(env)
    selected = list(PROVIDERS) if args.provider == "all" else [args.provider]
    results = {}
    for name in selected:
        st = status[name]
        if not st["ready"]:
            results[name] = {"status": "NOT_MEASURED", "missing": st["missing"],
                             "message": missing_key_message(name, st["missing"])}
        elif args.live:
            results[name] = live_probe(name, env)
        else:
            results[name] = {"status": "READY",
                             "detail": "keys present (booleans only); run --live to probe"}
    exit_code = exit_code_for(results)
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for name, r in results.items():
            print(f"[{r['status']}] {name}: {r.get('message') or r.get('detail')}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
