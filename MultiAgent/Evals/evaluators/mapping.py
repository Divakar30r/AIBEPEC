"""XternalLoad schema-match evaluators. The judge starts from what the mapper LLM was given (mapping_context.json);
the mapper's own notes (data_quality_issues, unmapped_csv_columns) are only used to double-check afterwards.

Schemamatch_context_Sufficiency  per profiled column: was its chunk enough to map it? The judge reads the same
                                 inputs and returns variations, top values,
                                 sufficient, missing and its own target. Score = agreement with the profiler's
                                 counts (frictionless / builtin, from the chunk) + with the mapper's target + sufficient.
type_variations                  CSV columns whose name is like a target field but whose content differs: the judge
                                 gets the columns' source chunks and the target fields; result UnAligned.
Without a judge both fall back to code checks.
"""
from __future__ import annotations

import difflib
import json
import re
import sys
from typing import Any

from .. import prompts
from ..common import (FIELD_DESC, MAPPING, MAPPING_CONTEXT, ROOT, Judge, allowed_values, db_type,
                      parse_json_reply, read_json, target_fields)

MIX_WORDS = re.compile(r"\bmix(ed|ture)?\b|inconsisten|varied|various formats|multiple (types|formats)|"
                       r"non-numeric|not (all|always) (numeric|dates?|valid)", re.I)
GENERIC = {"date", "id", "code", "codes", "type", "name", "number", "no", "status", "amount", "unique", "value"}
FITS = re.compile(r"content fits|\bremove\b|fits (the|numeric|date)|no (real )?difference", re.I)
OFF_SHARE = 0.10  # a column is unaligned when >= 10% of its values are not allowed for the target


# --------------------------------------------------------------------------- inputs
def _context() -> dict[str, Any]:
    """mapping_context.json (what match_schema sent); without it, re-profile the first chunk of each column."""
    ctx = read_json(MAPPING_CONTEXT)
    if ctx:
        return ctx
    cols = _source_chunks()
    return {"thread_id": "mapping_unknown", "trace_id": None, "columns": cols, "column_names": sorted(cols)}


_SOURCE: dict[str, str] | None = None


def _source_chunks() -> dict[str, str]:
    """The first source chunk of EVERY CSV column (XternalLoad/chunker.py, no API / DB call); {} when unavailable."""
    global _SOURCE
    if _SOURCE is None:
        xl = str(ROOT / "XternalLoad")
        if xl not in sys.path:
            sys.path.insert(0, xl)
        try:
            import chunker  # XternalLoad/chunker.py
            _SOURCE = {}
            for c in chunker.chunk_csv():
                _SOURCE.setdefault(c.column_name, c.content)
        except Exception as e:  # no CSV configured / unreadable
            print(f"mapping evals: could not re-profile the CSV ({e})", file=sys.stderr)
            _SOURCE = {}
    return _SOURCE


def profile(content: str) -> dict[str, Any]:
    """A chunk's profile text -> {n, variations {kind: count}, inferred, values [..], counts {value: n}}."""
    out: dict[str, Any] = {"n": 0, "variations": {}, "inferred": None, "values": [], "counts": {}}
    for line in content.splitlines():
        key, _, val = line.partition(":")
        val = val.strip()
        if key == "non_null":
            m = re.match(r"(\d+)/", val)
            out["n"] = int(m.group(1)) if m else 0
        elif key == "type_mix":
            for part in val.split(","):
                m = re.match(r"\s*(\S+)\s+(\d+)%", part)
                if m:
                    out["variations"][m.group(1)] = round(int(m.group(2)) / 100 * out["n"]) if out["n"] else 0
        elif key == "inferred_type":
            out["inferred"] = val
        elif key == "top_values":
            for v in val.split(", "):
                m = re.match(r"(.*?)\s*\((\d+)\)$", v.strip())
                name = m.group(1) if m else v.strip()
                out["values"].append(name)
                if m:
                    out["counts"][name] = int(m.group(2))
        elif key == "examples" and not out["values"]:
            out["values"] = [v.strip() for v in val.split(", ")]
    return out


def _variation_list(v: dict[str, int]) -> list[dict[str, int]]:
    return [{k: c} for k, c in sorted(v.items(), key=lambda kv: -kv[1])]


def _agreement(a: dict[str, int], b: dict[str, Any]) -> float:
    """1 = the judge read the same kind counts as the profiler; 0 = nothing in common."""
    try:
        b = {k: int(v) for k, v in (b or {}).items()}
    except (TypeError, ValueError):
        return 0.0
    total = sum(a.values()) + sum(b.values())
    return round(1 - sum(abs(a.get(k, 0) - b.get(k, 0)) for k in set(a) | set(b)) / total, 3) if total else 1.0


