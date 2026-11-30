"""Agent2 evaluators over one run (code only - the files already hold everything).

Related_tables_Agent2_choices  why each related record Agent2 deleted was the one picked
Agent2Stats                    per unit: how many A) conversions, B) count decisions, C) suggestions
Agent2Toolstats                per unit: how many tool calls of each kind (get / count / delete / date / codes)
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .. import prompts
from ..common import AGENT2_LOGS, COUNT_DUMP, REGISTRY_DUMP, RUNS, read_json

TOOL_KIND = {"get_value": "get", "get_values": "get", "count_values": "count", "delete_records": "delete",
             "date_status": "date", "date_difference": "date", "state_lookup": "codes", "pincode_lookup": "codes"}


def latest_run_id(runs: Path = RUNS) -> str | None:
    files = sorted(runs.glob("run_*.json"), key=lambda p: p.stat().st_mtime)
    return files[-1].stem[4:] if files else None


def load(run_id: str, runs: Path = RUNS, logs: Path = AGENT2_LOGS) -> dict[str, Any]:
    sessions = [read_json(p, {}) for p in sorted(logs.glob(f"session_{run_id}_*.json"))]
    sessions = [s for s in sessions if s]
    last = sessions[-1] if sessions else {}
    return {"run_id": run_id, "run": read_json(runs / f"run_{run_id}.json", {}) or {},
            "review": read_json(runs / f"llm_review_{run_id}.json", {}) or {}, "sessions": sessions,
            "thread_id": last.get("thread_id") or f"agent2_{run_id}", "trace_id": last.get("trace_id")}


def _keys(data: dict[str, Any]) -> dict[str, str]:
    out = {str(u["unit_id"]): u.get("key") or str(u["unit_id"]) for u in data["run"].get("units", [])}
    out.update({str(u["unit_id"]): u.get("key") or out.get(str(u["unit_id"])) for u in data["review"].get("units", [])})
    return out


def _head(data: dict[str, Any], name: str) -> dict[str, Any]:
    return {"evaluation": name, "thread_id": data["thread_id"], "trace_id": data["trace_id"], "run_id": data["run_id"]}


def agent2_stats(data: dict[str, Any]) -> dict[str, Any]:
    keys = _keys(data)
    per = [{keys.get(str(u["unit_id"]), str(u["unit_id"])): [{
        "A": len(u.get("conversions") or []), "B": len(u.get("count_decisions") or []),
        "C": len(u.get("suggestions") or [])}]} for u in data["review"].get("units", [])]
    totals = Counter()
    for p in per:
        totals.update(next(iter(p.values()))[0])
    return {**_head(data, "Agent2Stats"), data["run_id"]: per, "totals": dict(totals),
            "units_reviewed": len(per)}


def agent2_toolstats(data: dict[str, Any]) -> dict[str, Any]:
    keys = _keys(data)
    per_unit: dict[str, Counter] = {}
    per_call = []
    for s in data["sessions"]:
        call = Counter()
        for c in s.get("tool_calls") or []:
            try:
                uid = str(json.loads(c.get("args") or "{}").get("unit_id"))
            except (json.JSONDecodeError, AttributeError):
                uid = "?"
            kind = TOOL_KIND.get(c.get("name"), c.get("name"))
            per_unit.setdefault(keys.get(uid, uid), Counter())[kind] += 1
            call[kind] += 1
        if s.get("tools_offered"):
            per_call.append({"trace_id": s.get("trace_id"), "round": s.get("round"), "batch": s.get("batch"),
                             "tools": dict(call), "calls": sum(call.values())})
    return {**_head(data, "Agent2Toolstats"), data["run_id"]: [{k: [dict(v)]} for k, v in per_unit.items()],
            "per_call": per_call, "total_calls": sum(sum(v.values()) for v in per_unit.values())}


def _count_fields(table: str) -> list[str]:
    """Record keys of the count-rule targets counted in this table, e.g. PolStakes -> ['StakerCodes.Unique']."""
    rules = (read_json(COUNT_DUMP, {}) or {}).get("rules", [])
    return sorted({r["target"][len(table) + 1:] for r in rules
                   if r.get("counts_records_of") == table and str(r.get("target", "")).startswith(table + ".")})


def _rule_fields(table: str) -> list[str]:
    """Record keys of this table's fields that rules govern (not names / ids), e.g. StakerStatus, Gender."""
    rules = (read_json(REGISTRY_DUMP, {}) or {}).get("rules", {})
    return sorted(f[len(table) + 1:] for f in rules if f.startswith(table + "."))


