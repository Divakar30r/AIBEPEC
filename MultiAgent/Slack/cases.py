"""The case post: one post per Policy# in the review channel, the case's status card.

Title (first line of the post, edited in place with chat.update):
    pending / rejected  ->  ⏳ Case <Policy#> · Run <RunID>:<UnitID> · pending <@Admin> <@User>
    accepted            ->  Case <Policy#> · Run <RunID>:<UnitID> · <@User>
    completed           ->  ✅ Case <Policy#> · Run <RunID>:<UnitID> · <@User> · Completed
Every other message goes into the post's thread. Each post also carries Slack message metadata
(event_type "case_status", payload {policy, run, unit, assignee, status}) for MCP / API readers.

The post's id (channel + ts) is kept in the run file: units[i]["slack"] = {"channel", "ts", "admin", "user",
"status", ...}. Used by the bot and by the ReviewUI backend (completed on app, thread summary).
"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT / "DataGenerator", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

EVENT_TYPE = "case_status"
_LOCK = threading.Lock()


# --------------------------------------------------------------------------- run files
def runs_dir() -> Path:
    from settings import load_config  # DataGenerator settings

    return Path(os.environ.get("REVIEWUI_RUNS_DIR") or load_config().output_dir)


def run_path(run_id: str) -> Path:
    return runs_dir() / f"run_{run_id}.json"


def find_policy(policy: str) -> tuple[str, int] | None:
    """(run_id, unit_id) of the unit whose key is this Policy#, newest run first; None when it exists nowhere."""
    for p in sorted(runs_dir().glob("run_*.json"), reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for u in d.get("units", []):
            if str(u.get("key")) == policy:
                return str(d.get("run_id", p.stem[4:])), int(u["unit_id"])
    return None


def find_post(channel: str, ts: str) -> tuple[str, int, dict] | None:
    """(run_id, unit_id, unit) of the case whose post is channel/ts - used for commands inside a thread."""
    for p in sorted(runs_dir().glob("run_*.json"), reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for u in d.get("units", []):
            s = u.get("slack") or {}
            if s.get("ts") == ts and s.get("channel") == channel:
                return str(d.get("run_id", p.stem[4:])), int(u["unit_id"]), u
    return None


def unit_of(path: Path, unit_id: int) -> dict | None:
    d = json.loads(path.read_text(encoding="utf-8"))
    return next((u for u in d.get("units", []) if u.get("unit_id") == unit_id), None)


def update_run(path: Path, fn: Callable[[dict], Any]) -> Any:
    """Read-modify-write a run file (atomic replace). Kept short: the ReviewUI backend writes the same files
    under its own lock in another process."""
    with _LOCK:
        d = json.loads(path.read_text(encoding="utf-8"))
        out = fn(d)
        tmp = path.with_suffix(".slack.tmp")
        tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        return out


def update_unit(path: Path, unit_id: int, fn: Callable[[dict], None]) -> dict | None:
    """Change one unit of a run file (see update_run)."""
    def one(d):
        u = next((x for x in d.get("units", []) if x.get("unit_id") == unit_id), None)
        if u is not None:
            fn(u)
        return u
    return update_run(path, one)


def set_slack(path: Path, unit_id: int, **kv: Any) -> dict | None:
    return update_unit(path, unit_id, lambda u: u.setdefault("slack", {}).update(kv))


# --------------------------------------------------------------------------- the post
def title(policy: str, run: str, unit: int, status: str, user: str | None, admin: str | None) -> str:
    case = f"Case {policy} · Run {run}:{unit}"
    who = f"<@{user}>" if user else ""
    if status == "completed":
        return f"✅ *{case}* · {who} · Completed"
    if status == "accepted":
        return f"*{case}* · {who}"
    return f"⏳ *{case}* · pending " + " ".join(f"<@{x}>" for x in (admin, user) if x)  # pending / rejected


def _post_args(s: dict, policy: str, run: str, unit: int, local: str | None) -> dict:
    t = title(policy, run, unit, s["status"], s.get("user"), s.get("admin"))
    return {"text": t.replace("*", ""),
            "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": t}}],
            "metadata": {"event_type": EVENT_TYPE,
                         "event_payload": {"policy": policy, "run": run, "unit": unit, "assignee": local or "",
                                           "status": s["status"]}}}


def show(client, path: Path, unit_id: int, channel: str, *, local: str | None = None, **kv: Any) -> dict:
    """Set the case's state (status / user / admin) and create or update its post. Returns the unit's slack dict."""
    u = unit_of(path, unit_id) or {}
    s = {**(u.get("slack") or {}), **kv}
    run = path.stem[4:]
    args = _post_args(s, str(u.get("key")), run, unit_id, local)
    if s.get("ts"):
        client.chat_update(channel=s["channel"], ts=s["ts"], **args)
    else:
        r = client.chat_postMessage(channel=channel, **args)
        s["channel"], s["ts"] = r["channel"], r["ts"]
    set_slack(path, unit_id, **s)
    return s


def reply(client, s: dict, text: str, blocks: list | None = None) -> None:
    client.chat_postMessage(channel=s["channel"], thread_ts=s["ts"], text=text,
                            **({"blocks": blocks} if blocks else {}))


# --------------------------------------------------------------------------- completed on app (ReviewUI)
def mark_completed(path: Path, client=None) -> list[int]:
    """Units of this run file that are completed and have a case post not yet marked: ✅ on the title and
    'Completed on app' in the thread. No Slack token / no post -> nothing. Never raises (the app goes on)."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        todo = [u for u in d.get("units", []) if u.get("status") == "completed"
                and (u.get("slack") or {}).get("ts") and (u.get("slack") or {}).get("status") != "completed"]
        if not todo:
            return []
        if client is None:
            from slack_sdk import WebClient

            from Slack.settings import load_settings

            token = load_settings().bot_token
            if not token:
                return []
            client = WebClient(token=token)
        from Slack import assignments

        local = assignments.for_run(path.stem[4:])
        done = []
        for u in todo:
            s = show(client, path, u["unit_id"], u["slack"]["channel"], local=local.get(u["unit_id"]),
                     status="completed")
            reply(client, s, "Completed on app")
            done.append(u["unit_id"])
        return done
    except Exception as e:  # Slack down / bad token: the app must not fail because of it
        print(f"Slack: could not mark completed cases: {e}", file=sys.stderr)
        return []