# --------------------------------------------------------------------------- Schemamatch_context_Sufficiency
def _dq_check(issue: str | None, p: dict[str, Any] | None) -> str | None:
    """Double-check one of the mapper's data_quality_issues against the profiler counts."""
    if issue is None:
        return None
    if p is None:
        return "issue on a column whose chunk the mapper never saw"
    return "issue not backed (claims mixed types, the chunk has one kind)" if MIX_WORDS.search(issue) \
        and len(p["variations"]) == 1 else "backed"


def Schemamatch_context_Sufficiency(mapping: dict[str, Any] | None = None, ctx: dict[str, Any] | None = None,
                                    judge: Judge | None = None) -> dict[str, Any]:
    mapping = mapping if mapping is not None else read_json(MAPPING, {}) or {}
    ctx = ctx if ctx is not None else _context()
    cols = ctx.get("columns") or {}
    targets: dict[str, list[str]] = {}
    for m in mapping.get("mappings") or []:
        if m.get("csv_column"):
            targets.setdefault(m["csv_column"], []).append(m["target"])
    issues = {}
    for i in mapping.get("data_quality_issues") or []:
        issues[i.get("column")] = "; ".join(x for x in (issues.get(i.get("column")), i.get("issue")) if x)
    verdicts: dict[str, dict[str, Any]] = {}
    if judge and cols:
        decided = {c: {"target": targets.get(c), "csv_format": next((m.get("csv_format") for m in mapping.get("mappings") or []
                                                                    if m.get("csv_column") == c), None)} for c in cols}
        user = prompts.SUFFICIENCY_USER.format(
            field_desc=ctx.get("field_desc") or (FIELD_DESC.read_text(encoding="utf-8") if FIELD_DESC.exists() else "(none)"),
            db_schema=ctx.get("db_schema") or "(not recorded)", column_context="\n\n".join(cols.values()),
            column_names=", ".join(ctx.get("column_names") or cols),
            decided=json.dumps(decided, ensure_ascii=False))
        try:
            reply = parse_json_reply(judge(prompts.SUFFICIENCY_SYSTEM, user))
            verdicts = {c.get("column"): c for c in reply.get("columns") or [] if c.get("column") in cols}
        except Exception as e:
            print(f"Schemamatch_context_Sufficiency: judge failed ({e}) - profiler counts only", file=sys.stderr)
    results = []
    for col, content in cols.items():
        p = profile(content)
        r: dict[str, Any] = {"key": col, "Variations": _variation_list(p["variations"]),
                             "mapper_target": targets.get(col)}
        j = verdicts.get(col)
        if j:
            var_ok = _agreement(p["variations"], j.get("variations"))
            jt = j.get("target")
            tgt_ok = 1.0 if (jt in (targets.get(col) or [])) or (jt is None and not targets.get(col)) else 0.0
            r.update(judge_variations=_variation_list({k: int(v) for k, v in (j.get("variations") or {}).items()
                                                        if str(v).isdigit()}),
                     top_values=j.get("top_values"), sufficient=bool(j.get("sufficient")),
                     missing=j.get("missing") or "", judge_target=jt,
                     scores={"variations": var_ok, "target": tgt_ok, "sufficient": 1.0 if j.get("sufficient") else 0.0})
            r["score"] = round(sum(r["scores"].values()) / 3, 3)
        if col in issues:
            r["data_quality_issue"], r["double_check"] = issues[col], _dq_check(issues[col], p)
        results.append(r)
    names = set(ctx.get("column_names") or [])
    for col, issue in issues.items():  # the mapper's notes on columns it was never sent
        if col not in cols:
            results.append({"key": col, "Variations": [], "data_quality_issue": issue,
                            "double_check": _dq_check(issue, None) if col in names else "unknown column"})
    scored = [r["score"] for r in results if "score" in r]
    return {"evaluation": "Schemamatch_context_Sufficiency", "thread_id": ctx.get("thread_id"),
            "trace_id": ctx.get("trace_id"), "judged": bool(scored),
            "score": round(sum(scored) / len(scored), 3) if scored else None,
            "insufficient": [r["key"] for r in results if r.get("sufficient") is False], "results": results}