def _why(table: str, idx: int, gone: set[int], recs: list[dict[str, Any]], agent_reason: str = "") -> str:
    rec = recs[idx]
    for f in _count_fields(table) or []:
        group = [i for i, r in enumerate(recs) if r.get(f) == rec.get(f)]
        if len(group) < 2:
            continue
        kept = [i for i in group if i not in gone]
        what = f"{table} had duplicate records of type <{table}.{f}={rec.get(f)}>"
        said = (agent_reason or "").lower()

        def in_reason(k: str) -> bool:  # Agent2's reason names the field or the deleted record's value of it
            v = str(rec.get(k) or "").lower()
            return k.split(".")[-1].lower() in said or (len(v) > 1 and re.search(rf"\b{re.escape(v)}\b", said) is not None)
        candidates = set(_rule_fields(table)) | {k for k in rec if "status" in k.lower()}
        order = sorted(candidates, key=lambda k: (not in_reason(k), "status" not in k.lower(), k))
        for k in order:  # a field where the deleted record stands apart from the ones kept
            if k == f or k not in rec:
                continue
            if kept and all(recs[i].get(k) != rec.get(k) for i in kept):
                return f"{what} and this one had <{table}.{k}={rec.get(k)}>"
        if idx == min(group):
            return f"{what} and it was first hence picked"
        if idx == max(group):
            return f"{what} and it was last hence picked"
        return f"{what} and it was randomly picked among the duplicates"
    return f"{table} record {idx} was deleted though no count-rule value was duplicated"


def _session_for(data: dict[str, Any], uid: str) -> dict[str, Any] | None:
    """The latest Agent2 call that was sent this unit (its draft, rules and context = what Agent2 saw)."""
    return next((s for s in reversed(data["sessions"]) if uid in (s.get("units_sent") or {})), None)


def _judge_unit(judge, key: str, session: dict[str, Any], uid: str, items: list[dict[str, Any]]) -> dict[tuple, dict]:
    from ..common import parse_json_reply
    user = prompts.CHOICES_USER.format(
        rules=session.get("rules_sent") or "(not recorded)", count_rules=session.get("count_rules_sent") or "(not recorded)",
        context=session.get("context_sent") or "REVIEWER CONTEXT: (none)", key=key,
        draft=json.dumps(session["units_sent"][uid].get("draft"), ensure_ascii=False),
        deletions=json.dumps([{k: it[k] for k in ("table", "record", "agent2_reason", "observed")} for it in items],
                             ensure_ascii=False))
    reply = parse_json_reply(judge(prompts.CHOICES_SYSTEM, user))
    return {(d.get("table"), d.get("record")): d for d in reply.get("deletions") or []}


def related_tables_choices(data: dict[str, Any], judge=None) -> dict[str, Any]:
    """Why each deleted related record was the one picked. With a judge: judged against exactly what Agent2 was
    sent (session log: units_sent, rules_sent, count_rules_sent, context_sent); the code reason is its hint and
    the fallback (no judge, no session for the unit, or a judge failure)."""
    keys = _keys(data)
    units = {str(u["unit_id"]): u for u in data["run"].get("units", [])}
    out, details = [], []
    for rv in data["review"].get("units", []):
        uid = str(rv["unit_id"])
        dels: dict[str, set[int]] = {}
        for c in rv.get("count_decisions") or []:
            if c.get("field") == "__delete__" and isinstance(c.get("record"), int):
                dels.setdefault(c["table"], set()).add(c["record"])
        if not dels:
            continue
        u, key = units.get(uid) or {}, keys.get(uid, uid)
        session = _session_for(data, uid)
        sent = ((session or {}).get("units_sent") or {}).get(uid, {}).get("draft") or {}
        items = []
        for table, gone in dels.items():
            recs = sent.get(table) or (u.get("before_llm") or {}).get(table) or (u.get("draft") or {}).get(table) or []
            for i in sorted(gone):
                agent = next((c.get("reason") for c in rv["count_decisions"]
                              if c.get("table") == table and c.get("record") == i), None)
                why = _why(table, i, gone, recs, agent or "") if 0 <= i < len(recs) else f"{table} record {i} not found in the unit"
                items.append({"unit": key, "table": table, "record": i, "agent2_reason": agent, "observed": why,
                              "reason": why, "verdict": None, "by": "code"})
        if judge and session:
            try:
                verdicts = _judge_unit(judge, key, session, uid, items)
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
