"""Programs agent: runs the human-APPROVED rule programs (DAGRegistry/rule_programs.json) on every unit.
No LLM call - the LLM wrote the programs once (Setup tab, step 5); the app executes them.

Per unit, programs run in file order on a working copy (a later program sees earlier fixes). Each proposed
change is screened like Agent 2's A) conversions: it is kept only if the changed cell passes its field rule and
the unit gets no NEW rule / count violation from it, and no other approved program's check that passed starts
failing (fixes never undo each other - such cases stay with Agent 2 / the human).
  * halted unit    -> kept fixes are applied through the normal re-run (generation resumes from the halt)
  * completed unit -> kept fixes are written to the draft only if the unit still passes every rule
Changes are recorded as `program_applied` (audited as author "Program"; not fed into LLM feedback).

    uv run python -m Supervisor.programs_agent DataGenerator/output/run_X.json --dry-run   # show, write nothing
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any

from . import ROOT  # noqa: F401  (sets sys.path)
import generator  # noqa: E402
from schema import build_plan  # noqa: E402
from settings import Config, load_config  # noqa: E402

from Tools import programs, steps  # noqa: E402


def _vkey(v: dict[str, Any]) -> tuple:
    return (v.get("kind"), v.get("table"), v.get("record"), v.get("field"), str(v.get("value")))


def _cell(draft: dict[str, Any], c: dict[str, Any]) -> dict[str, Any]:
    return draft[c["table"]] if c["record"] is None else draft[c["table"]][c["record"]]


def _check_ok(prog: dict[str, Any], draft: dict[str, Any]) -> bool | None:
    return steps.run_program({"id": prog.get("id"), "check": prog["check"]}, draft)["ok"]


def _breaks_others(me: dict[str, Any], progs: list[dict[str, Any]], before: dict[str, Any],
                   after: dict[str, Any]) -> list[str]:
    """Other approved programs whose check passed before this change and fails after it."""
    return [q["id"] for q in progs if q is not me
            and _check_ok(q, before) is True and _check_ok(q, after) is False]


def propose(u: dict[str, Any], progs: list[dict[str, Any]], cfg: Config, plan, registry) -> dict[str, Any]:
    """Run the programs on one unit (read-only). -> {"kept": [...], "rejected": [...], "results": [...]}"""
    levels = len(plan.levels) if u["status"] == "completed" else int(u.get("levels_done") or 0)
    work = copy.deepcopy(u["draft"])
    base = {_vkey(v) for v in generator.check_all(registry, cfg, plan, work, levels)}
    kept, rejected, results = [], [], []
    for p in progs:
        r = steps.run_program(p, work)
        results.append({k: r.get(k) for k in ("id", "ok", "error")})
        for c in r["changes"]:
            trial = copy.deepcopy(work)
            _cell(trial, c)[c["field"]] = c["to"]
            new = [v for v in generator.check_all(registry, cfg, plan, trial, levels)
                   if _vkey(v) not in base or (v.get("table"), v.get("record"), v.get("field"))
                   == (c["table"], c["record"], c["field"])]
            if new:
                rejected.append({**c, "rejected": "; ".join(f"{v['table']}.{v['field']}: {v.get('reason', v.get('kind'))}"
                                                           for v in new[:3])})
                continue
            broken = _breaks_others(p, progs, work, trial)
            if broken:  # fixes must not undo each other - this case is left to Agent2 / the human
                rejected.append({**c, "rejected": f"would break approved program(s): {', '.join(broken)}"})
                continue
            work = trial
            kept.append(c)
    return {"kept": kept, "rejected": rejected, "results": results, "draft": work}


def run_programs(run_path: Path | str, cfg: Config | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Apply approved programs to every unit of a run file. Returns stats (+ per-unit detail)."""
    cfg = cfg or load_config()
    path = Path(run_path)
    progs = programs.approved_runnable()  # dependency-only entries shape the Field order, nothing to run
    stats: dict[str, Any] = {"programs": len(progs), "units_fixed": 0, "cells": 0, "rejected": 0,
                             "errors": 0, "completed_now": 0, "units": []}
    if not progs:
        return stats
    plan, registry = build_plan(cfg), generator.load_rules()
    data = json.loads(path.read_text(encoding="utf-8"))
    for u in data["units"]:
        res = propose(u, progs, cfg, plan, registry)
        stats["rejected"] += len(res["rejected"])
        stats["errors"] += sum(1 for r in res["results"] if r.get("error"))
        stats["units"].append({"unit_id": u["unit_id"], "status": u["status"], **{k: res[k] for k in ("kept", "rejected", "results")}})
        if not res["kept"] or dry_run:
            continue
        stats["units_fixed"] += 1
        stats["cells"] += len(res["kept"])
        if u["status"] == "needs_review":
            fixes = [{"table": c["table"], "record": c["record"], "field": c["field"], "value": c["to"]} for c in res["kept"]]
            new = generator._rerun_once(path, u["unit_id"], fixes, cfg, author="program")
            stats["completed_now"] += new["status"] == "completed"
        elif u["status"] == "completed":
            if generator.check_all(registry, cfg, plan, res["draft"], len(plan.levels)):
                stats["units_fixed"] -= 1
                stats["cells"] -= len(res["kept"])
                continue  # would break a completed unit - leave it as it is
            _write_completed(path, u["unit_id"], res)
    if not dry_run:
        generator.collect_if_done(path)
    return stats


def _write_completed(path: Path, unit_id: int, res: dict[str, Any]) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    u = next(x for x in data["units"] if x["unit_id"] == unit_id)
    log = list(u.get("program_applied", []))
    for c in res["kept"]:
        old = _cell(u["draft"], c).get(c["field"])
        _cell(u["draft"], c)[c["field"]] = c["to"]
        log.append({"table": c["table"], "record": c["record"], "field": c["field"], "from": old, "to": c["to"],
                    "rule": c["rule"], "attempt": int(u.get("attempts", 0))})
        u["notes"].append(f"{c['table']}.{c['field']}: {old!r} -> {c['to']!r} (rule program '{c['rule']}', no LLM call)")
    u["program_applied"] = log
    path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")


def summary(stats: dict[str, Any]) -> str:
    if not stats["programs"]:
        return "no approved rule programs - skipped"
    return (f"{stats['programs']} approved program(s): {stats['cells']} cell(s) fixed in {stats['units_fixed']} unit(s)"
            f" ({stats['completed_now']} halted unit(s) completed), {stats['rejected']} fix(es) rejected by the rules, "
            f"{stats['errors']} program error(s)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--dry-run", action="store_true", help="show what would change; write nothing")
    a = ap.parse_args()
    st = run_programs(a.run, dry_run=a.dry_run)
    print(summary(st) + ("  [dry run]" if a.dry_run else ""))
    for u in st["units"]:
        for c in u["kept"]:
            print(f"  unit {u['unit_id']} ({u['status']}): {c['table']}"
                  f"{'' if c['record'] is None else '#' + str(c['record'])}.{c['field']}: {c['from']!r} -> {c['to']!r} [{c['rule']}]")
        for c in u["rejected"]:
            print(f"  unit {u['unit_id']}: REJECTED {c['table']}.{c['field']} -> {c['to']!r} [{c['rule']}]: {c['rejected']}")
        for r in u["results"]:
            if r.get("error"):
                print(f"  unit {u['unit_id']}: program {r['id']} could not run: {r['error']}")


if __name__ == "__main__":
    main()
