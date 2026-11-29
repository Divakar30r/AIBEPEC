"""Date tools for the LLM: schemas() to send with a request, call() to run a tool call.

Add a tool: write a function with type hints and a docstring in dates.py, then list it in TOOLS.
"""
from __future__ import annotations

from .. import toolkit
from . import dates

TOOLS = [dates.date_status, dates.date_difference]


def schemas() -> list[dict]:
    return [toolkit.schema(f) for f in TOOLS]


def call(name: str, arguments: str | dict) -> dict:
    return toolkit.call(TOOLS, name, arguments)
