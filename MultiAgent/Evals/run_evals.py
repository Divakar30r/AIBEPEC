"""Run the custom evaluators, save them to Evals/results/<thread_id>.json and (tracing on) attach each one as
LangSmith feedback to the trace it judges.

    uv run python -m Evals.run_evals --all                 mapping + rules + latest run
    uv run python -m Evals.run_evals --mapping             Schemamatch_context_Sufficiency, type_variations
    uv run python -m Evals.run_evals --rules               Rule_Config_Deviation, Rule_Config_violation
    uv run python -m Evals.run_evals --run [RUN_ID]        Agent2 choices / stats / tool stats (default: latest run)
    --no-llm   code checks only (no judge call)      --no-feedback   do not send results to LangSmith
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from typing import Any

from . import tracing
from .common import ROOT, Judge, save_result
from .evaluators import agent2, mapping, rules


def make_judge() -> Judge | None:
    """The external judge: Evals/llm.py with its own HF settings (Evals/.env), traced like any other call.
    None (code checks only) when Evals/.env has no token."""
    from . import llm
    cfg = llm.load_settings()
    if not cfg.hf_token:
        print("judge: no HUGGINGFACEHUB_API_TOKEN in Evals/.env - code checks only", file=sys.stderr)
        return None
    print(f"judge: {cfg.hf_model}")
    return lambda system, user: llm.ask(system, user, cfg)


def _publish(results: list[dict[str, Any]], feedback: bool) -> None:
    for r in results:
        path = save_result(r)
        sent = feedback and tracing.feedback(r.get("trace_id"), r["evaluation"], _value(r), comment=_summary(r))
        print(f"{r['evaluation']:<32} thread {r['thread_id']:<28} {_summary(r)}"
              f"  -> {path.name}{' + LangSmith' if sent else ''}")


def _value(r: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in r.items() if k not in ("evaluation", "trace_id", "details")}


def _summary(r: dict[str, Any]) -> str:
    e = r["evaluation"]
    if e == "Schemamatch_context_Sufficiency":
        doubt = [x["key"] for x in r["results"] if str(x.get("double_check", "backed")) != "backed"]
        head = (f"score {r['score']}, insufficient: {r['insufficient'] or 'none'}" if r["judged"]
                else f"{len(r['results'])} column(s), not judged (profiler counts only)")
        return head + (f"; issues to double-check: {doubt}" if doubt else "")
    if e == "type_variations":
        return f"UnAligned {r['UnAligned'] or 'none'}"
    if e.startswith("Rule_Config"):
        return json.dumps(r["context_feedback"]) if r["context_feedback"] else "none"
    if e == "Agent2Stats":
        return f"{r['units_reviewed']} unit(s), totals {r['totals']}"
    if e == "Agent2Toolstats":
        return f"{r['total_calls']} tool call(s) in {len(r['per_call'])} call(s)"
    return (f"{sum(len(next(iter(x.values()))) for x in r['Reason'])} deletion(s) explained"
            + (f", judge {r['verdicts']}" if r.get("verdicts") else " (code reasons)"))


def _shown(rt: Any, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The results also as the evals_* trace's Output in LangSmith (feedback goes on the judged trace)."""
    tracing.set_outputs(rt, {r["evaluation"]: _value(r) for r in results})
    return results


def run_mapping(judge: Judge | None) -> list[dict[str, Any]]:
    ctx = mapping._context()
    with tracing.trace("evals_mapping", ctx.get("thread_id") or "mapping_unknown", agent="Evals") as rt:
        return _shown(rt, [mapping.Schemamatch_context_Sufficiency(ctx=ctx, judge=judge), mapping.type_variations(ctx=ctx, judge=judge)])


def run_rules(judge: Judge | None) -> list[dict[str, Any]]:
    thread = f"rules_{datetime.now():%Y%m%d_%H%M%S}"
    with tracing.trace("evals_rules", thread, agent="Evals") as rt:
        return _shown(rt, list(rules.evaluate(judge, thread, tracing.run_id(rt))))


def run_agent2(run_id: str | None, judge: Judge | None = None) -> list[dict[str, Any]]:
    run_id = run_id or agent2.latest_run_id()
    if not run_id:
        print("no run file in DataGenerator/output", file=sys.stderr)
        return []
    try:
        data = agent2.load(run_id)  # the run's Agent2 traces, from LangSmith
    except RuntimeError as e:
        print(f"Agent2 evals skipped: {e}", file=sys.stderr)
        return []
    with tracing.trace("evals_agent2", data["thread_id"], {"run_id": run_id}, agent="Evals") as rt:
        return _shown(rt, [agent2.related_tables_choices(data, judge), agent2.agent2_stats(data),
                           agent2.agent2_toolstats(data)])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--mapping", action="store_true")
    ap.add_argument("--rules", action="store_true")
    ap.add_argument("--run", nargs="?", const="", default=None, metavar="RUN_ID")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--no-feedback", action="store_true")
    a = ap.parse_args()
    if not (a.all or a.mapping or a.rules or a.run is not None):
        ap.error("pick --all, --mapping, --rules or --run [RUN_ID]")
    judge = None if a.no_llm else make_judge()
    print(f"LangSmith tracing: {'on, project ' + str(tracing.project()) if tracing.enabled() else 'off'}")
    results: list[dict[str, Any]] = []
    if a.all or a.mapping:
        results += run_mapping(judge)
    if a.all or a.rules:
        results += run_rules(judge)
    if a.all or a.run is not None:
        results += run_agent2(a.run or None, judge)
    _publish(results, not a.no_feedback)
    tracing.flush()


if __name__ == "__main__":
    main()
