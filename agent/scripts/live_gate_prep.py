#!/usr/bin/env python3
"""Generate live-gate prep artifacts + print the honest gate table.

Writes (gitignored agent/sessions/): disclosure-tile.html (OBS browser
source), obs-checklist.json (fill true/false per item during rig test),
stt-fixtures.json (Telugu/Hindi/English lines to speak), gate-table.json.
No keys, no network, no minutes spent. Live values stay NOT_MEASURED
until real runs supply samples.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AGENT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.config import Config, merge_env  # noqa: E402
from src.live_gates import (OBS_CHECKLIST, STT_FIXTURES,  # noqa: E402
                            disclosure_tile_html, gate_table)
from smoke_test import load_env_file  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=str(AGENT_DIR / ".env"))
    parser.add_argument("--out-dir", default=str(AGENT_DIR / "sessions"))
    args = parser.parse_args()
    env = merge_env(load_env_file(Path(args.env_file)), os.environ)
    config = Config.from_env(env)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "disclosure-tile.html").write_text(
        disclosure_tile_html(config.display_name), encoding="utf-8")
    (out / "obs-checklist.json").write_text(json.dumps(
        {i: None for i, _ in OBS_CHECKLIST}, indent=2), encoding="utf-8")
    (out / "stt-fixtures.json").write_text(
        json.dumps(STT_FIXTURES, indent=2, ensure_ascii=False), encoding="utf-8")
    table = gate_table(provider_env=env)
    (out / "gate-table.json").write_text(json.dumps(table, indent=2), encoding="utf-8")
    print(f"Artifacts in {out}: disclosure-tile.html, obs-checklist.json, "
          "stt-fixtures.json, gate-table.json")
    print(f"LiveKit region risk: {config.region_risk()}")
    for row in table:
        extra = f" missing={row['missing']}" if row.get("missing") else ""
        print(f"  GATE {row['status']}: {row['gate']}{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
