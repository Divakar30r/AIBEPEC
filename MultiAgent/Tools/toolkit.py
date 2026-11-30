"""Shared helper: turns plain Python functions into LLM tool definitions (OpenAI / HF-router format) and runs calls.

A tool = a function with type hints and a docstring (first paragraph = description, 'Args:' lines = parameter help).
"""
from __future__ import annotations

import inspect
import json
import re
import types
import typing

_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", dict: "object", list: "array"}


def _arg_docs(doc: str) -> dict[str, str]:
    part = doc.split("Args:", 1)[1] if "Args:" in doc else ""
    return {m[1]: m[2].strip() for m in re.finditer(r"^\s+(\w+):\s*(.+)$", part, re.M)}


def _unwrap(hint):
    """X | None / Optional[X] -> X (only unions are unwrapped; list[str] stays list[str])."""
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        return args[0] if args else hint
    return hint


def _json_type(hint) -> str | None:
    """JSON type of a hint; None for Any (any JSON value)."""
    if hint is typing.Any:
        return None
    base = _unwrap(hint)
    return _JSON_TYPES.get(typing.get_origin(base) or base, "string")


def _prop(hint) -> dict:
    jt = _json_type(hint)
    out: dict = {"type": jt} if jt else {}
    item = typing.get_args(_unwrap(hint))
    if jt == "array" and item and item[0] in _JSON_TYPES:
        out["items"] = {"type": _JSON_TYPES[item[0]]}  # list[str] -> items: string
    return out


def schema(fn) -> dict:
    doc = inspect.getdoc(fn) or ""
    hints = typing.get_type_hints(fn)
    docs = _arg_docs(doc)
    props, required = {}, []
    for name, p in inspect.signature(fn).parameters.items():
        props[name] = {**_prop(hints.get(name, str)), "description": docs.get(name, "")}
        if p.default is inspect.Parameter.empty:
            required.append(name)
    return {"type": "function", "function": {
        "name": fn.__name__,
        "description": doc.split("\n\n", 1)[0],
        "parameters": {"type": "object", "properties": props, "required": required},
    }}


def call(tools: list, name: str, arguments: str | dict) -> dict:
    """Run one tool call (name + JSON-string or dict arguments). Never raises."""
    fn = {f.__name__: f for f in tools}.get(name)
    if fn is None:
        return {"error": f"unknown tool {name!r}; available: {sorted(f.__name__ for f in tools)}"}
    try:
        args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments or {})
        return fn(**args)
    except (json.JSONDecodeError, TypeError) as e:
        return {"error": f"bad arguments for {name}: {e}"}
