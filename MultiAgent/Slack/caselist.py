"""Run -> Slack list (via Slack's MCP server): one list per run, one row per unit.
Columns: Policy (the unit key, primary), Unit, Status, Assignee (local name from Slack/assignments.json).

    uv run python -m Slack.caselist <RunID>        (or "Slack list" in ReviewUI's Review tab)

First call creates the list; later calls update every row and add rows for units not listed yet. The list id,
its link and the row (record) ids are kept in the run file: data["slack_list"] = {"list_id", "url",
"records": {"<unit_id>": "Rec..."}, "updated"}. Only the list tools in config.json "list_tools" are called.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import datetime

from Slack import assignments, cases
from Slack.settings import Settings, load_settings
from Slack.summarize import _session

COLUMNS = [{"name": "Policy", "type": "text"}, {"name": "Unit", "type": "number"},
           {"name": "Status", "type": "text"}, {"name": "Assignee", "type": "text"}]


def rows(data: dict) -> list[dict]:
    """One row per unit: {"unit": id, "columns": {...}}."""
    local = assignments.for_run(str(data.get("run_id")))
    return [{"unit": u["unit_id"], "columns": {"Policy": str(u.get("key") or ""), "Unit": u["unit_id"],
                                               "Status": u.get("status", ""),
                                               "Assignee": local.get(u["unit_id"], "")}}
            for u in data.get("units", [])]


def list_url(reply: str) -> str:
    """The first https link in an MCP reply; stops at whitespace, a backslash (escaped \\n), ) ] quotes or *."""
    m = re.search(r"https://[^\s\\)\]\"'<>*]+", reply)
    return m.group(0).rstrip(".,") if m else ""


def _text(res) -> str:
    text = "".join(getattr(c, "text", "") for c in res.content)
    if res.is_error:
        raise RuntimeError(text[:300])
    return text


async def _call(session, cfg: Settings, tool: str, args: dict) -> str:
    if tool not in cfg.list_tools:
        raise RuntimeError(f"MCP tool {tool} is not in list_tools (Slack/config.json)")
    return _text(await session.call_tool(tool, args))


def sync(run_id: str, cfg: Settings | None = None) -> dict:
    """Create or update the run's Slack list; returns data["slack_list"]."""
    cfg = cfg or load_settings()
    path = cases.run_path(run_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    state = dict(data.get("slack_list") or {})
    records: dict[str, str] = dict(state.get("records") or {})

    async def work(session):
        if not state.get("list_id"):
            out = await _call(session, cfg, "slack_create_list",
                              {"name": f"Cases {run_id}", "columns": COLUMNS,
                               "description": f"Units of run {run_id}: policy, status, current assignee"})
            m = re.search(r"\bF[A-Z0-9]{6,}\b", out)
            if not m:
                raise RuntimeError(f"no list id in the reply: {out[:200]}")
            state["list_id"] = m.group(0)
            state["url"] = list_url(out)
        for r in rows(data):
            rec = records.get(str(r["unit"]))
            if rec:
                await _call(session, cfg, "slack_update_list_record",
                            {"list_id": state["list_id"], "record_id": rec, "updated_columns": r["columns"]})
            else:
                out = await _call(session, cfg, "slack_add_list_record",
                                  {"list_id": state["list_id"], "columns": r["columns"]})
                m = re.search(r"\bRec[A-Z0-9]+\b", out)
                if m:
                    records[str(r["unit"])] = m.group(0)

    asyncio.run(_session(cfg, work))
    state["records"] = records
    state["updated"] = datetime.now().isoformat(timespec="seconds")

    def put(d):  # one short write; the units may have changed meanwhile - only slack_list is replaced
        d["slack_list"] = state
    cases.update_run(path, put)
    return state


if __name__ == "__main__":
    print(json.dumps(sync(sys.argv[1]), indent=2))
