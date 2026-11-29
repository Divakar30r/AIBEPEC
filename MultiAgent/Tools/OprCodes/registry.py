"""Code tools for the LLM (separate from the date tools): schemas() to send with a request, call() to run a tool call."""
from __future__ import annotations

from .. import toolkit
from . import codes

TOOLS = [codes.state_lookup, codes.pincode_lookup]


def schemas() -> list[dict]:
    return [toolkit.schema(f) for f in TOOLS]


def call(name: str, arguments: str | dict) -> dict:
    return toolkit.call(TOOLS, name, arguments)
