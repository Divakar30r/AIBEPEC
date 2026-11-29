"""Step programs: the LLM WRITES them (once, from the rules), a human approves them, the APP runs them.

A program is JSON - never eval'd:
  {"id": "...", "rule": "source rule text", "fields": ["T.F", ...],
   "check": <node -> true/false>, "fix": <node with "set" steps> | null, "status": "draft|approved|rejected"}

Nodes:
  literal                      "CI", 10, true, null, [..]
  {"get": "T.F", "where"?: [{..}]}  one value (get_value; where = list of filters)
  {"fn": name, "args": {..}, "key"?: k}  a tool from OprDS / OprDate / OprCodes; args are nodes;
                                result = the tool's main value, or result[key]
  {"op": eq|ne|lt|le|gt|ge|in|and|or|not|add|sub, "args": [nodes]}
  {"if": node, "then": node, "else"?: node}
  {"do": [nodes]}               run in order, result = last
  {"set": "T.F", "where"?: [{..}], "to": node, "all"?: bool}   fix only: propose a new value
                                (one record unless all=true)
"""
from __future__ import annotations

import copy
import inspect
import json
import re
from pathlib import Path
from typing import Any

from .OprCodes import registry as codes_reg
from .OprDate import registry as date_reg
from .OprDS import data, registry as ds_reg

FUNCS = {f.__name__: f for f in ds_reg.TOOLS + date_reg.TOOLS + codes_reg.TOOLS}
RESULT = {"get_value": "value", "get_values": "values", "count_values": "count",
          "date_status": "status", "date_difference": ("days", "date")}
OPS = {"eq", "ne", "lt", "le", "gt", "ge", "in", "and", "or", "not", "add", "sub"}
DUMP = Path(__file__).resolve().parents[1] / "DAGRegistry" / "registry_dump.json"
FIELD_DESC = Path(__file__).resolve().parents[1] / "FieldDesc.MD"


class StepError(ValueError):
    pass


