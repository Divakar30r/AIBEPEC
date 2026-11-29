"""Field order - "Nested dependencies" - from registry_dump.json plus the APPROVED implied links.

  level  Ln = depth in the dependency graph (L0 = depends on nothing)
  rank   A, B, ... within a level = most dependants first (counting indirect ones), then evaluation order
         -> PolicyType is L0-A
  derived  the value comes from other fields: a Range_C / refs rule, or an implied derivation
           (e.g. ExpirationDate = EffectiveDate + Term). A derivation makes the field a CHILD of its inputs.
  checks   consistency checks between fields (e.g. PolicyStatus vs ExpirationDate). No direction, no child.

Implied relations exist only in FieldDesc.MD: they are the APPROVED entries in Rule programs
(Tools/programs.relations); a derivation comes from an entry's "derives", a check from the fields it reads.
A fix may change a field only if it is not derived and has no children; otherwise the fix is left to Agent2/human.
"""
from __future__ import annotations

import json
import string
from pathlib import Path
from typing import Any

DUMP = Path(__file__).resolve().parents[1] / "DAGRegistry" / "registry_dump.json"
COUNT_DUMP = Path(__file__).resolve().parents[1] / "DAGRegistry" / "count_dump.json"


def counted(count_dump: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """PolRefCount, per counted field: {"by": [condition fields], "limits": ["INS 1..1", "SPS 0..1 (AC,CI,..); 0 (DI,TL)"]}."""
    if count_dump is None:
        try:
            count_dump = json.loads(COUNT_DUMP.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    out: dict[str, dict[str, Any]] = {}
    for r in count_dump.get("rules", []):
        o = out.setdefault(r["target"], {"by": set(), "limits": []})
        parts = []
        for c in r.get("combinations", []):
            o["by"].update(c.get("when", {}))
            lo, hi = c["count"]["min"], c["count"]["max"]
            cond = ", ".join("any" if w.get("any") else ",".join(w.get("in", [])) for w in c.get("when", {}).values())
            parts.append(f"{'not allowed' if hi == 0 else f'{lo}..{hi}'} ({cond or 'always'})")
        o["limits"].append(f"{r['value']}: " + "; ".join(parts))
    return {t: {"by": sorted(v["by"]), "limits": v["limits"]} for t, v in out.items()}


def _approved(implied: dict[str, Any] | None, kind: str) -> list[dict[str, Any]]:
    return [x for x in (implied or {}).get(kind, []) if x.get("status") == "approved"]


def field_order(dump: dict[str, Any] | None = None, implied: dict[str, Any] | None = None,
                count_dump: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """field -> {level, rank, label, depends_on, children, dependants, derived, derived_from, checks, source}"""
    dump = dump if dump is not None else json.loads(DUMP.read_text(encoding="utf-8"))
    rules = dump.get("rules", {})
    evo = list(dump.get("fields", []))
    deps: dict[str, set[str]] = {f: set(r.get("depends_on", [])) for f, r in rules.items()}
    for parent, kids in dump.get("dependency_graph", {}).items():
        for k in kids:
            deps.setdefault(k, set()).add(parent)
    derived_from: dict[str, set[str]] = {}
    for f, r in rules.items():
        for b in r.get("branches", []):
            if b.get("constraint") == "Range_C" or b.get("refs"):
                derived_from.setdefault(f, set()).update(b.get("refs", []))
    implied_fields: set[str] = set()
    by: dict[str, set[str]] = {}  # field -> program ids that relate it
    for d in _approved(implied, "derived"):
        if d.get("program"):
            by.setdefault(d["field"], set()).add(d["program"])
        src = set(d.get("from", []))
        deps.setdefault(d["field"], set()).update(src)
        derived_from.setdefault(d["field"], set()).update(src)
        implied_fields |= {d["field"]} | src
    checks: dict[str, set[str]] = {}
    for c in _approved(implied, "checks"):
        fs = list(c.get("fields", []))
        for f in fs:
            checks.setdefault(f, set()).update(x for x in fs if x != f)
            implied_fields.add(f)
            if c.get("program"):
                by.setdefault(f, set()).add(c["program"])
    fields = set(evo) | set(rules) | set(deps) | {p for ps in deps.values() for p in ps} | implied_fields
    for f in fields:
        deps.setdefault(f, set())
    children: dict[str, set[str]] = {f: set() for f in fields}
    for f, ps in deps.items():
        for p in ps:
            children[p].add(f)

    level: dict[str, int] = {}

    def lvl(f: str, seen: frozenset = frozenset()) -> int:
        if f in level:
            return level[f]
        if f in seen:  # cycle: stop climbing
            return 0
        level[f] = v = 1 + max((lvl(p, seen | {f}) for p in deps[f]), default=-1)
        return v

    def below(f: str, seen: set[str] | None = None) -> set[str]:
        seen = set() if seen is None else seen
        for c in children[f]:
            if c not in seen:
                seen.add(c)
                below(c, seen)
        return seen

    pos = {f: i for i, f in enumerate(evo)}
    cnt = counted(count_dump)
    out: dict[str, dict[str, Any]] = {}
    for f in fields:
        out[f] = {"field": f, "level": lvl(f), "depends_on": sorted(deps[f]), "children": sorted(children[f]),
                  "dependants": len(below(f)), "derived": f in derived_from,
                  "derived_from": sorted(derived_from.get(f, [])), "checks": sorted(checks.get(f, [])),
                  "source": "rules" if f in rules else "implied" if f in implied_fields else "graph",
                  "programs": sorted(by.get(f, [])),
                  "counted_by": cnt.get(f, {}).get("by", []), "count_limits": cnt.get(f, {}).get("limits", [])}
    by_level: dict[int, list[str]] = {}
    for f, o in out.items():
        by_level.setdefault(o["level"], []).append(f)
    for lv, fs in by_level.items():
        fs.sort(key=lambda f: (-out[f]["dependants"], pos.get(f, len(pos)), f))
        for i, f in enumerate(fs):
            r = string.ascii_uppercase[i] if i < 26 else f"Z{i - 25}"
            out[f]["rank"], out[f]["label"] = r, f"L{lv}-{r}"
    return out


def ordered(order: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(order.values(), key=lambda o: (o["level"], o["rank"]))


def sort_key(order: dict[str, dict[str, Any]], field: str) -> tuple:
    o = order.get(field)
    return (o["level"], o["rank"]) if o else (99, "Z")


def fixable(order: dict[str, dict[str, Any]], field: str) -> str | None:
    """None if a fix may change this field, else the reason it may not."""
    o = order.get(field)
    if o is None:
        return None  # unknown to the graph (e.g. a free text field): no dependency reason against it
    if o["derived"]:
        return f"{field} is derived from {', '.join(o['derived_from']) or 'other fields'}"
    if o["children"]:
        return f"{field} has {o['dependants']} dependant(s): {', '.join(o['children'])}"
    return None


def text(order: dict[str, dict[str, Any]]) -> str:
    """Compact table for the LLM prompt."""
    lines = []
    for o in ordered(order):
        bits = [f"{o['label']} {o['field']}"]
        if o["depends_on"]:
            bits.append(f"depends on {', '.join(o['depends_on'])}")
        if o["derived"]:
            bits.append(f"DERIVED from {', '.join(o['derived_from'])} - never set it in a fix")
        if o["children"]:
            bits.append(f"children: {', '.join(o['children'])} - do not fix")
        elif not o["derived"]:
            bits.append("no children - may be fixed")
        if o["checks"]:
            bits.append(f"checked against {', '.join(o['checks'])} (check, not a child)")
        if o.get("counted_by"):
            bits.append(f"COUNTED per {', '.join(o['counted_by'])}: {' | '.join(o['count_limits'])}")
        lines.append(" | ".join(bits))
    return "\n".join(lines)
