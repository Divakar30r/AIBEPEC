"""Agent2 evaluators over one run, read from LangSmith (no session logs).

Each unit in llm_review_<run_id>.json carries the trace of the last Agent2 call that reviewed it (trace_id,
thread_id). That agent2_review trace holds what Agent2 was given (inputs: units, violations, rules, count_rules,
context) and one child tool run per tool call (name, arguments, result).

Related_tables_Agent2_choices  why each related record Agent2 deleted was the one picked (judge + code hint)
Agent2Stats                    per unit: how many A) conversions, B) count decisions, C) suggestions (review file)
Agent2Toolstats                per unit and per call: how many tool calls of each kind (tool runs in the traces)
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from .. import prompts, tracing
from ..common import COUNT_DUMP, REGISTRY_DUMP, RUNS, read_json

TOOL_KIND = {"get_value": "get", "get_values": "get", "count_values": "count", "delete_records": "delete",
             "get_units": "get", "get_parent": "get", "get_child": "get", "update_record": "update",
             "date_status": "date", "date_difference": "date", "state_lookup": "codes", "pincode_lookup": "codes"}

Fetch = Callable[[str], dict[str, Any]]  # trace_id -> {"inputs": {...}, "tools": [{name, inputs, outputs}]}


def latest_run_id(runs: Path = RUNS) -> str | None:
    files = sorted(runs.glob("run_*.json"), key=lambda p: p.stat().st_mtime)
    return files[-1].stem[4:] if files else None


def fetch_trace(trace_id: str) -> dict[str, Any]:
    """One agent2_review trace from LangSmith: its inputs and its tool runs in call order."""
    from langsmith import Client
    root = Client().read_run(trace_id, load_child_runs=True)
    tools: list[dict[str, Any]] = []

    def walk(run: Any) -> None:
        for c in sorted(getattr(run, "child_runs", None) or [], key=lambda r: r.start_time or 0):
            if c.run_type == "tool":
                tools.append({"name": c.name, "inputs": c.inputs or {}, "outputs": c.outputs or {}})
            walk(c)
    walk(root)
    return {"inputs": root.inputs or {}, "tools": tools}


def load(run_id: str, runs: Path = RUNS, fetch: Fetch | None = None) -> dict[str, Any]:
    """The run's review file + every Agent2 trace its units point to (fetched from LangSmith)."""
    if fetch is None:
        if not tracing.enabled():
            raise RuntimeError("the Agent2 evals read the LangSmith traces - set LANGSMITH_API_KEY and "
                               "LANGSMITH_TRACING=true in MultiAgent/.env (and run Agent2 with tracing on)")
        fetch = fetch_trace
    path = runs / f"llm_review_{run_id}.json"
    if not path.exists():
        known = sorted(p.stem[len("llm_review_"):] for p in runs.glob("llm_review_*.json"))[-5:]
        raise RuntimeError(f"no Agent2 review for run {run_id!r} ({path.name} not found); recent runs: {known}")
    review = read_json(path, {}) or {}
    ids = list(dict.fromkeys(u["trace_id"] for u in review.get("units", []) if u.get("trace_id")))
    if review.get("units") and not ids:
        raise RuntimeError(f"run {run_id}: its review has no trace ids (reviewed with tracing off) - nothing to read")
    traces = {t: fetch(t) for t in ids}
    return {"run_id": run_id, "review": review, "traces": traces,
            "thread_id": next((u["thread_id"] for u in review.get("units", []) if u.get("thread_id")), f"agent2_{run_id}"),
            "trace_id": ids[-1] if ids else None}


def _keys(data: dict[str, Any]) -> dict[str, str]:
    return {str(u["unit_id"]): u.get("key") or str(u["unit_id"]) for u in data["review"].get("units", [])}


def _head(data: dict[str, Any], name: str) -> dict[str, Any]:
    return {"evaluation": name, "thread_id": data["thread_id"], "trace_id": data["trace_id"], "run_id": data["run_id"]}


