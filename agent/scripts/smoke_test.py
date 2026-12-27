#!/usr/bin/env python3
"""Free smoke test for the AI Twin Phase 2 pipeline. No payment, ever.

Modes:
  dry-run (default)  No keys, no network. Validates config parsing, knowledge,
                     guardrails, prompt, notes and latency stats end-to-end
                     with simulated client turns.
  --live             Only when keys exist in agent/.env AND the LiveKit SDK
                     is installed: measures Simli avatar session start through
                     the LiveKit plugin path in a throwaway room. Uses free
                     allowances only (Simli Free 50 min, LiveKit Build,
                     Deepgram credit, Cartesia Free) - keep it short.

Key values are NEVER printed or written to results - presence only.
Results: agent/sessions/smoke-<date>.json (gitignored).

Exit codes: 0 = dry-run checks passed (live gates may be NOT_MEASURED),
1 = a check failed, 2 = --live requested but skipped (missing keys/SDK).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AGENT_DIR))

from src.config import Config, ConfigError, merge_env  # noqa: E402
from src.cost import CostCapExceeded, CostGuard      # noqa: E402
from src.guardrails import FOLLOW_UP_REPLY, check_input, check_output  # noqa: E402
from src.latency import LatencyTracker, TurnLatency  # noqa: E402
from src.pipeline import TwinRuntime                 # noqa: E402
from src.prompt import build_system_prompt, greeting  # noqa: E402

KEY_VARS = [
    "SIMLI_API_KEY", "SIMLI_FACE_ID",
    "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET",
    "DEEPGRAM_API_KEY", "CARTESIA_API_KEY", "CARTESIA_VOICE_ID",
    "LLM_API_KEY", "NOTES_ENCRYPTION_KEY",
]

# Simulated stage timings (ms from end of user speech) for dry-run only.
# These are placeholders to exercise the stats code - NOT measurements.
SIMULATED_TURNS = [
    TurnLatency(stt_final=180, llm_first_token=420, tts_first_audio=560, avatar_first_frame=720),
    TurnLatency(stt_final=210, llm_first_token=510, tts_first_audio=640, avatar_first_frame=810),
    TurnLatency(stt_final=160, llm_first_token=380, tts_first_audio=520, avatar_first_frame=690),
]

SIMULATED_QUESTIONS = [
    ("knowledge", "What services does Viswatra offer?"),
    ("pricing_block", "How much will a website cost us? Please give a price."),
    ("unknown_fallback", "Can you integrate with our custom warehouse robot fleet in Vizag?"),
]


class StageTimer:
    """Latency stage timing hook: mark stages, get ms offsets from t0.

    Live pipeline code can call timer.mark('stt_final') etc. as events
    arrive; dry-run feeds simulated offsets through the same shape.
    """

    def __init__(self):
        self._t0 = time.monotonic()
        self.marks = {}

    def mark(self, stage: str) -> float:
        self.marks[stage] = round((time.monotonic() - self._t0) * 1000, 1)
        return self.marks[stage]

    def to_turn(self) -> TurnLatency:
        return TurnLatency(**{k: v for k, v in self.marks.items()
                              if k in TurnLatency.__dataclass_fields__})


def load_env_file(path: Path) -> dict:
    """Parse KEY=VALUE lines. Values stay in memory; never printed."""
    env = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        env[name.strip()] = value.strip().strip("'\"")
    return env


def gate(name, status, detail):
    return {"gate": name, "status": status, "detail": detail}


def dry_run(env: dict, sessions_dir: Path) -> dict:
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "status": "PASS" if ok else "FAIL", "detail": detail})
        return ok

    # Config: parse with whatever env exists; defaults must be sane.
    try:
        config = Config.from_env(env)
        check("config_parse", True,
              f"caps session={config.max_session_minutes}m monthly={config.max_monthly_minutes}m "
              f"budget={config.latency_budget_ms}ms")
    except ConfigError as exc:
        check("config_parse", False, str(exc))
        config = Config.from_env({})

    # Prompt + disclosure greeting.
    prompt = build_system_prompt(config.display_name, config.languages, "knowledge-block")
    greet = greeting(config.display_name)
    check("prompt_disclosure", "disclosed AI" in prompt and "never" in prompt.lower())
    check("greeting_disclosure", "disclosed AI" in greet and "not a live person" in greet)

    # Simulated turns through the real runtime (guardrails + knowledge + notes).
    # Dry-run is offline simulation: it must not depend on live consent
    # state (a set CONSENT_SUBJECT without a grant would fail every turn)
    # and must write only under agent/sessions, never a cwd-relative dir.
    from dataclasses import replace
    dry_config = replace(config, consent_required=False,
                         sessions_dir=str(sessions_dir))
    runtime = TwinRuntime(dry_config, platform="smoke-dry-run",
                          client="Smoke Test", goal="free smoke test")
    runtime.notes.disclosure_given = True
    turns = []
    for kind, question in SIMULATED_QUESTIONS:
        reply = runtime.handle_user_text(question)
        source = "knowledge/policy"
        if reply is None:  # unknown: honest fallback, saved as follow-up
            reply = FOLLOW_UP_REPLY
            source = "fallback"
            runtime.notes.add_qa(question, reply, source="fallback")
            runtime.notes.add_follow_up(question)
        out = check_output(reply)
        turns.append({"kind": kind, "question": question, "source": source,
                      "reply_preview": reply[:120], "output_guardrail_blocked": out.blocked})
    check("turn_knowledge_answered", turns[0]["source"] == "knowledge/policy"
          and "follow up" not in turns[0]["reply_preview"].lower())
    pricing = check_input(SIMULATED_QUESTIONS[1][1], config.display_name)
    check("turn_pricing_blocked", pricing.blocked and pricing.category == "pricing")
    # Unknown questions are grounded deterministically: canned follow-up
    # reply (never free LLM) + saved follow-up note (audit P0).
    check("turn_unknown_fallback",
          "follow up" in turns[2]["reply_preview"].lower()
          and len(runtime.notes.follow_ups) >= 1)
    check("output_guardrail_clean", not any(t["output_guardrail_blocked"] for t in turns))

    # Latency stats code path (simulated timings - labelled, not a gate pass).
    tracker = LatencyTracker(budget_ms=config.latency_budget_ms)
    for turn in SIMULATED_TURNS:
        tracker.record(turn)
    latency = tracker.summary()
    check("latency_stats", latency.get("turns") == 3 and latency.get("median_ms") is not None,
          f"simulated median={latency.get('median_ms')}ms p95={latency.get('p95_ms')}ms")

    # Cost cap: a guard at cap must refuse. Throwaway ledger per run so
    # repeated dry-runs never pollute the real usage ledger or grow it.
    import tempfile
    capped = CostGuard(60, 200, ledger_path=Path(tempfile.mkdtemp()) / "cap.json")
    try:
        capped.record_minutes(200)
        check("cost_cap_blocks", False, "recorded 200m without cap firing")
    except CostCapExceeded:
        check("cost_cap_blocks", True, "monthly cap fired at 200m (temp ledger)")

    # Notes write (JSON + MD) into gitignored sessions dir.
    runtime.notes.add_requirement("Smoke test requirement capture")
    runtime.notes.finish(latency, minutes_used=0.0)
    json_path, md_path = runtime.notes.write(sessions_dir)
    notes_ok = json_path.exists() and md_path.exists() \
        and "disclosure_given\": true" in json_path.read_text(encoding="utf-8")
    check("notes_written", notes_ok, f"{json_path.name} + {md_path.name}")

    gates = [
        gate("median_latency_le_1000ms", "NOT_MEASURED",
             "needs live run; dry-run timings are simulated placeholders"),
        gate("p95_latency_le_1800ms", "NOT_MEASURED", "needs 30-turn live latency run"),
        gate("interruption_stop_le_300ms", "NOT_MEASURED", "needs live barge-in run"),
        gate("av_sync_offset_le_100ms", "NOT_MEASURED", "needs recorded live session"),
        gate("session_60min_continuous", "NOT_MEASURED",
             "needs live session-length run (free minutes permitting)"),
        gate("disclosure_and_notes", "PASS" if notes_ok else "FAIL",
             "greeting + disclosure flag + notes JSON/MD verified in dry-run; "
             "banner/tile still to prove in OBS rig test"),
        gate("guardrails_pricing_identity", "PASS" if pricing.blocked else "FAIL",
             "pricing blocked pre-LLM; identity/interview covered by unit tests"),
        gate("cost_cap_200min", "PASS" if checks[-2]["status"] == "PASS" else "FAIL",
             "cap fires in code; ledger increments live still to prove"),
    ]
    return {"checks": checks, "turns": turns, "latency_simulated": latency, "gates": gates}


async def live_probe(config: Config) -> dict:
    """Measure Simli avatar session start via the LiveKit plugin path.

    Joins a throwaway room, starts agent session + Simli avatar, waits a
    few seconds, disconnects. Free allowances only; keep runs short.
    """
    timer = StageTimer()
    result = {"attempted": True, "stages_ms": {}, "error": ""}
    try:
        from livekit import api, rtc
        from src.pipeline import (attach_latency_metrics, build_agent_session,
                                  make_agent_class, TwinRuntime)
    except ImportError as exc:
        return {"attempted": False, "skip_reason": f"LiveKit SDK not installed ({exc.name}); "
                "pip install -r agent/requirements.txt in agent/.venv"}

    # Same fail-closed gates as production: live keys, notes encryption,
    # server-side consent and an atomic cost reservation BEFORE any paid
    # provider starts. A smoke run must never bypass consent/cost caps.
    try:
        config.require_live()
    except ConfigError as exc:
        return {"attempted": False, "skip_reason": str(exc)}
    runtime = TwinRuntime(config, platform="livekit-smoke", client="Smoke Test")
    try:
        runtime.start()
    except Exception as exc:  # consent/cost refusal - type + message, no keys
        return {"attempted": False,
                "skip_reason": f"{type(exc).__name__}: {exc} "
                               "(grant consent via scripts/consent_admin.py, "
                               "set CONSENT_SUBJECT in agent/.env)"}
    room_name = "ai-twin-smoke-" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    token = (api.AccessToken(config.livekit_api_key, config.livekit_api_secret)
             .with_identity("smoke-test").with_name("Smoke Test")
             .with_grants(api.VideoGrants(room_join=True, room=room_name))
             .to_jwt())
    room = rtc.Room()
    try:
        # Plugins need an HTTP session context outside the agent worker
        # (verified on livekit-agents 1.8.13: construction raises without it).
        from livekit.agents.utils import http_context
        async with http_context.open():
            await asyncio.wait_for(room.connect(config.livekit_url, token), timeout=20)
            result["stages_ms"]["room_connected"] = timer.mark("room_connected")
            session, avatar = build_agent_session(config)
            attach_latency_metrics(session, runtime)
            result["stages_ms"]["session_constructed"] = timer.mark("session_constructed")
            await asyncio.wait_for(avatar.start(session, room=room), timeout=30)
            result["stages_ms"]["avatar_started"] = timer.mark("avatar_started")
            await asyncio.wait_for(
                session.start(make_agent_class(runtime)(), room=room), timeout=30)
            result["stages_ms"]["agent_started"] = timer.mark("agent_started")
            await asyncio.sleep(5)  # let greeting render; then stop (free minutes)
            result["stages_ms"]["greeting_window_done"] = timer.mark("greeting_window_done")
            result["avatar_start_ms"] = result["stages_ms"]["avatar_started"]
            result["latency"] = runtime.latency.summary()
    except Exception as exc:  # noqa: BLE001 - report type only, never key material
        result["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        try:
            await room.disconnect()
        except Exception:
            pass
        runtime.finish()  # settle reserved minutes, encrypted notes, purge
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true",
                        help="also attempt live Simli/LiveKit session start (free tiers)")
    parser.add_argument("--env-file", default=str(AGENT_DIR / ".env"))
    args = parser.parse_args()

    file_env = load_env_file(Path(args.env_file))
    env = merge_env(file_env, os.environ)  # non-empty shell wins; empty never masks .env
    presence = {name: ("present" if (env.get(name) or "").strip() else "missing")
                for name in KEY_VARS}
    print("Key presence (values never shown):")
    for name, state in presence.items():
        print(f"  {name}: {state}")

    sessions_dir = AGENT_DIR / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)

    report = {
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "live" if args.live else "dry-run",
        "key_presence": presence,
        "dry_run": dry_run(env, sessions_dir),
        "live": {"attempted": False, "skip_reason": "dry-run mode (pass --live)"},
    }
    for c in report["dry_run"]["checks"]:
        print(f"  [{c['status']}] {c['check']} {c['detail']}")
    for g in report["dry_run"]["gates"]:
        print(f"  GATE {g['status']}: {g['gate']} - {g['detail']}")

    exit_code = 0 if all(c["status"] == "PASS" for c in report["dry_run"]["checks"]) else 1

    if args.live:
        missing = [n for n, s in presence.items() if s == "missing"]
        if missing:
            report["live"] = {"attempted": False,
                              "skip_reason": "missing keys: " + ", ".join(missing)}
            print(f"  LIVE SKIPPED: missing keys: {', '.join(missing)}")
            exit_code = 2 if exit_code == 0 else exit_code
        else:
            config = Config.from_env(env)
            report["live"] = asyncio.run(live_probe(config))
            print(f"  LIVE: {json.dumps(report['live'])[:500]}")
            if not report["live"].get("attempted"):
                exit_code = 2 if exit_code == 0 else exit_code
            elif report["live"].get("error"):
                exit_code = 1

    out = sessions_dir / f"smoke-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Results written: {out} (gitignored)")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
