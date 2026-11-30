"""Batched LLM review of a DataGenerator run's needs_review units -> llm_review_<run_id>.json (suggestions only).

    python review.py [run_file] [--units=1,4] [--trigger=rerun] [--print-prompt]   # default: newest run_*.json

Every LLM call is logged to logs/session_<run_id>_<ts>_r<round>.json (units sent, raw + parsed reply),
unless "session_log": false in config.json.

Round 1: one call for ALL halted units (A conversions, B count decisions, C suggestions).
A+B are applied to a copy and re-validated locally (no DB). Units still failing get ONE more batched call;
anything still failing/conflicting after max_rounds is marked skipped_conflict. The run file is not modified.
"""
from __future__ import annotations

import copy
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent / "DAGRegistry", HERE.parent / "DataGenerator"):
    if str(p) not in sys.path:
        sys.path.append(str(p))
if sys.path[0] != str(HERE):
    sys.path.insert(0, str(HERE))  # our settings/llm win over DataGenerator's modules of the same name

import feedback  # noqa: E402
import prompts  # noqa: E402
from context import compact_counts, compact_rules, dumps, unit_payload  # noqa: E402
from llm import ask, ask_tools, parse_json, tool_support  # noqa: E402
from settings import Settings, load_settings  # noqa: E402
from Evals import tracing  # noqa: E402  (llm.py put MultiAgent/ on sys.path; LangSmith, no-op without a key)