def agent2_stats(data: dict[str, Any]) -> dict[str, Any]:
    keys = _keys(data)
    per = [{keys[str(u["unit_id"])]: [{
        "A": len(u.get("conversions") or []), "B": len(u.get("count_decisions") or []),
        "C": len(u.get("suggestions") or [])}]} for u in data["review"].get("units", [])]
    totals = Counter()
    for p in per:
        totals.update(next(iter(p.values()))[0])
    return {**_head(data, "Agent2Stats"), data["run_id"]: per, "totals": dict(totals), "units_reviewed": len(per)}


def _who(inputs: dict[str, Any]) -> list[str]:
    """The unit key(s) a tool call was about (get_units: every key it read; date / code tools: none)."""
    if inputs.get("keys"):
        return [str(k) for k in inputs["keys"]]
    return [str(inputs["key"])] if inputs.get("key") else ["(no unit)"]


def agent2_toolstats(data: dict[str, Any]) -> dict[str, Any]:
    per_unit: dict[str, Counter] = {}
    per_call = []
    for tid, tr in data["traces"].items():
        call = Counter()
        for t in tr["tools"]:
            kind = TOOL_KIND.get(t["name"], t["name"])
            for k in _who(t["inputs"]):
                per_unit.setdefault(k, Counter())[kind] += 1
            call[kind] += 1
        per_call.append({"trace_id": tid, "units": tr["inputs"].get("units"), "tools": dict(call),
                         "calls": sum(call.values())})
    return {**_head(data, "Agent2Toolstats"), data["run_id"]: [{k: [dict(v)]} for k, v in per_unit.items()],
            "per_call": per_call, "total_calls": sum(c["calls"] for c in per_call)}


def _seen_records(trace: dict[str, Any], key: str) -> dict[str, dict[int, dict[str, Any]]]:
    """The unit's related records as Agent2 READ them (get_units / get_child results in the trace), by seq#."""
    out: dict[str, dict[int, dict[str, Any]]] = {}
    for t in trace["tools"]:
        res = t["outputs"] or {}
        if t["name"] == "get_units":
            for table, recs in ((res.get("units") or {}).get(key) or {}).items():
                if isinstance(recs, list):
                    for r in recs:
                        out.setdefault(table, {}).setdefault(r["record"], r["values"])
        elif t["name"] == "get_child" and str(t["inputs"].get("key")) == key and res.get("table"):
            for r in res.get("records") or ([{"record": res["record"], "values": res["values"]}] if "values" in res else []):
                out.setdefault(res["table"], {}).setdefault(r["record"], r["values"])
    return out


def _count_fields(table: str) -> list[str]:
    """Record keys of the count-rule targets counted in this table, e.g. PolStakes -> ['StakerCodes.Unique']."""
    rules = (read_json(COUNT_DUMP, {}) or {}).get("rules", [])
    return sorted({r["target"][len(table) + 1:] for r in rules
                   if r.get("counts_records_of") == table and str(r.get("target", "")).startswith(table + ".")})


def _rule_fields(table: str) -> list[str]:
    """Record keys of this table's fields that rules govern (not names / ids), e.g. StakerStatus, Gender."""
    rules = (read_json(REGISTRY_DUMP, {}) or {}).get("rules", {})
    return sorted(f[len(table) + 1:] for f in rules if f.startswith(table + "."))


