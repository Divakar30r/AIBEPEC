"""Stateless LLM call (HF router, OpenAI-compatible): one system + one user message, no history."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import Any

from openai import APIConnectionError, APITimeoutError, InternalServerError, OpenAI, RateLimitError

from settings import Settings

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))  # MultiAgent/ (Evals)
from Evals import tracing  # noqa: E402  (LangSmith; no-op without a key)


RETRIES = int(os.getenv("LLMEFFECTS_RETRIES", "4"))  # extra attempts after a rate limit / temporary error
BACKOFF = (10, 30, 60, 120)  # seconds between attempts, unless the provider says how long (Retry-After)
# "Thinking" models (e.g. DeepSeek-V4.1-Flash) otherwise spend the whole max_tokens on hidden reasoning and
# return no text. "none" switches it off; set LLMEFFECTS_REASONING_EFFORT= (empty) to leave the model default.
REASONING_EFFORT = os.getenv("LLMEFFECTS_REASONING_EFFORT", "none")


def _wait_for(err: Exception, attempt: int) -> float:
    headers = getattr(getattr(err, "response", None), "headers", None) or {}
    try:
        return min(300.0, float(headers.get("retry-after")))
    except (TypeError, ValueError):
        return float(BACKOFF[min(attempt, len(BACKOFF) - 1)])


def ask(system: str, user: str, cfg: Settings) -> str:
    if not cfg.hf_token:
        raise RuntimeError("HUGGINGFACEHUB_API_TOKEN is not set in LLMEffects/.env (see LLMEffects/.env.example)")
    client = tracing.client(OpenAI(base_url=cfg.hf_base_url, api_key=cfg.hf_token))
    for attempt in range(RETRIES + 1):
        try:
            resp = client.chat.completions.create(
                model=cfg.hf_model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=cfg.hf_temperature, max_tokens=cfg.hf_max_new_tokens,
                **({"reasoning_effort": REASONING_EFFORT} if REASONING_EFFORT else {}),
            )
            if resp is None or not resp.choices:  # the provider's error payload instead of an answer
                if attempt == RETRIES:
                    raise EmptyReply(f"{cfg.hf_model}: {_why_empty(resp)}")
                wait = float(BACKOFF[min(attempt, len(BACKOFF) - 1)])
                print(f"LLM reply had no choices ({_why_empty(resp)}); retry {attempt + 1}/{RETRIES} in {wait:.0f}s",
                      file=sys.stderr)
                time.sleep(wait)
                continue
            choice = resp.choices[0]
            text = choice.message.content or ""
            if not text.strip() and choice.finish_reason == "length":
                raise RuntimeError(f"LLM reply cut off at max_tokens={cfg.hf_max_new_tokens} before any text "
                                   "(hidden reasoning used the budget) - raise LLMEFFECTS_MAX_TOKENS or keep "
                                   "LLMEFFECTS_REASONING_EFFORT=none")
            return text
        except (RateLimitError, APIConnectionError, APITimeoutError, InternalServerError) as e:
            if attempt == RETRIES:
                raise
            wait = _wait_for(e, attempt)
            print(f"LLM {type(e).__name__}; retry {attempt + 1}/{RETRIES} in {wait:.0f}s", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError("unreachable")


def parse_json(text: str) -> Any:
    """Tolerant: strips ``` fences / leading prose, parses the outermost JSON object."""
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    body = m.group(1) if m else text
    body = body.strip()
    if body.startswith('"'):  # some models drop the outer brace: '"units": {...}}'
        body = "{" + body
    start = body.find("{")
    if start < 0:
        raise ValueError("no JSON object in LLM reply")
    try:  # parse the first complete object, ignore anything after it
        return json.JSONDecoder().raw_decode(body[start:])[0]
    except json.JSONDecodeError:
        return json.loads(body[start:body.rfind("}") + 1])


# --------------------------------------------------------------------------- tool calling (Agent2)
class ToolsUnsupported(RuntimeError):
    """The model / provider rejected a request that carries tools."""


class EmptyReply(RuntimeError):
    """The provider answered without any choice (an error payload, often a too-long conversation)."""


def _why_empty(resp) -> str:
    err = getattr(resp, "error", None) or (getattr(resp, "model_extra", None) or {}).get("error")
    return str(err)[:300] if err else "no choices in the reply"


def ask_tools(system: str, user: str, cfg: Settings, tools: list[dict], run_tool, max_rounds: int = 4):
    """Chat with tools (OpenAI-compatible): the model may call tools; run_tool(name, args) -> dict answers each
    call; repeat until a text reply or max_rounds. -> (text, calls) where calls = [{name, args, result}].
    Raises ToolsUnsupported when the provider refuses tools."""
    from openai import BadRequestError, UnprocessableEntityError
    if not cfg.hf_token:
        raise RuntimeError("HUGGINGFACEHUB_API_TOKEN is not set in LLMEffects/.env (see LLMEffects/.env.example)")
    client = tracing.client(OpenAI(base_url=cfg.hf_base_url, api_key=cfg.hf_token))
    messages: list[dict] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    calls: list[dict] = []
    extra = {"reasoning_effort": REASONING_EFFORT} if REASONING_EFFORT else {}
    nudged = False
    for rnd in range(max_rounds + 2):  # max_rounds with tools, then a final answer round (+1 if the JSON is missing)
        last = rnd >= max_rounds  # no more tools: ask for the answer
        if rnd == max_rounds and not nudged:
            messages.append({"role": "user", "content": FINAL_NUDGE})
        for attempt in range(RETRIES + 1):
            try:
                resp = client.chat.completions.create(
                    model=cfg.hf_model, messages=messages, temperature=cfg.hf_temperature,
                    max_tokens=cfg.hf_max_new_tokens, **({} if last else {"tools": tools, "tool_choice": "auto"}), **extra)
            except (BadRequestError, UnprocessableEntityError) as e:
                raise ToolsUnsupported(f"{cfg.hf_model}: {e}") from e
            except (RateLimitError, APIConnectionError, APITimeoutError, InternalServerError) as e:
                if attempt == RETRIES:
                    raise
                time.sleep(_wait_for(e, attempt))
                continue
            if resp is not None and resp.choices:
                break
            if attempt == RETRIES:  # an answer without choices: the provider's error payload
                raise EmptyReply(f"{cfg.hf_model} round {rnd + 1} ({len(calls)} tool call(s) so far): {_why_empty(resp)}")
            wait = float(BACKOFF[min(attempt, len(BACKOFF) - 1)])
            print(f"LLM reply had no choices ({_why_empty(resp)}); retry {attempt + 1}/{RETRIES} in {wait:.0f}s",
                  file=sys.stderr)
            time.sleep(wait)
        msg = resp.choices[0].message
        tcs = [] if last else getattr(msg, "tool_calls", None) or []  # after the tool rounds: tool calls are ignored
        if not tcs:
            text = msg.content or ""
            if "{" in text or nudged:
                return text, calls
            nudged = True  # prose / empty answer: ask once more for the JSON only, no tools
            messages += [{"role": "assistant", "content": text}, {"role": "user", "content": JSON_NUDGE}]
            max_rounds = min(max_rounds, rnd + 1)
            continue
        messages.append({"role": "assistant", "content": msg.content or "",
                         "tool_calls": [{"id": t.id, "type": "function",
                                         "function": {"name": t.function.name, "arguments": t.function.arguments}}
                                        for t in tcs]})
        for t in tcs:
            try:
                args = json.loads(t.function.arguments or "{}")
            except json.JSONDecodeError as e:
                result = {"error": f"arguments are not JSON: {e}"}
            else:
                result = run_tool(t.function.name, args)
            calls.append({"name": t.function.name, "args": t.function.arguments, "result": result})
            messages.append({"role": "tool", "tool_call_id": t.id, "content": json.dumps(result, default=str)})
    return "", calls


FINAL_NUDGE = ("The tool rounds are over - no more tool calls. Reply now with the ONE JSON object described in the "
               "instructions, using what the tools returned.")
JSON_NUDGE = "Your reply had no JSON. Reply with ONLY the JSON object described in the instructions, nothing else."


SUPPORT_FILE = __import__("pathlib").Path(__file__).resolve().parent / "tool_support.json"


def probe_tools(cfg: Settings) -> dict[str, Any]:
    """Real check (not the model's own claim): one tool the model must call to answer. Saved to tool_support.json."""
    import datetime as _dt
    root = str(__import__("pathlib").Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    from Tools import toolkit
    from Tools.OprDS import data
    unit = {"PolMaster": {"PolicyNumber": "P1"}, "PolStakes": [
        {"StakerName": "A", "StakerCodes.Unique": "INS"}, {"StakerName": "B", "StakerCodes.Unique": "INS"},
        {"StakerName": "C", "StakerCodes.Unique": "SPS"}]}
    tool = toolkit.schema(data.count_values)

    def run(name, args):
        with data.bind(unit):
            return toolkit.call([data.count_values], name, args)
    out = {"model": cfg.hf_model_id, "provider": cfg.hf_provider, "checked_at": _dt.datetime.now().isoformat(timespec="seconds")}
    try:
        text, calls = ask_tools("You answer briefly. Use the tools you are given.",
                                "Do you support tool calling? Count the PolStakes records whose "
                                "StakerCodes.Unique is INS - use the count_values tool, then answer with the number only.",
                                cfg, [tool], run, max_rounds=2)
        used = [c for c in calls if c["name"] == "count_values" and isinstance(c["result"], dict) and c["result"].get("count") == 2]
        out["supported"] = bool(used) and "2" in text
        out["detail"] = (f"called count_values {len(calls)}x; answer {text.strip()[:60]!r}" if calls
                         else f"no tool call; answer {text.strip()[:80]!r}")
    except ToolsUnsupported as e:
        out["supported"], out["detail"] = False, f"tools rejected: {str(e)[:300]}"
    except Exception as e:  # network / auth: unknown, not 'unsupported'
        out["supported"], out["detail"] = None, f"{type(e).__name__}: {str(e)[:300]}"
    SUPPORT_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def tool_support(cfg: Settings) -> dict[str, Any]:
    """The saved probe result for the CURRENT model/provider ({"supported": None} when not checked)."""
    try:
        s = json.loads(SUPPORT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"supported": None, "detail": "not checked yet (Setup step 0)"}
    if (s.get("model"), s.get("provider")) != (cfg.hf_model_id, cfg.hf_provider):
        return {**s, "supported": None, "detail": f"checked for {s.get('model')}:{s.get('provider')} - needs re-check"}
    return s


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe-tools", action="store_true", help="check whether Agent2's model can call tools")
    if ap.parse_args().probe_tools:
        from settings import load_settings
        r = probe_tools(load_settings())
        print(f"{r['model']}:{r['provider']} tool calling -> "
              f"{'SUPPORTED' if r['supported'] else 'NOT SUPPORTED' if r['supported'] is False else 'UNKNOWN'} ({r['detail']})")
        sys.exit(0 if r["supported"] else 1)
