"""The eval judge: one stateless call (system + user) to the Hugging Face router, same options as LLMEffects.

Settings come ONLY from Evals/.env (see Evals/.env.example); read without touching os.environ, so the judge
never changes the agents' own HF settings. Calls are traced in LangSmith like every other LLM call.
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

from . import tracing

ENV = Path(__file__).resolve().parent / ".env"
BACKOFF = (10, 30, 60, 120)


@dataclass(frozen=True)
class JudgeSettings:
    hf_token: str
    hf_model_id: str
    hf_provider: str
    hf_base_url: str
    max_tokens: int
    temperature: float
    reasoning_effort: str

    @property
    def hf_model(self) -> str:
        return f"{self.hf_model_id}:{self.hf_provider}" if self.hf_provider else self.hf_model_id


def load_settings(path: Path = ENV) -> JudgeSettings:
    v = {k: (x or "") for k, x in dotenv_values(path).items()} if path.exists() else {}
    return JudgeSettings(
        hf_token=v.get("HUGGINGFACEHUB_API_TOKEN", ""), hf_model_id=v.get("HF_MODEL_ID", "Qwen/Qwen2.5-72B-Instruct"),
        hf_provider=v.get("HF_PROVIDER", ""), hf_base_url=v.get("HF_BASE_URL") or "https://router.huggingface.co/v1",
        max_tokens=int(v.get("EVALS_MAX_TOKENS") or 4000), temperature=float(v.get("HF_TEMPERATURE") or 0),
        reasoning_effort=v.get("EVALS_REASONING_EFFORT", "none"))


def ask(system: str, user: str, cfg: JudgeSettings | None = None, retries: int = 3) -> str:
    from openai import APIConnectionError, APITimeoutError, InternalServerError, OpenAI, RateLimitError
    cfg = cfg or load_settings()
    if not cfg.hf_token:
        raise RuntimeError("HUGGINGFACEHUB_API_TOKEN is not set in Evals/.env (see Evals/.env.example)")
    client = tracing.client(OpenAI(base_url=cfg.hf_base_url, api_key=cfg.hf_token))
    for attempt in range(retries + 1):
        try:
            resp = client.chat.completions.create(
                model=cfg.hf_model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=cfg.temperature, max_tokens=cfg.max_tokens,
                **({"reasoning_effort": cfg.reasoning_effort} if cfg.reasoning_effort else {}))
            if resp and resp.choices and (resp.choices[0].message.content or "").strip():
                return resp.choices[0].message.content
            err: Exception = RuntimeError(f"judge {cfg.hf_model} returned no text")
        except (RateLimitError, APIConnectionError, APITimeoutError, InternalServerError) as e:
            err = e
        if attempt == retries:
            raise err
        wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
        print(f"judge: {err}; retry {attempt + 1}/{retries} in {wait}s", file=sys.stderr)
        time.sleep(wait)
    raise RuntimeError("unreachable")