def _why(table: str, idx: int, gone: set[int], recs: dict[int, dict[str, Any]], agent_reason: str = "") -> str:
    """Code hint: what set the deleted record (seq# idx) apart from the duplicates kept."""
    rec = recs[idx]
    for f in _count_fields(table) or []:
        group = sorted(i for i, r in recs.items() if r.get(f) == rec.get(f))
        if len(group) < 2:
            continue
        kept = [i for i in group if i not in gone]
        what = f"{table} had duplicate records of type <{table}.{f}={rec.get(f)}>"
        said = (agent_reason or "").lower()

        def in_reason(k: str) -> bool:  # Agent2's reason names the field or the deleted record's value of it
            v = str(rec.get(k) or "").lower()
            return k.split(".")[-1].lower() in said or (len(v) > 1 and re.search(rf"\b{re.escape(v)}\b", said) is not None)
        candidates = set(_rule_fields(table)) | {k for k in rec if "status" in k.lower()}
        for k in sorted(candidates, key=lambda k: (not in_reason(k), "status" not in k.lower(), k)):
            if k != f and k in rec and kept and all(recs[i].get(k) != rec.get(k) for i in kept):
                return f"{what} and this one had <{table}.{k}={rec.get(k)}>"
        if idx == group[0]:
            return f"{what} and it was first hence picked"
        if idx == group[-1]:
            return f"{what} and it was last hence picked"
        return f"{what} and it was randomly picked among the duplicates"
    return f"{table} record {idx} was deleted though no count-rule value was duplicated"


def _judge_unit(judge, key: str, inputs: dict[str, Any], seen: dict[str, Any],
                items: list[dict[str, Any]]) -> dict[tuple, dict]:
    from ..common import parse_json_reply
    user = prompts.CHOICES_USER.format(
        rules=inputs.get("rules") or "(not recorded)", count_rules=inputs.get("count_rules") or "(not recorded)",
        context=inputs.get("context") or "REVIEWER CONTEXT: (none)", key=key,
        draft=json.dumps(seen, ensure_ascii=False, default=str),
        deletions=json.dumps([{k: it[k] for k in ("table", "record", "agent2_reason", "observed")} for it in items],
                             ensure_ascii=False))
    reply = parse_json_reply(judge(prompts.CHOICES_SYSTEM, user))
    return {(d.get("table"), d.get("record")): d for d in reply.get("deletions") or []}


def related_tables_choices(data: dict[str, Any], judge=None) -> dict[str, Any]:
    """Why each deleted related record was the one picked, judged against what Agent2 was given (the trace's
    inputs) and the records it read through its tools; the code reason is the judge's hint (and the result when
    there is no judge or the judge fails)."""
    keys = _keys(data)
    out, details = [], []
    for rv in data["review"].get("units", []):
        uid, key = str(rv["unit_id"]), keys[str(rv["unit_id"])]
        dels: dict[str, set[int]] = {}
        for c in rv.get("count_decisions") or []:
            if c.get("field") == "__delete__" and isinstance(c.get("record"), int):
                dels.setdefault(c["table"], set()).add(c["record"])
        if not dels:
            continue
        trace = data["traces"].get(rv.get("trace_id")) or {"inputs": {}, "tools": []}
        seen = _seen_records(trace, key)
        items = []
        for table, gone in dels.items():
            recs = seen.get(table) or {}
            for i in sorted(gone):
                agent = next((c.get("reason") for c in rv["count_decisions"]
                              if c.get("table") == table and c.get("record") == i), None)
                why = _why(table, i, gone, recs, agent or "") if i in recs else \
                    f"{table} record {i}: Agent2 did not read it with a tool"
                items.append({"unit": key, "table": table, "record": i, "agent2_reason": agent, "observed": why,
                              "reason": why, "verdict": None, "by": "code", "trace_id": rv.get("trace_id")})
        if judge and trace["inputs"]:
            try:
                verdicts = _judge_unit(judge, key, trace["inputs"], seen, items)
                for it in items:
                    v = verdicts.get((it["table"], it["record"]))
                    if v and v.get("reason"):
                        it.update(reason=v["reason"], verdict=v.get("verdict"), by="judge")
            except Exception as e:  # keep the code reasons
                print(f"Related_tables_Agent2_choices: judge failed for unit {key} ({e})", file=sys.stderr)
        out.append({key: [it["reason"] for it in items]})
        details += items
    judged = [d for d in details if d["verdict"]]
    return {**_head(data, "Related_tables_Agent2_choices"), "Reason": out, "details": details,
            "verdicts": dict(Counter(d["verdict"] for d in judged)),
            "score": sum(d["verdict"] == "justified" for d in judged) / len(judged) if judged else None}
