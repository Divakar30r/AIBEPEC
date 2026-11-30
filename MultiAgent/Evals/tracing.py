"""LangSmith tracing for every LLM call of the app (XternalLoad mapper, Agent2, eval judges).

Settings come from MultiAgent/.env (never edited by the app):
    LANGSMITH_API_KEY=...        LANGSMITH_PROJECT=<project name>      LANGSMITH_TRACING=true
    (optional) LANGSMITH_ENDPOINT=https://eu.api.smith.langchain.com
Without a key, or with LANGSMITH_TRACING not true, every function here is a no-op.

Threads: each trace carries metadata thread_id, so LangSmith groups the calls of one mapping / one run.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=False)
if not os.getenv("LANGSMITH_API_KEY"):  # no key = off everywhere (LangGraph reads LANGSMITH_TRACING itself)
    os.environ["LANGSMITH_TRACING"] = "false"


def enabled() -> bool:
    return bool(os.getenv("LANGSMITH_API_KEY")) and os.getenv("LANGSMITH_TRACING", "").lower() in ("true", "1", "yes")


def project() -> str | None:
    return os.getenv("LANGSMITH_PROJECT")


def client(openai_client):
    """The OpenAI client, wrapped so every chat call (and its tool_calls) is a LangSmith run."""
    from openai import OpenAI
    if not enabled() or not isinstance(openai_client, OpenAI):  # stubs (tests) are never wrapped
        return openai_client
    from langsmith.wrappers import wrap_openai
    return wrap_openai(openai_client)


@contextmanager
def trace(name: str, thread_id: str, inputs: dict[str, Any] | None = None, **meta: Any) -> Iterator[Any]:
    """A root trace in the thread thread_id; yields the run (its .id is the trace id) or None when off.
    Set outputs with set_outputs(run, {...})."""
    if not enabled():
        yield None
        return
    import langsmith as ls
    with ls.trace(name, "chain", inputs=inputs or {}, project_name=project(),
                  metadata={"thread_id": thread_id, **meta}) as rt:
        yield rt


@contextmanager
def span(name: str, run_type: str = "tool", inputs: dict[str, Any] | None = None) -> Iterator[Any]:
    """A child run inside the current trace (e.g. one Agent2 tool call); None when tracing is off."""
    if not enabled():
        yield None
        return
    import langsmith as ls
    with ls.trace(name, run_type, inputs=inputs or {}, project_name=project()) as rt:
        yield rt


def flush() -> None:
    """Send every pending trace / feedback before the process exits (else LangSmith's background thread is
    cut off at interpreter shutdown: "can't create new thread at interpreter shutdown")."""
    if enabled():
        from langsmith.run_trees import get_cached_client
        get_cached_client().flush()


def set_outputs(run: Any, outputs: dict[str, Any]) -> None:
    if run is not None:
        run.add_outputs(outputs) if hasattr(run, "add_outputs") else setattr(run, "outputs", outputs)


def run_id(run: Any) -> str | None:
    return str(run.id) if run is not None else None


def feedback(trace_id: str | None, key: str, value: Any, comment: str | None = None) -> bool:
    """Attach an evaluator result to a trace. False when tracing is off or there is no trace id."""
    if not (enabled() and trace_id):
        return False
    from langsmith import Client
    client = Client()
    client.create_feedback(trace_id, key, value=value, comment=comment, session_id=_project_id(client))
    return True


_PROJECT_IDS: dict[str, Any] = {}


def _project_id(client: Any) -> Any:
    """The LangSmith project (session) id of LANGSMITH_PROJECT - feedback is filed under it."""
    name = project() or "default"
    if name not in _PROJECT_IDS:
        try:
            _PROJECT_IDS[name] = client.read_project(project_name=name).id
        except Exception:  # project not created yet (no trace sent so far)
            return None
    return _PROJECT_IDS[name]