def dump_fields(path: Path = DUMP, field_desc: Path = FIELD_DESC) -> set[str]:
    """Known fields: those with rules (registry_dump.json) + every field listed in FieldDesc.MD."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    out = set(d.get("rules", {})) | set(d.get("fields", []))
    if Path(field_desc).exists():
        out |= {f"{t}.{f}" for t, fs in parse_field_desc(Path(field_desc).read_text(encoding="utf-8")).items() for f in fs}
    return out


def parse_field_desc(text: str) -> dict[str, list[str]]:
    """COPY of DataGenerator/schema.parse_field_desc (kept separate): FieldDesc.MD -> {table: [dotted fields]}."""
    tables: dict[str, list[str]] = {}
    cur: str | None = None
    stack: list[str | None] = []
    for line in text.splitlines():
        s = line.strip()
        head = re.match(r"^#+\s*(\w+)\s*$", s)
        if head:
            cur, stack = head.group(1), []
            tables[cur] = []
            continue
        if cur is None:
            continue
        key = re.match(r'^"(\w+)"\s*:\s*(.*)$', s)
        if key:
            name, rest = key.groups()
            if rest.strip() in ("[", "{"):
                stack.append(name)
            else:
                path = ".".join([x for x in stack if x] + [name])
                if path not in tables[cur]:
                    tables[cur].append(path)
        elif s.startswith(("{", "[")):
            stack.append(None)
        elif s.startswith(("}", "]")) and stack:
            stack.pop()
    return tables


# ---------------------------------------------------------------- validation
def validate(program: dict[str, Any], fields: set[str] | None = None) -> list[str]:
    """Problems that stop a program from running (empty = OK). `fields`: known Table.Field names."""
    errs: list[str] = []
    if not isinstance(program, dict) or "check" not in program:
        return ["program needs a 'check'"]
    _val(program["check"], "check", False, fields, errs)
    if program.get("fix") is not None:
        _val(program["fix"], "fix", True, fields, errs)
    return errs


def _field_ok(f: Any, where: str, fields: set[str] | None, errs: list[str]) -> None:
    if not isinstance(f, str) or "." not in f:
        errs.append(f"{where}: field must be 'Table.Field', got {f!r}")
    elif fields is not None and f not in fields:
        errs.append(f"{where}: unknown field {f!r}")


def _val(n: Any, at: str, fix: bool, fields: set[str] | None, errs: list[str]) -> None:
    if isinstance(n, (str, int, float, bool)) or n is None:
        return
    if isinstance(n, list):
        for i, x in enumerate(n):
            _val(x, f"{at}[{i}]", fix, fields, errs)
        return
    if not isinstance(n, dict):
        errs.append(f"{at}: unsupported node {n!r}")
        return
    if "get" in n:
        _field_ok(n["get"], at, fields, errs)
    elif "fn" in n:
        fn = FUNCS.get(n["fn"])
        if fn is None:
            errs.append(f"{at}: unknown function {n['fn']!r}")
            return
        params = inspect.signature(fn).parameters
        args = n.get("args") or {}
        if not isinstance(args, dict):
            errs.append(f"{at}: args must be an object")
            return
        errs += [f"{at}: {n['fn']} has no argument {a!r}" for a in args if a not in params]
        errs += [f"{at}: {n['fn']} needs {p!r}" for p, v in params.items()
                 if v.default is inspect.Parameter.empty and p not in args]
        if isinstance(args.get("field"), str):
            _field_ok(args["field"], at, fields, errs)
        for a, v in args.items():
            _val(v, f"{at}.{n['fn']}.{a}", fix, fields, errs)
    elif "op" in n:
        if n["op"] not in OPS:
            errs.append(f"{at}: unknown op {n['op']!r}")
        _val(n.get("args", []), f"{at}.{n['op']}", fix, fields, errs)
    elif "if" in n:
        for k in ("if", "then", "else"):
            _val(n.get(k), f"{at}.{k}", fix, fields, errs)
    elif "do" in n:
        _val(n["do"], f"{at}.do", fix, fields, errs)
    elif "set" in n:
        if not fix:
            errs.append(f"{at}: 'set' is only allowed in fix")
        _field_ok(n["set"], at, fields, errs)
        if "to" not in n:
            errs.append(f"{at}: set needs 'to'")
        _val(n.get("to"), f"{at}.to", fix, fields, errs)
    else:
        errs.append(f"{at}: unknown node keys {sorted(n)}")


# ---------------------------------------------------------------- execution
class _Run:
    def __init__(self, draft: dict[str, Any], rule_id: str):
        self.draft, self.rule_id = draft, rule_id
        self.trace: list[str] = []
        self.changes: list[dict[str, Any]] = []

    def ev(self, n: Any) -> Any:
        if isinstance(n, list):
            return [self.ev(x) for x in n]
        if not isinstance(n, dict):
            return n
        if "get" in n:
            return self.tool("get_value", {"field": n["get"], "where": n.get("where")})
        if "fn" in n:
            out = self.tool(n["fn"], {k: self.ev(v) for k, v in (n.get("args") or {}).items()})
            return out[n["key"]] if "key" in n and isinstance(out, dict) else out
        if "op" in n:
            return self.op(n["op"], n.get("args") or [])
        if "if" in n:
            return self.ev(n.get("then") if self.ev(n["if"]) else n.get("else"))
        if "do" in n:
            out = None
            for x in n["do"]:
                out = self.ev(x)
            return out
        if "set" in n:
            return self.set(n)
        raise StepError(f"unknown node {n!r}")

    def tool(self, name: str, args: dict[str, Any]) -> Any:
        fn = FUNCS.get(name)
        if fn is None:
            raise StepError(f"unknown function {name!r}")
        args = {k: v for k, v in args.items() if v is not None}
        out = fn(**args)
        if isinstance(out, dict) and "error" in out:
            raise StepError(f"{name}({args}): {out['error']}")
        key = RESULT.get(name)
        if isinstance(key, tuple):
            key = next(k for k in key if k in out)
        val = out[key] if key else out
        self.trace.append(f"{name}({json.dumps(args, default=str)}) -> {json.dumps(val, default=str)}")
        return val

    def op(self, op: str, args: list) -> Any:
        if op == "and":
            return all(self.ev(a) for a in args)
        if op == "or":
            return any(self.ev(a) for a in args)
        vals = [self.ev(a) for a in args]
        if op == "not":
            return not vals[0]
        a, b = vals[0], vals[1] if len(vals) > 1 else None
        if op in ("eq", "ne"):
            same = (float(a) == float(b)) if _num(a) and _num(b) else data.norm(a) == data.norm(b)
            return same if op == "eq" else not same
        if op == "in":
            return data.norm(a) in {data.norm(x) for x in (b or [])}
        if op in ("add", "sub"):
            return float(a) + float(b) if op == "add" else float(a) - float(b)
        if not (_num(a) and _num(b)):
            raise StepError(f"{op} needs numbers, got {a!r}, {b!r}")
        a, b = float(a), float(b)
        return {"lt": a < b, "le": a <= b, "gt": a > b, "ge": a >= b}[op]

    def set(self, n: dict[str, Any]) -> Any:
        t, f = data.split(n["set"])
        recs = data.matching(self.draft, t, n.get("where"))
        if not recs or (len(recs) > 1 and not n.get("all")):
            raise StepError(f"set {n['set']}: where matches {len(recs)} records (need 1, or all=true)")
        to = self.ev(n["to"])
        for i, r in recs:
            if r.get(f) != to:
                self.changes.append({"table": t, "record": i, "field": f, "from": r.get(f), "to": to,
                                     "rule": self.rule_id})
                r[f] = to  # later steps see the new value (on the working copy)
        return to


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def run_program(program: dict[str, Any], draft: dict[str, Any]) -> dict[str, Any]:
    """Check one unit; if the check fails and there is a fix, propose changes. The draft is never modified.
    -> {"id", "ok": True|False|None (None = could not evaluate), "changes": [...], "trace": [...], "error"?}"""
    rid = str(program.get("id", "?"))
    work = copy.deepcopy(draft)
    run = _Run(work, rid)
    out: dict[str, Any] = {"id": rid, "ok": None, "changes": [], "trace": run.trace}
    with data.bind(work):
        try:
            out["ok"] = bool(run.ev(program["check"]))
            if not out["ok"] and program.get("fix") is not None:
                run.ev(program["fix"])
                out["changes"] = run.changes
        except (StepError, KeyError, ValueError, TypeError, IndexError) as e:
            out["error"] = str(e)
            out["changes"] = []
    return out


def evaluate(node: Any, draft: dict[str, Any]) -> Any:
    """Value of one expression node on a unit (the formula of an approved derived link). Read-only.
    Raises StepError (with the reason) when it cannot be computed."""
    errs: list[str] = []
    _val(node, "value", False, None, errs)
    if errs:
        raise StepError("; ".join(errs))
    work = copy.deepcopy(draft)
    run = _Run(work, "formula")
    with data.bind(work):
        try:
            return run.ev(node)
        except (KeyError, ValueError, TypeError, IndexError) as e:
            raise StepError(str(e)) from e
