"""Unit assignments: {"<run_id>:<unit_id>": "<local user name>"} in Slack/assignments.json.
Only accepted assignments are recorded; no history (planned via MCP). Env SLACK_ASSIGNMENTS_PATH overrides (tests)."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
_LOCK = threading.Lock()


def path() -> Path:
    return Path(os.environ.get("SLACK_ASSIGNMENTS_PATH") or HERE / "assignments.json")


def load() -> dict[str, str]:
    p = path()
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def assign(run_id: str, unit_id: int | str, user: str) -> None:
    """Record (or replace) the assignee of one unit."""
    with _LOCK:
        data = load()
        data[f"{run_id}:{unit_id}"] = user
        p = path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(p)


def for_run(run_id: str) -> dict[int, str]:
    """{unit_id: user} for one run."""
    out = {}
    for k, v in load().items():
        r, _, u = k.rpartition(":")
        if r == str(run_id) and u.isdigit():
            out[int(u)] = v
    return out