# --------------------------------------------------------------------------- type_variations
def _tokens(name: str) -> list[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", name.split(".")[-1] if "." in name else name)
    return [t for t in re.split(r"[^A-Za-z0-9]+", s.lower()) if t]


def _similar(col: str, field: str) -> bool:
    a, b = _tokens(col), _tokens(field.split(".", 1)[1] if "." in field else field)
    if "".join(a) == "".join(b) or difflib.SequenceMatcher(None, "".join(a), "".join(b)).ratio() >= 0.8:
        return True
    return bool((set(a) & set(b)) - GENERIC)


def _category(kind: str | None) -> str | None:
    k = (kind or "").lower()
    if not k or k == "empty":
        return None
    if any(x in k for x in ("int", "decimal", "numeric", "number", "double", "real", "float")):
        return "number"
    if "date" in k or "time" in k:
        return "date"
    if "bool" in k:
        return "boolean"
    return "text"


def _differs(p: dict[str, Any], field: str) -> str | None:
    """Code check: why the column's content does not fit the target (None = it fits, or nothing to compare)."""
    allowed = allowed_values(field)
    vals = [v for v in p["values"] if v and not v.startswith("<redacted")]
    if allowed and vals:
        counts = p.get("counts") or {v: 1 for v in vals}
        off = {v: c for v, c in counts.items() if v not in allowed}
        share = sum(off.values()) / (sum(counts.values()) or 1)
        if share >= OFF_SHARE:  # same 90% bar as XternalLoad MIX_THRESHOLD
            return (f"{share:.0%} of the values are not allowed ({sorted(off, key=lambda v: -off[v])[:4]}; "
                    f"allowed {sorted(allowed)[:6]})")
        return None
    kind = (p["inferred"] or "").split(" ")[0] if p["inferred"] else None
    if p["inferred"] and p["inferred"].startswith("mixed"):
        kind = re.sub(r"mixed \((\w+).*", r"\1", p["inferred"])
    a, b = _category(kind), _category(db_type(field))
    if a and b and a != b:
        return f"content is {kind} but {field} is {db_type(field)}"
    return None


def _targets_text(fields: list[str]) -> str:
    lines = []
    for f in fields:
        allowed = sorted(allowed_values(f))
        lines.append(f"{f}: {db_type(f) or '?'}" + (f"; allowed {allowed[:12]}" if allowed else ""))
    return "\n".join(lines)


def _mapper_did(mapping: dict[str, Any], col: str, field: str) -> str:
    """Double-check against the mapper: did it leave the column unmapped, or map it anyway?"""
    to = [m["target"] for m in mapping.get("mappings") or [] if m.get("csv_column") == col]
    if field in to:
        return f"mapper MAPPED it to {field} although the content differs"
    if to:
        return f"mapper mapped it to {', '.join(to)}"
    return "mapper left it unmapped" if col in (mapping.get("unmapped_csv_columns") or []) else "mapper did not list it"


def type_variations(mapping: dict[str, Any] | None = None, ctx: dict[str, Any] | None = None,
                    judge: Judge | None = None) -> dict[str, Any]:
    mapping = mapping if mapping is not None else read_json(MAPPING, {}) or {}
    ctx = ctx if ctx is not None else _context()
    chunks = {**_source_chunks(), **(ctx.get("columns") or {})}  # every column's source chunk
    fields = target_fields()
    pairs: dict[tuple[str, str], str] = {}
    by = "code"
    if judge and chunks:
        try:
            reply = parse_json_reply(judge(prompts.TYPEVAR_SYSTEM, prompts.TYPEVAR_USER.format(
                chunks="\n\n".join(chunks.values()), targets=_targets_text(fields))))
            pairs = {(p.get("column"), p.get("target")): p.get("why") or "" for p in reply.get("UnAligned") or []
                     if p.get("column") in chunks and p.get("target") in fields
                     and not FITS.search(p.get("why") or "")}  # the judge's own reason says the content fits
            by = "judge"
        except Exception as e:
            print(f"type_variations: judge failed ({e}) - code checks only", file=sys.stderr)
    if by == "code":  # names alike + content check, over every column
        for col, content in chunks.items():
            for f in fields:
                if _similar(col, f) and (why := _differs(profile(content), f)):
                    pairs[(col, f)] = why
    details = []
    for (col, field), why in sorted(pairs.items()):
        code = _differs(profile(chunks[col]), field)
        details.append({"column": col, "target": field, "why": why, "by": by,
                        "code_check": code or "content fits by the code check", "mapper": _mapper_did(mapping, col, field)})
    return {"evaluation": "type_variations", "thread_id": ctx.get("thread_id"), "trace_id": ctx.get("trace_id"),
            "UnAligned": [{d["column"]: d["target"]} for d in details], "details": details}
