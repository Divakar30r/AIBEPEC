"""Case thread -> unit Notes: the Slack MCP server reads the case post's thread, the LLM summarises it, and the
summary is stored in the run file (units[i]["slack"]["summary"], "summary_at").

    uv run python -m Slack.summarize <RunID> <UnitID>      (or the unit window's button in ReviewUI)
    uv run python -m Slack.summarize --tools               (list the MCP server's tools and arguments)

MCP server: Slack's hosted server (Slack/config.json "mcp".url, Streamable HTTP) with the user token
SLACK_USER_TOKEN from Slack/.env. Read-only: only the tools in "allowed_tools" are called.
LLM: HF router (OpenAI-compatible), settings in Slack/settings.py, prompts in Slack/prompts.py.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

from Slack import cases, prompts
from Slack.settings import Settings, load_settings


def _client(cfg: Settings):
    from mcp.shared._httpx_utils import create_mcp_http_client

    if not cfg.user_token:
        raise RuntimeError("SLACK_USER_TOKEN (xoxp-) is not set in Slack/.env - needed for Slack's MCP server")
    return create_mcp_http_client(headers={"Authorization": f"Bearer {cfg.user_token}"})


async def _session(cfg: Settings, work):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with _client(cfg) as http, streamable_http_client(cfg.mcp_url, http_client=http) as streams:
        read, write = streams[0], streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await work(session)


async def list_tools(cfg: Settings) -> list[dict]:
    """The server's tools with their input schemas (to check names / arguments)."""
    async def work(session):
        return [{"name": t.name, "args": (t.input_schema or {}).get("properties", {}),
                 "required": (t.input_schema or {}).get("required", [])} for t in (await session.list_tools()).tools]
    return await _session(cfg, work)


def _thread_args(schema: dict, channel: str, ts: str) -> dict:
    """Map channel / thread ts onto the tool's own argument names (e.g. channel_id, message_ts)."""
    args = {}
    for name in (schema.get("required") or schema.get("properties") or {}):  # slack_read_thread: channel_id, message_ts
        n = name.lower()
        if "channel" in n:
            args[name] = channel
        elif n.endswith("ts") or "thread" in n or "timestamp" in n:
            args[name] = ts
    return args


async def _thread_via_mcp(cfg: Settings, channel: str, ts: str) -> str:
    """The thread's text, read with the one allowed read tool. Any other tool is refused here (read-only)."""
    if cfg.thread_tool not in cfg.allowed_tools:
        raise RuntimeError(f"MCP tool {cfg.thread_tool} is not in allowed_tools (Slack/config.json)")

    async def work(session):
        tool = next((t for t in (await session.list_tools()).tools if t.name == cfg.thread_tool), None)
        if tool is None:
            raise RuntimeError(f"Slack MCP server has no tool {cfg.thread_tool} - run: uv run python -m Slack.summarize --tools")
        res = await session.call_tool(cfg.thread_tool, _thread_args(tool.input_schema or {}, channel, ts))
        text = "".join(getattr(c, "text", "") for c in res.content)
        if res.is_error:
            raise RuntimeError(f"MCP {cfg.thread_tool}: {text[:300]}")
        return text
    return await _session(cfg, work)


def thread_text(raw: str, cfg: Settings) -> str:
    """JSON {messages: [...]} -> 'user: text' lines; any other reply (text / markdown) is used as it is."""
    try:
        data = json.loads(raw)
        msgs = data.get("messages", []) if isinstance(data, dict) else data
        lines = [f"{m.get('user') or m.get('bot_id') or '?'}: {m.get('text', '')}" for m in msgs[: cfg.max_messages]]
        text = "\n".join(lines)
    except (json.JSONDecodeError, AttributeError, TypeError):
        text = raw
    return text[-cfg.max_chars:]


def _llm(system: str, user: str, cfg: Settings) -> str:
    from openai import OpenAI

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from Evals import tracing  # LangSmith; no-op without a key

    if not cfg.hf_token:
        raise RuntimeError("HUGGINGFACEHUB_API_TOKEN is not set in Slack/.env (see Slack/.env.example)")
    client = tracing.client(OpenAI(base_url=cfg.hf_base_url, api_key=cfg.hf_token))
    resp = client.chat.completions.create(
        model=cfg.hf_model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=cfg.hf_temperature, max_tokens=cfg.hf_max_new_tokens,
        **({"reasoning_effort": cfg.reasoning_effort} if cfg.reasoning_effort else {}))
    return (resp.choices[0].message.content or "").strip()


def summarize(run_id: str, unit_id: int, cfg: Settings | None = None) -> str:
    """Summarise the unit's case thread into the run file; returns the summary."""
    cfg = cfg or load_settings()
    path = cases.run_path(run_id)
    u = cases.unit_of(path, unit_id)
    s = (u or {}).get("slack") or {}
    if not s.get("ts"):
        raise ValueError(f"unit {run_id}:{unit_id} has no Slack case post")
    raw = asyncio.run(_thread_via_mcp(cfg, s["channel"], s["ts"]))
    summary = _llm(prompts.SYSTEM, prompts.USER.format(policy=u.get("key"), run=run_id, unit=unit_id,
                                                       thread=thread_text(raw, cfg)), cfg)
    cases.set_slack(path, unit_id, summary=summary, summary_at=datetime.now().isoformat(timespec="seconds"))
    return summary


if __name__ == "__main__":
    if sys.argv[1:] == ["--tools"]:
        for t in asyncio.run(list_tools(load_settings())):
            print(t["name"], json.dumps(t["required"]), ", ".join(t["args"]))
    else:
        print(summarize(sys.argv[1], int(sys.argv[2])))
