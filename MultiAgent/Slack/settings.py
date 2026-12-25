"""Slack summary settings: Slack/config.json + secrets from Slack/.env only (see .env.example).
Always imported as Slack.settings (DataGenerator has its own top-level 'settings'). Slack/.env is read into a
dict, not os.environ, so the ReviewUI process keeps LLMEffects' own LLM settings."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

HERE = Path(__file__).resolve().parent
_ENV = {k: v for k, v in dotenv_values(HERE / ".env").items() if v is not None}


def _get(name: str, default: str) -> str:
    return _ENV.get(name) or os.getenv(name, default) if name.startswith("SLACK_") else _ENV.get(name, default)


@dataclass(frozen=True)
class Settings:
    mcp_url: str
    thread_tool: str
    allowed_tools: tuple[str, ...]  # the only MCP tools the summary may call (read-only)
    list_tools: tuple[str, ...]  # the only MCP tools the run's Slack list may call
    max_messages: int
    max_chars: int
    bot_token: str = _get("SLACK_BOT_TOKEN", "")
    user_token: str = _get("SLACK_USER_TOKEN", "")  # xoxp- : Slack's MCP server acts as this user
    hf_token: str = _get("HUGGINGFACEHUB_API_TOKEN", "")
    hf_model_id: str = _get("SLACK_LLM_MODEL_ID", "deepseek-ai/DeepSeek-V4.1-Flash")
    hf_provider: str = _get("SLACK_LLM_PROVIDER", "")
    hf_base_url: str = _get("HF_BASE_URL", "https://router.huggingface.co/v1")
    hf_max_new_tokens: int = int(_get("SLACK_LLM_MAX_TOKENS", "800"))
    hf_temperature: float = float(_get("SLACK_LLM_TEMPERATURE", "0.2"))
    reasoning_effort: str = _get("SLACK_LLM_REASONING_EFFORT", "none")

    @property
    def hf_model(self) -> str:
        return f"{self.hf_model_id}:{self.hf_provider}" if self.hf_provider else self.hf_model_id


def load_settings(path: Path = HERE / "config.json") -> Settings:
    c = json.loads(path.read_text(encoding="utf-8"))
    m = c.get("mcp", {})
    return Settings(mcp_url=m.get("url", "https://mcp.slack.com/mcp"),
                    thread_tool=m.get("thread_tool", "slack_read_thread"),
                    allowed_tools=tuple(m.get("allowed_tools", [m.get("thread_tool", "slack_read_thread")])),
                    list_tools=tuple(m.get("list_tools", [])),
                    max_messages=int(c.get("max_messages", 200)), max_chars=int(c.get("max_chars", 12000)))
