"""Unit data tools for the LLM: schemas() for the prompt, call() to run one (a unit must be bound: data.bind)."""
from __future__ import annotations

from .. import toolkit
from . import data

TOOLS = [data.get_value, data.get_values, data.count_values]  # programs + Agent2 (read-only)
AGENT2_TOOLS = TOOLS + [data.delete_records]  # delete is Agent2-only: never in programs / Agent1
# Agent2-only, addressed by unit key (take `key` themselves; the app binds all units with data.bind_units)
AGENT2_KEY_TOOLS = [data.get_units, data.get_parent, data.get_child, data.update_record]


def schemas() -> list[dict]:
    return [toolkit.schema(f) for f in TOOLS]


def call(name: str, arguments: str | dict) -> dict:
    return toolkit.call(TOOLS, name, arguments)
