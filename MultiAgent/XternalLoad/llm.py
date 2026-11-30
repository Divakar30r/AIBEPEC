"""Stateless LLM call: Hugging Face router -> Featherless AI, via the OpenAI client."""
from __future__ import annotations

import os
import sys

from openai import OpenAI

from config import Settings, settings

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))  # MultiAgent/ (Evals)
from Evals import tracing  # noqa: E402  (LangSmith; no-op without a key)

# "Thinking" models (e.g. DeepSeek-V4.1-Flash) otherwise spend the whole max_tokens on hidden reasoning and
# return no text. "none" switches it off (same as LLMEffects/llm.py); set XTERNAL_REASONING_EFFORT= (empty)
# to leave the model's default.
REASONING_EFFORT = os.getenv("XTERNAL_REASONING_EFFORT", "none")


def ask(system: str, user: str, cfg: Settings = settings) -> str:
    if not cfg.hf_token:
        raise RuntimeError("HUGGINGFACEHUB_API_TOKEN is not set (see .env.example)")
    client = tracing.client(OpenAI(base_url=cfg.hf_base_url, api_key=cfg.hf_token))
    # No history: every call is exactly one system + one user message.
    resp = client.chat.completions.create(
        model=cfg.hf_model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=cfg.hf_temperature,
        max_tokens=cfg.hf_max_new_tokens,
        **({"reasoning_effort": REASONING_EFFORT} if REASONING_EFFORT else {}),
    )
    choice = resp.choices[0]
    text = choice.message.content or ""
    if not text.strip():
        raise RuntimeError(f"LLM returned no text (finish_reason={choice.finish_reason!r}, model {cfg.hf_model}, "
                           f"max_tokens={cfg.hf_max_new_tokens}) - raise HF_MAX_NEW_TOKENS in XternalLoad/.env, "
                           "or keep XTERNAL_REASONING_EFFORT=none for thinking models")
    return text
