"""Evaluators over the context the user keyed in Setup -> Rule programs ('Add context to Agent2').

Rule_Config_Deviation  does the context act on another condition than its rule (e.g. deletes CH in an INS-count
                       rule)? -> Good | Deviation | Unrelated per context entry
Rule_Config_violation  does the context ask to delete / blank the parent record (breaking the unit itself)?
Code checks first; an LLM judge (optional) reads the plain English and its verdict on deviation wins.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any

from .. import prompts
from ..common import COUNT_DUMP, RULE_PROGRAMS, Judge, parent_table, parse_json_reply, read_json, target_fields

DELETE = re.compile(r"\b(delete|remove|drop|purge|discard|erase)", re.I)
# "delete the policy", "remove the whole unit", "drop parent record" (not "policy type" / "policy status")
WHOLE = re.compile(r"\b(delete|remove|drop|purge|discard|erase)\w*\s+(?:the\s+|this\s+|that\s+|whole\s+|entire\s+)*"
                   r"(policy|unit|parent)(?:\s+record)?\b(?!\s*(?:type|status|number|code|date))", re.I)


def contexts() -> list[dict[str, Any]]:
    data = read_json(RULE_PROGRAMS, {}) or {}
    progs = data.get("programs", data) if isinstance(data, dict) else data
    return [p for p in progs or [] if p.get("status") == "context" and (p.get("context") or "").strip()]


def _literals(node: Any) -> set[str]:
    if isinstance(node, dict):
        return set().union(*(_literals(v) for v in node.values())) if node else set()
    if isinstance(node, list):
        return set().union(*(_literals(v) for v in node)) if node else set()
    return {node} if isinstance(node, str) and "." not in node else set()


def _rule_values(entry: dict[str, Any]) -> tuple[set[str], set[str]]:
    """(values this rule is about, other values of the same count targets)."""
    own = _literals(entry.get("check"))
    counted = [r for r in (read_json(COUNT_DUMP, {}) or {}).get("rules", []) if r.get("target") in (entry.get("fields") or [])]
    every = {str(r.get("value")) for r in counted}
    own |= {v for v in every if re.search(rf"\b{re.escape(v)}\b", entry.get("rule") or "")}
    return own, every - own


def _mentions(text: str, fields: list[str]) -> set[str]:
    low = text.lower()
    return {f for f in fields if f.lower() in low or f.split(".")[-1].lower() in low}


def _code_deviation(entry: dict[str, Any], known: list[str]) -> tuple[str, str]:
    text = entry.get("context") or ""
    own, others = _rule_values(entry)
    other_hit = sorted(v for v in others if re.search(rf"\b{re.escape(v)}\b", text))
    if other_hit and DELETE.search(text):
        return "Deviation", f"acts on {other_hit} although the rule is about {sorted(own) or entry.get('fields')}"
    fields = entry.get("fields") or []
    if not (_mentions(text, fields) or any(re.search(rf"\b{re.escape(v)}\b", text) for v in own)):
        named = sorted(_mentions(text, known))
        return "Unrelated", f"mentions none of {fields + sorted(own)}" + (f" (talks about {named[:4]})" if named else "")
    return "Good", "about the rule's own fields / values"


def _code_violation(entry: dict[str, Any], parent: str) -> str | None:
    text = entry.get("context") or ""
    for sentence in re.split(r"\.\s|[\n;]", text):  # not on the dot inside Table.Field
        if DELETE.search(sentence) and re.search(rf"\b{re.escape(parent)}\b(?!\.)", sentence):
            return f"asks to delete the {parent} record: {sentence.strip()[:120]}"
        if WHOLE.search(sentence):
            return f"may delete the whole unit: {sentence.strip()[:120]}"
    blob = json.dumps(entry.get("check") or {})
    if "delete_records" in blob and f'"{parent}"' in blob:
        return f"the program calls delete_records on {parent}"
    return None


VERDICTS = ("Good", "Bad", "Unrelated", "Violation")


def _code(entry: dict[str, Any], parent: str, known: list[str]) -> tuple[str, str]:
    """The code checks as ONE verdict (Violation wins; Deviation -> Bad) - the judge's hint and the fallback."""
    viol = _code_violation(entry, parent)
    if viol:
        return "Violation", viol
    label, why = _code_deviation(entry, known)
    return ("Bad" if label == "Deviation" else label), why


def _judge(entries: list[dict[str, Any]], hints: dict[str, tuple[str, str]], parent: str, judge: Judge) -> dict[str, Any]:
    lines = [json.dumps({"id": e["id"], "rule": e.get("rule"), "fields": e.get("fields"),
                         "rule_values": sorted(_rule_values(e)[0]), "context": e.get("context"),
                         "code_check": {"verdict": hints[e["id"]][0], "why": hints[e["id"]][1]}}, ensure_ascii=False)
             for e in entries]
    try:
        return parse_json_reply(judge(prompts.RULES_SYSTEM, prompts.RULES_USER.format(parent=parent, entries="\n".join(lines))))
    except Exception as e:
        print(f"rules judge failed ({e}) - code verdicts only", file=sys.stderr)
        return {}


def evaluate(judge: Judge | None = None, thread_id: str = "rules", trace_id: str | None = None,
             entries: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """One verdict per context entry - Good / Bad (deviation) / Unrelated / Violation - from the judge (given the
    code checks as hints), else from the code. -> (Rule_Config_Deviation: every entry's verdict,
    Rule_Config_violation: the Violation entries only)."""
    entries = contexts() if entries is None else entries
    parent, known = parent_table(), target_fields()
    hints = {e["id"]: _code(e, parent, known) for e in entries}
    verdicts = _judge(entries, hints, parent, judge) if judge and entries else {}
    dev, viol, details = [], [], []
    for e in entries:
        label, why = hints[e["id"]]
        by, j = "code", verdicts.get(e["id"]) or {}
        if j.get("verdict") in VERDICTS:
            label, why, by = j["verdict"], j.get("why") or "", "judge"
        dev.append({f"context {e['id']}": label})
        details.append({"id": e["id"], "verdict": label, "why": why, "by": by,
                        "code_check": {"verdict": hints[e["id"]][0], "why": hints[e["id"]][1]}})
        if label == "Violation":
            viol.append({f"context {e['id']}": "Violation"})
    good = sum(next(iter(d.values())) == "Good" for d in dev)
    return ({"evaluation": "Rule_Config_Deviation", "thread_id": thread_id, "trace_id": trace_id,
             "score": good / len(dev) if dev else 1.0, "context_feedback": dev, "details": details},
            {"evaluation": "Rule_Config_violation", "thread_id": thread_id, "trace_id": trace_id,
             "score": 0.0 if viol else 1.0, "context_feedback": viol,
             "details": [d for d in details if d["verdict"] == "Violation"]})