# --------------------------------------------------------------------------- local validation (read-only reuse)
def _validate(draft: dict[str, Any], registry, count_dump, before: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """before: the unit as it was BEFORE the changes - its fields stay 'attempted', so a count rule still applies
    after records were deleted (an empty table must not pass 'exactly 1 INS')."""
    from count_rules import check_draft_counts  # DataGenerator/count_rules.py
    parent = next(t for t, d in draft.items() if isinstance(d, dict))

    def rows(table: str, record, ctx):
        return [{"kind": "field", "table": v.table, "field": v.field, "record": record, "value": v.value,
                 "reason": v.reason} for v in registry.validate_row(ctx) if v.table == table]

    out = rows(parent, None, {parent: draft[parent]})
    for child, recs in draft.items():
        if child != parent:
            for i, rec in enumerate(recs):
                out += rows(child, i, {parent: draft[parent], child: rec})
    attempted = {f"{t}.{f}" for src in (draft, before or {}) for t, d in src.items()
                 for rec in ([d] if isinstance(d, dict) else d) for f in rec}
    return out + check_draft_counts(count_dump, draft, attempted)


def _screen(draft: dict[str, Any], conv: list[dict[str, Any]], registry,
            blocked: set[tuple] = frozenset()) -> tuple[list, list]:
    """Keep only A) conversions whose target is a real value that passes its field rule.
    Rejected ones (e.g. "__delete__", a value not allowed under the current guards, or a pair the user set
    to -1 in LLMfeedback.json) are never applied."""
    keep, rejected = [], []
    for c in conv:
        to = c.get("to")
        if to in (None, "") or str(to).startswith("__") or c.get("field") == "__delete__":
            rejected.append({**c, "rejected": "not a value (deletions belong in count_decisions)"})
            continue
        if (c.get("table"), c.get("field"), feedback.norm(c.get("from")), str(to)) in blocked:
            rejected.append({**c, "rejected": "forbidden by the user (weight -1)"})
            continue
        fixed, bad = _apply(draft, keep + [c])
        cell = (c.get("table"), c.get("record"), c.get("field"))
        if bad or any((v["table"], v["record"], v["field"]) == cell
                      for v in _validate(fixed, registry, None) if v["kind"] == "field"):
            rejected.append({**c, "rejected": "target value violates its rule"})
            continue
        keep.append(c)
    return keep, rejected


def _apply(draft: dict[str, Any], changes: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """Apply A+B to a copy. Conflict = same cell given two different values, or an invalid target cell."""
    d, seen, conflicts, deletes = copy.deepcopy(draft), {}, [], {}
    for c in changes:
        t, r, f, to = c.get("table"), c.get("record"), c.get("field"), c.get("to")
        if t not in d:
            conflicts.append(f"unknown table {t}")
            continue
        if f == "__delete__":
            deletes.setdefault(t, set()).add(r)
            continue
        cell = (t, r, f)
        if cell in seen and seen[cell] != to:
            conflicts.append(f"{t}[{r}].{f}: {seen[cell]!r} vs {to!r}")
            continue
        seen[cell] = to
        try:
            rec = d[t] if r is None else d[t][int(r)]
        except (IndexError, ValueError, TypeError, KeyError):
            conflicts.append(f"bad record {t}[{r}]")
            continue
        if f not in rec:
            conflicts.append(f"{t}[{r}].{f} was not populated")
            continue
        rec[f] = to
    for t, idxs in deletes.items():
        if isinstance(d[t], list):
            if d[t] and len({i for i in idxs if isinstance(i, int) and 0 <= i < len(d[t])}) >= len(d[t]):
                conflicts.append(f"would delete every {t} record - at least one must stay")
                continue
            d[t] = [rec for i, rec in enumerate(d[t]) if i not in idxs]
    return d, conflicts


# --------------------------------------------------------------------------- driver
LOG_DIR = HERE / "logs"


def _log(session: dict[str, Any]) -> None:
    """One file per LLM call: units sent (masked), feedback, raw reply, parsed reply or error."""
    LOG_DIR.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = LOG_DIR / f"session_{session['run_id']}_{ts}_r{session['round']}.json"
    path.write_text(json.dumps(session, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


# --------------------------------------------------------------------------- context from the reviewer + tools
def _tools_lib():
    root = str(HERE.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from Tools import programs, steps, toolkit
    from Tools.OprCodes import registry as codes_reg
    from Tools.OprDate import registry as date_reg
    from Tools.OprDS import data, registry as ds_reg
    return programs, steps, toolkit, data, ds_reg.AGENT2_TOOLS + ds_reg.AGENT2_KEY_TOOLS + date_reg.TOOLS + codes_reg.TOOLS


UNIT_TOOLS = {"get_value", "get_values", "count_values", "delete_records"}  # read ONE unit: the app binds it by key


def _full(unit: dict[str, Any], work: dict[str, Any], rec_tag: str) -> dict[str, Any]:
    """The unit's FULL draft (masked fields too) with the working copy's changes and deletions applied."""
    full = copy.deepcopy(unit["draft"])
    for t, w in work.items():
        if isinstance(w, dict):
            full[t].update({k: v for k, v in w.items() if k != rec_tag})
        elif isinstance(w, list) and isinstance(full.get(t), list):
            full[t] = [{**full[t][r[rec_tag]], **{k: v for k, v in r.items() if k != rec_tag}} for r in w]
    return full


def _agent2_tools(units, cfg: Settings, registry=None, count_dump=None):
    """(schemas, run_tool, deletes per unit_id, updates per unit_id). Every unit of the batch is bound by its KEY
    (the working copies are the SAME withheld drafts the prompt would show: masked fields never leave).
    One-unit tools (get_value, count_values, delete_records ...) get a required `key`; get_units / get_parent /
    get_child / update_record take the key themselves; date / code tools need no unit."""
    _, _, toolkit, data, fns = _tools_lib()
    drafts, uid_of, by_key = {}, {}, {}
    for u in units:
        k = str(u.get("key") or u["unit_id"])
        drafts[k] = unit_payload([u], cfg)[str(u["unit_id"])]["draft"]
        uid_of[k], by_key[k] = str(u["unit_id"]), u
        for t, recs in drafts[k].items():  # remember each related record's number (deletes shift lists)
            if isinstance(recs, list):
                for i, r in enumerate(recs):
                    r[data.REC] = i

    def validate(key: str) -> list[dict[str, Any]]:  # Agent1's checks on the unit as changed so far
        if registry is None:
            return []
        return _validate(_full(by_key[key], drafts[key], data.REC), registry, count_dump, by_key[key]["draft"])

    schemas = []
    for f in fns:
        sc = toolkit.schema(f)
        if f.__name__ in UNIT_TOOLS:
            params = sc["function"]["parameters"]
            params["properties"] = {"key": {"type": "string", "description": "The unit's key."}, **params["properties"]}
            params["required"] = ["key", *params["required"]]
        schemas.append(sc)
    deletes: dict[str, list[dict[str, Any]]] = {}
    updates: dict[str, list[dict[str, Any]]] = {}
    locked = set(cfg.mask_fields)
    fixable = {k: _fixable(by_key[k]["violations"]) for k in by_key}

    def allow(key: str, table: str, record, field: str) -> str | None:  # update_record: reported violations only
        cells, counted = fixable[key]
        if (table, record, field) in cells or (table, field) in counted:
            return None
        return (f"{table}.{field} has no reported violation in this unit - update_record only fixes A) field "
                "violations and B) broken counts; put a real-world inconsistency in suggestions (C), a human "
                "corrects it in the UI")

    def run_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Each call is its own LangSmith tool run (name, arguments, result) inside the agent2_review trace."""
        with tracing.span(name, "tool", {k: v for k, v in args.items()}) as rt:
            out = _run_tool(name, args)
            tracing.set_outputs(rt, out)
        return out

    def _run_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        with data.bind_units(drafts, locked, validate, allow), data.collect_deletes() as dels,                 data.collect_updates() as ups:
            if name in UNIT_TOOLS:
                key = str(args.pop("key", args.pop("unit_id", "")))
                if key not in drafts:
                    return {"error": f"unknown key {key!r}; keys: {sorted(drafts)}"}
                with data.bind(drafts[key]):
                    out = toolkit.call(fns, name, args)
                deletes.setdefault(uid_of[key], []).extend(dels)
            else:
                out = toolkit.call(fns, name, args)
            for up in ups:
                updates.setdefault(uid_of[up["key"]], []).append(up)
        return out
    return schemas, run_tool, deletes, updates


def _rekey(answers: dict[str, Any], keys: dict[str, str]) -> dict[str, Any]:
    """Agent2 may key its answer by the unit KEY (as the tools address units) instead of the unit_id: map it back,
    merging with an entry it also gave under the unit_id. Fields written as Table.Field are reduced to Field."""
    uid_of = {k: uid for uid, k in keys.items() if k}
    out: dict[str, Any] = {}
    for name, a in (answers or {}).items():
        uid = str(name) if str(name) in keys else uid_of.get(str(name), str(name))
        if not isinstance(a, dict):
            continue
        dst = out.setdefault(uid, {})
        for kind, items in a.items():
            for c in items or [] if isinstance(items, list) else []:
                t, f = c.get("table"), c.get("field")
                if t and isinstance(f, str) and f.startswith(f"{t}."):
                    c["field"] = f[len(t) + 1:]
            dst.setdefault(kind, []).extend(items or [] if isinstance(items, list) else [])
    return out


def _fixable(violations: list[dict[str, Any]]) -> tuple[set[tuple], set[tuple]]:
    """(field-violation cells (table, record, field), counted fields (table, field) of broken counts)."""
    cells = {(v.get("table"), v.get("record"), v.get("field")) for v in violations if v.get("kind", "field") == "field"}
    counted = {(v.get("table"), v.get("field")) for v in violations if v.get("kind") == "count"}
    return cells, counted


def _merge_updates(answers: dict[str, Any], updates: dict[str, list[dict[str, Any]]],
                   violations: dict[str, list[dict[str, Any]]]) -> None:
    """update_record changes -> that unit's decisions: A) conversion when the cell had a field-rule violation,
    B) count decision when it is the counted field of a broken count; anything else is dropped (never applied -
    the tool already refuses it). Agent2's OWN decision on the same cell wins; repeated updates of a cell keep
    the first 'from' and the last 'to'."""
    for uid, ups in updates.items():
        a = answers.setdefault(uid, {})
        own = {(c.get("table"), c.get("record"), c.get("field"))
               for kind in ("conversions", "count_decisions") for c in a.get(kind) or []}
        bad, counted = _fixable(violations.get(uid, []))
        cells: dict[tuple, dict[str, Any]] = {}
        for up in ups:
            cell = (up["table"], up["record"], up["field"])
            cells[cell] = {**up, "from": cells[cell]["from"]} if cell in cells else dict(up)
        for cell, up in cells.items():
            if cell in own or str(up["from"]) == str(up["to"]) or (cell not in bad and cell[::2] not in counted):
                continue
            d = {"table": up["table"], "record": up["record"], "field": up["field"], "from": up["from"],
                 "to": up["to"], "reason": "update_record"}
            a.setdefault("conversions" if cell in bad else "count_decisions", []).append(d)


def _context(cfg: Settings) -> tuple[list[dict[str, Any]], bool]:
    """(context entries for Agent2, tools on?). Count-based entries only when the model can call tools."""
    try:
        programs = _tools_lib()[0]
    except ImportError:
        return [], False
    supported = tool_support(cfg).get("supported") is True
    items = programs.contexts(include_count_based=supported)
    return items, supported  # tools on whenever the Setup check passed (also without context entries)


def _context_text(items: list[dict[str, Any]], how: str) -> str:
    if not items:
        return ""
    lines = [f"- {c['id']}: {c.get('rule') or ''}" + (f" - {c['context']}" if c.get("context") else "")
             + (f" [program: {dumps(c['check'])}]" if c.get("check") is not None else "") for c in items]
    return prompts.CONTEXT.format(items="\n".join(lines), how=how)


def _facts(items: list[dict[str, Any]], units) -> str:
    """No tools: the app runs each context check itself, per unit."""
    _, steps, _, _, _ = _tools_lib()
    out = []
    for u in units:
        for c in items:
            if c.get("check") is None:
                continue
            r = steps.run_program({"id": c["id"], "check": c["check"]}, u["draft"])
            state = "ok" if r["ok"] else "BROKEN" if r["ok"] is False else f"not evaluable ({r.get('error')})"
            out.append(f"unit {u['unit_id']}: {c['id']} {state}")
    return "\n".join(out) or "(no rule with a check)"


def _normalize_deletes(answers: dict[str, Any]) -> None:
    """A count decision with "to": "__delete__" on a field means: delete that record. Rewrite it to the
    "field": "__delete__" form (so it merges with delete_records proposals and never becomes a value), one per record."""
    for a in answers.values():
        cds = (a or {}).get("count_decisions") if isinstance(a, dict) else None
        if not cds:
            continue
        out, seen = [], set()
        for c in cds:
            if c.get("to") == "__delete__" or c.get("field") == "__delete__":
                key = (c.get("table"), c.get("record"))
                if key in seen:
                    continue
                seen.add(key)
                c = {**c, "field": "__delete__", "from": None, "to": None}
            out.append(c)
        a["count_decisions"] = out


def _merge_deletes(answers: dict[str, Any], deletes: dict[str, list[dict[str, Any]]]) -> None:
    """delete_records proposals -> that unit's count_decisions ('__delete__'), screened like any other.
    Agent2's OWN delete decisions win: a proposal is added only for a table where it gave none itself
    (a broad 'where' can match more records than Agent2 meant to drop)."""
    for uid, props in deletes.items():
        if not props:
            continue
        cds = answers.setdefault(uid, {}).setdefault("count_decisions", [])
        have = {(c.get("table"), c.get("record")) for c in cds if c.get("field") == "__delete__"}
        decided = {t for t, _ in have}
        for p in props:
            if p["table"] in decided:
                continue
            for i in p["records"]:
                if (p["table"], i) not in have:
                    cds.append({"table": p["table"], "record": i, "field": "__delete__", "from": None, "to": None,
                                "reason": f"delete_records where {dumps(p['where'])}"})
                    have.add((p["table"], i))


def _call(units, ctx: dict[str, str], cfg: Settings, feedback: str, show: bool,
          meta: dict[str, Any]) -> dict[str, Any]:
    payload = unit_payload(units, cfg)
    items, tools_on = ctx.get("_context_items") or [], bool(ctx.get("_tools"))
    how = "" if tools_on or not items else prompts.CONTEXT_FACTS.format(facts=_facts(items, units))
    fmt = {k: v for k, v in ctx.items() if not k.startswith("_")}
    slim = tools_on and not cfg.tools_send_drafts  # tools on: violations only, Agent2 reads the units with get_units
    shown = {str(u["unit_id"]): {"key": u.get("key"), "halted_before_level": u["halted_before_level"],
                                 "violations": u["violations"]} for u in units} if slim else payload

    def prompt(units_part: Any, note: str = "") -> str:
        return prompts.USER.format(units=note + dumps(units_part), feedback=feedback,
                                   today=datetime.now().date().isoformat(), context=_context_text(items, how), **fmt)
    tool_note = prompts.CONTEXT_TOOLS + "\n\n" if tools_on else ""  # how to use the tools (with or without context)
    user = prompt(shown, tool_note + (prompts.UNITS_BY_TOOL if slim else ""))
    if show:
        print("=== SYSTEM ===\n" + prompts.SYSTEM + "\n=== USER ===\n" + user)
        return {}
    session = {**meta, "model": cfg.hf_model, "started_at": datetime.now().isoformat(timespec="seconds"),
               "units_sent": payload, "prompt_units": "violations only (drafts via get_units)" if slim else "drafts",
               "feedback": feedback or None, "raw_reply": None, "parsed": None, "error": None,
               "context_rules": [c["id"] for c in items], "tools_offered": tools_on,
               "context_sent": _context_text(items, how) or None,  # exactly what Agent2 got from Setup
               "rules_sent": fmt.get("rules"), "count_rules_sent": fmt.get("count_rules")}  # for eval judges
    session["thread_id"] = f"agent2_{meta.get('run_id')}"  # one LangSmith thread per run
    keys = {str(u["unit_id"]): u.get("key") for u in units}
    # what Agent2 was given, in the trace itself (the Agent2 evals read it from LangSmith)
    rt_cm = tracing.trace("agent2_review", session["thread_id"],
                          {"units": keys, "violations": {k: u["violations"] for k, u in payload.items()},
                           "rules": fmt.get("rules"), "count_rules": fmt.get("count_rules"),
                           "context": _context_text(items, how) or None, "drafts_in_prompt": not slim},
                          agent="Agent2", run_id=meta.get("run_id"), round=meta.get("round"), tools=tools_on,
                          unit_keys=sorted(k for k in keys.values() if k))
    rt = rt_cm.__enter__()
    session["trace_id"] = tracing.run_id(rt)
    for uid in keys:  # the last Agent2 call that reviewed each unit
        ctx.setdefault("_traces", {})[uid] = session["trace_id"]
    try:
        deletes: dict[str, list] = {}
        updates: dict[str, list] = {}
        if tools_on:
            schemas, run_tool, deletes, updates = _agent2_tools(units, cfg, ctx.get("_registry"), ctx.get("_count_dump"))
            # no fallback: the Setup check (step 0) said the model calls tools; a failure is an error of this call
            session["raw_reply"], session["tool_calls"] = ask_tools(prompts.SYSTEM, user, cfg, schemas, run_tool,
                                                                    max_rounds=cfg.tool_max_rounds)
        else:
            session["raw_reply"] = ask(prompts.SYSTEM, user, cfg)
        session["parsed"] = parse_json(session["raw_reply"])
        answers = _rekey(session["parsed"].get("units", {}), keys)  # by unit_id, also when keyed by unit key
        _normalize_deletes(answers)
        _merge_deletes(answers, deletes)
        _merge_updates(answers, updates, {str(u["unit_id"]): u["violations"] for u in units})
        tracing.set_outputs(rt, {"units": answers, "tool_calls": len(session.get("tool_calls") or [])})
        return answers
    except Exception as e:
        session["error"] = f"{type(e).__name__}: {e}"
        raise
    finally:
        rt_cm.__exit__(None, None, None)
        session["finished_at"] = datetime.now().isoformat(timespec="seconds")
        if cfg.session_log:
            _log(session)


def review(run_path: Path | str, cfg: Settings | None = None, print_prompt: bool = False,
           unit_ids: list[int] | None = None, trigger: str = "run") -> Path | None:
    """unit_ids: review only these units (e.g. after a UI re-run); results merge into the existing review file."""
    from load_rules import load_rules  # DAGRegistry/load_rules.py
    cfg = cfg or load_settings()
    run_path = Path(run_path)
    run = json.loads(run_path.read_text(encoding="utf-8"))
    todo = [u for u in run["units"] if u["status"] == "needs_review"
            and (unit_ids is None or u["unit_id"] in unit_ids)]
    if not todo:
        return None
    registry = load_rules()
    count_dump = json.loads(cfg.count_dump.read_text(encoding="utf-8")) if cfg.count_dump.exists() else None
    blocked = feedback.blocked_values()
    ctx = {"rules": dumps(compact_rules(cfg, run.get("levels", []))), "count_rules": dumps(compact_counts(cfg)),
           "field_desc": cfg.field_desc.read_text(encoding="utf-8") if cfg.field_desc.exists() else "(none)",
           "blocked": "\n".join(f"{t}.{f}: {cur} -> {to}" for t, f, cur, to in sorted(blocked)) or "(none)"}
    ctx["_registry"], ctx["_count_dump"] = registry, count_dump  # update_record reports Agent1's checks
    ctx["_context_items"], ctx["_tools"] = _context(cfg)  # Setup -> Rule programs: 'Add context to Agent2' 

    results: dict[str, dict[str, Any]] = {}
    pending, retry_note = todo, ""  # not "feedback": that name is the imported module
    # with tools, fewer units per call keep each tool conversation short (every round resends all tool results)
    size = cfg.tool_batch_size if ctx.get("_tools") and cfg.tool_batch_size > 0 else 0
    prev: dict[str, Any] = {}
    for rnd in range(1, cfg.max_rounds + 1):
        answers: dict[str, Any] = {}
        for part in ([pending] if not size else [pending[i:i + size] for i in range(0, len(pending), size)]):
            ids = {str(u["unit_id"]) for u in part}
            note = prompts.FEEDBACK.format(remaining=dumps({k: v for k, v in prev.items() if k in ids})) if prev else ""
            answers.update(_call(part, ctx, cfg, note if size else retry_note, print_prompt,
                                 {"run_id": run["run_id"], "run_file": run_path.name, "trigger": trigger, "round": rnd,
                                  "batch": sorted(ids, key=int) if size else None,
                                  "attempts": {str(u["unit_id"]): u.get("attempts", 0) for u in part}}))
            if print_prompt:
                return None
        still, remaining = [], {}
        for u in pending:
            uid = str(u["unit_id"])
            a = answers.get(uid) or {}
            conv, cnt = a.get("conversions") or [], a.get("count_decisions") or []
            conv, rejected = _screen(u["draft"], conv, registry, blocked)
            fixed, conflicts = _apply(u["draft"], conv + cnt)
            left = _validate(fixed, registry, count_dump, u["draft"])
            results[uid] = {"unit_id": u["unit_id"], "key": u["key"], "rounds": rnd,
                            "thread_id": f"agent2_{run['run_id']}", "trace_id": (ctx.get("_traces") or {}).get(uid),
                            "attempts": u.get("attempts", 0), "trigger": trigger,
                            "conversions": conv, "count_decisions": cnt, "suggestions": a.get("suggestions") or [],
                            "rejected_conversions": rejected,
                            "conflicts": conflicts, "remaining_violations": left,
                            "status": "resolved" if not (left or conflicts) else "unresolved"}
            if left or conflicts:
                still.append(u)
                remaining[uid] = {"your_answer": a, "conflicts": conflicts, "still_failing": left,
                                  "rejected_conversions": rejected}
        if not still:
            break
        pending, retry_note, prev = still, prompts.FEEDBACK.format(remaining=dumps(remaining)), remaining
    for r in results.values():
        if r["status"] == "unresolved":
            r["status"] = "skipped_conflict"  # not resolved within max_rounds: left for manual review

    out = run_path.parent / f"llm_review_{run['run_id']}.json"
    merged: dict[str, Any] = {}
    if out.exists():  # keep earlier units' reviews; replace only the units reviewed now
        merged = {str(u["unit_id"]): u for u in json.loads(out.read_text(encoding="utf-8")).get("units", [])}
    merged.update({str(k): v for k, v in results.items()})
    live = {str(u["unit_id"]) for u in run["units"]}
    out.write_text(json.dumps({
        "run_id": run["run_id"], "run_file": run_path.name, "model": cfg.hf_model,
        "reviewed_at": datetime.now().isoformat(timespec="seconds"), "withheld_fields": list(cfg.mask_fields),
        "context_rules": [c["id"] for c in ctx.get("_context_items") or []], "tools": bool(ctx.get("_tools")),
        **({"warning": ctx["_warning"]} if ctx.get("_warning") else {}),
        "units": sorted((v for k, v in merged.items() if k in live), key=lambda v: v["unit_id"])},
        indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return out


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    opt = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
    cfg = load_settings()
    path = Path(args[0]) if args else max(cfg.runs_dir.glob("run_*.json"), key=lambda p: p.stat().st_mtime)
    ids = [int(x) for x in opt["units"].split(",")] if opt.get("units") else None
    out = review(path, cfg, print_prompt="--print-prompt" in sys.argv, unit_ids=ids,
                 trigger=opt.get("trigger", "run"))
    print(out or "nothing to review / prompt printed")


if __name__ == "__main__":
    main()
