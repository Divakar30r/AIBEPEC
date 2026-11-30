"""LLMEffects settings: config.json + HF router secrets from LLMEffects/.env only (see .env.example)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env", override=True)  # ours wins over values inherited from DataGenerator's environment


@dataclass(frozen=True)
class Settings:
    mask_fields: tuple[str, ...]
    max_rounds: int
    registry_dump: Path
    count_dump: Path
    field_desc: Path
    runs_dir: Path
    session_log: bool = True  # config.json "session_log": one logs/session_*.json per LLM call
    tool_batch_size: int = 3  # config.json: units per Agent2 call when tools are on (0 = all in one call)
    tool_max_rounds: int = 8  # config.json: tool-call rounds per Agent2 call before it must answer
    tools_send_drafts: bool = False  # config.json: with tools on, also put the drafts in the prompt (else get_units)
    hf_token: str = os.getenv("HUGGINGFACEHUB_API_TOKEN", "")
    hf_model_id: str = os.getenv("HF_MODEL_ID", "deepseek-ai/DeepSeek-V4.1-Flash")
    hf_provider: str = os.getenv("HF_PROVIDER", "")
    hf_base_url: str = os.getenv("HF_BASE_URL", "https://router.huggingface.co/v1")
    hf_max_new_tokens: int = int(os.getenv("LLMEFFECTS_MAX_TOKENS", "2500"))
    hf_temperature: float = float(os.getenv("HF_TEMPERATURE", "0.5"))

    @property
    def hf_model(self) -> str:
        return f"{self.hf_model_id}:{self.hf_provider}" if self.hf_provider else self.hf_model_id


def load_settings(path: Path = HERE / "config.json") -> Settings:
    c = json.loads(path.read_text(encoding="utf-8"))
    p = {k: (HERE / v).resolve() for k, v in c["paths"].items()}
    return Settings(mask_fields=tuple(c.get("mask_fields", [])), max_rounds=int(c.get("max_rounds", 2)),
                    session_log=bool(c.get("session_log", True)),
                    tool_batch_size=int(c.get("tool_batch_size", 3)),
                    tools_send_drafts=bool(c.get("tools_send_drafts", False)),
                    tool_max_rounds=int(c.get("tool_max_rounds", 8)), **p)
