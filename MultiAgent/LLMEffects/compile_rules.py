"""One-time: ask the LLM to turn the data rules into JSON step programs (the app runs them, the LLM never does).

    python compile_rules.py                # call the LLM, merge the programs into DAGRegistry/rule_programs.json
    python compile_rules.py --print-prompt # show the prompt only, no LLM call
    python compile_rules.py --from-raw     # re-read the last saved reply (rule_programs.raw.txt), no LLM call
    python compile_rules.py --recheck ID --input recheck.json   # revise ONE program with the user's feedback

New programs arrive as drafts; a human approves / edits / rejects them in ReviewUI (Setup tab).
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # MultiAgent root, for Tools

import llm  # noqa: E402
from settings import load_settings  # noqa: E402
from Tools import fieldorder, programs, steps  # noqa: E402
from Tools.OprCodes import registry as codes_reg  # noqa: E402
from Tools.OprDate import registry as date_reg  # noqa: E402
from Tools.OprDS import registry as ds_reg  # noqa: E402

MAX_TOKENS = 8000  # programs are long JSON; the review default (2500) is too small

SYSTEM = """You translate data rules into JSON step programs. An app executes the programs; you never execute
anything and never see real data. Reply with ONE JSON object and nothing else."""

EXAMPLE = {
    "id": "effective-10-days-before-system",
    "rule": "EffectiveDate is 10 days before SystemDate",
    "fields": ["PolMaster.EffectiveDate", "PolMaster.SystemDate"],
    "check": {"op": "eq", "args": [
        {"fn": "date_difference", "args": {"date": {"get": "PolMaster.EffectiveDate"},
                                           "other": {"get": "PolMaster.SystemDate"}}}, 10]},
    "fix": {"set": "PolMaster.EffectiveDate",
            "to": {"fn": "date_difference", "args": {"date": {"get": "PolMaster.SystemDate"}, "days": -10}}},
}

REFERENCE = """## Program format
{format}

## Functions (the only ones allowed in "fn"; their JSON schemas)
{tools}

## Field descriptions (FieldDesc.MD)
{field_desc}

## Boundary rules already enforced by the app (allowed values / ranges per field) - DO NOT re-write these
{rules}

## Count rules (PolRefCount) - IN SCOPE: write entries for them and for what the field descriptions add on top
(roles, statuses or ages that depend on how many related records carry a value, which record to keep / remove
when a count is broken). Agent1 halts on a broken count; your entries tell how to check and repair it.
{counts}

## Field order (Nested dependencies)
Ln = level in the dependency graph (L0 = depends on nothing); the letter ranks a level by number of dependants
(A = most). A DERIVED field's value comes from other fields. "checked against" is a consistency check between
fields - it has no direction and does NOT make a child.
{order}

## Implied rules the user has approved so far (do not repeat them; they are matched by id)
{implied}

## Rules the user ruled out as duplicates or rejected - never write them again, in any wording
{ruled_out}
"""

RULES_OF_FORMAT = """- "check" evaluates to true when the unit is FINE.
- "fix" proposes the smallest change that makes the check true, or null when only a human can decide.
- "rule" quotes or paraphrases the source sentence; "fields" lists every Table.Field the program reads or sets.
- Field names are exactly as in the rules (Table.Field; field names may contain dots).
- "where" is a LIST of filters combined with AND: a record must match every filter and every field in it.
  For OR use separate count_values / get_values calls joined with {"op": "or"}.
- date_difference returns other minus date (days), or the date moved by days, or by a period such as a Term
  ("2Y", "6M", "10D"): e.g. ExpirationDate = date_difference(date: EffectiveDate, period: Term).
- Keep programs shallow: prefer the functions above over nested arithmetic; close every bracket.
- Where a fix may land (Nested dependencies): "set" only a field that the check reads, that is NOT derived and
  that has NO children in the field order. A field with no children (e.g. a status at L0) can be edited later
  and is the field to fix. Never set a derived field (fix its inputs, or leave it).
- If no field qualifies - or changing it could conflict with its children or other checks - "fix" is null
  (Agent 2 and the human handle it).
- Several "set" steps go in field order: lower level first, then rank (A before B).
- ONE program per relation - no duplicates. Before adding a program, check that no other program (yours or the
  user's) already covers the same fields and meaning; merge them instead. A weaker rule is implied by a stronger
  one and must not be written separately (e.g. "ExpirationDate after EffectiveDate" is implied by
  "ExpirationDate = EffectiveDate + Term"; "RPU needs an active staker" written twice in different words is
  one program).
- ONLY implied rules: never write a program for a relation the field rules or the dependency graph above
  already define (e.g. a field whose allowed values depend on another field) - those are enforced already.
  Count rules are the exception: they ARE in scope (see Count rules).
- Each entry may carry "context": a short plain-English suggestion for Agent2 (the LLM reviewer) - how to check
  or repair the case, which tool to call (e.g. count_values, delete_records(table, where) to drop a surplus
  related record). Max 600 characters. The user may submit it to Agent2 instead of approving a fix.
- A field computed from others (e.g. a date = another date + a term) is a DERIVATION: add
  "derives": {"field": "T.F", "from": ["T.F", ...], "value": <ONE expression node, no "set">} to its program;
  its "check" may be left out (it is then field = value). Example value:
  {"fn": "date_difference", "args": {"date": {"get": "PolMaster.EffectiveDate"}, "period": {"get": "PolMaster.Term"}}}
- A relation FieldDesc states that cannot be checked as a program: {"kind": "dependency", "fields": [...],
  "rule": "..."} with no check and no fix."""

COMPILE_TASK = """## Task
Write programs for the cross-field and cross-table checks stated or clearly implied in the field descriptions
that the rules above do not already enforce (e.g. a status that requires or forbids related records, dates
relative to other dates, at least one record with some value).
{rules_of_format}
- Short kebab-case ids, unique.

Example program:
{example}

Reply: {{"programs": [ ... ]}}"""

RECHECK_TASK = """## The program to revise
{program}

## Earlier review rounds with the user (oldest first)
{history}

## The user's feedback now
{feedback}

## Test samples on real units (pass / fail / error, proposed changes, step trace, values the program reads)
{samples}

## Task
Revise this ONE program so it does what the user's feedback says (and keeps what earlier rounds settled).
{rules_of_format}
- Keep "id" exactly "{pid}".

Reply: {{"program": {{"id": "{pid}", "rule": ..., "fields": [...], "check": ..., "fix": ..., "derives"?: ..., "kind"?: ...}},
        "explanation": "one or two sentences: what you changed and why"}}"""


def _compact(x) -> str:
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False, default=str)


def reference(cfg) -> str:
    fmt = (steps.__doc__ or "").split("A program is JSON - never eval'd:", 1)[-1].strip()
    tools = ds_reg.schemas() + date_reg.schemas() + codes_reg.schemas()
    reg = json.loads(cfg.registry_dump.read_text(encoding="utf-8"))
    counts = json.loads(cfg.count_dump.read_text(encoding="utf-8"))
    progs = programs.load().get("programs", [])
    done = [{k: p.get(k) for k in ("id", "rule", "fields", "derives", "kind") if p.get(k) is not None}
            for p in progs if p.get("status") == "approved" and not programs.covered(p, reg)]
    out = [{"id": p.get("id"), "rule": p.get("rule"), "status": p.get("status")}
           for p in progs if p.get("status") in ("duplicate", "rejected")]
    return REFERENCE.format(format=fmt, tools=_compact([t["function"] for t in tools]),
                            field_desc=cfg.field_desc.read_text(encoding="utf-8"),
                            rules=_compact(reg.get("rules", {})), counts=_compact(counts.get("rules", counts)),
                            order=fieldorder.text(fieldorder.field_order(reg, programs.relations(progs, reg))),
                            implied=_compact(done) if done else "(none approved yet)",
                            ruled_out=_compact(out) if out else "(none)")


def build_prompt(cfg) -> str:
    return reference(cfg) + "\n" + COMPILE_TASK.format(rules_of_format=RULES_OF_FORMAT,
                                                        example=json.dumps(EXAMPLE, indent=1))


def recheck_prompt(cfg, prog: dict, feedback: str, samples: list) -> str:
    rounds = [{k: h.get(k) for k in ("feedback", "explanation", "outcome", "before", "after")}
              for h in prog.get("history", [])]
    return reference(cfg) + "\n" + RECHECK_TASK.format(
        program=json.dumps({k: prog.get(k) for k in ("id",) + programs.CORE}, indent=1, ensure_ascii=False),
        history=json.dumps(rounds, indent=1, ensure_ascii=False, default=str) if rounds else "(none - first round)",
        feedback=feedback.strip() or "(no text - improve it using the samples)",
        samples=json.dumps(samples, indent=1, ensure_ascii=False, default=str) if samples else "(none)",
        rules_of_format=RULES_OF_FORMAT, pid=prog["id"])


def parse_revision(answer: str) -> tuple[dict | None, str]:
    """(revised program or None, explanation) from a Recheck reply."""
    try:
        obj = llm.parse_json(answer)
    except ValueError:
        good, _ = salvage(answer)
        return (good[0] if good else None), ""
    prog = obj.get("program") if isinstance(obj.get("program"), dict) else (obj if "check" in obj else None)
    return prog, str(obj.get("explanation") or "")


def recheck(pid: str, input_path: Path, cfg=None) -> int:
    """One Recheck round: send the program + feedback (+ history, samples) to the LLM, store its proposal."""
    cfg = cfg or load_settings()
    job = json.loads(Path(input_path).read_text(encoding="utf-8"))
    prog = programs.get(pid)
    user = recheck_prompt(cfg, prog, job.get("feedback", ""), job.get("samples", []))
    print(f"recheck {pid}: prompt {len(user)} chars ({len(prog.get('history', []))} earlier round(s), "
          f"{len(job.get('samples', []))} sample(s)); asking {cfg.hf_model} ...", flush=True)
    cfg = dataclasses.replace(cfg, hf_max_new_tokens=max(cfg.hf_max_new_tokens, MAX_TOKENS))
    answer = llm.ask(SYSTEM, user, cfg)
    programs.path().with_suffix(".recheck.raw.txt").write_text(answer, encoding="utf-8")
    rev, why = parse_revision(answer)
    if not rev:
        print("the LLM reply had no readable program; nothing changed (raw reply in rule_programs.recheck.raw.txt)")
        return 1
    p = programs.set_proposal(pid, rev, job.get("feedback", ""), job.get("samples", []), why)
    errs = p["proposal"]["errors"]
    print(f"proposal stored for {pid}: {why or '(no explanation)'}" + (f"; validation problems: {errs}" if errs else ""))
    return 0


def salvage(text: str) -> tuple[list[dict], list[str]]:
    """Programs from a reply that is not valid JSON as a whole: each {"id": ...} object is parsed on its own.
    -> (programs that parse, ids/positions of the ones that don't). Salvaged ones are marked for review."""
    dec, good, bad, pos = json.JSONDecoder(), [], [], 0
    while (i := text.find('{"id"', pos)) >= 0:
        try:
            obj, end = dec.raw_decode(text, i)
            if isinstance(obj, dict) and obj.get("id") and "check" in obj:
                good.append({**obj, "note": "salvaged from an invalid LLM reply - check it closely"})
                pos = end
                continue
            bad.append(str(obj.get("id") if isinstance(obj, dict) else f"char {i}"))
        except json.JSONDecodeError:
            bad.append(f"char {i}")
        pos = i + 1
    return good, bad


def salvage_implied(text: str) -> dict | None:
    """The "implied" object from a reply that is not valid JSON as a whole (it usually comes last, intact)."""
    i = text.rfind('"implied"')
    j = text.find("{", i) if i >= 0 else -1
    if j < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(text, j)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def implied_of(answer: str) -> dict | None:
    try:
        return llm.parse_json(answer).get("implied")
    except (ValueError, AttributeError):
        return salvage_implied(answer)


def parse_reply(answer: str) -> tuple[list[dict], list[str]]:
    try:
        return [p for p in llm.parse_json(answer).get("programs", []) if isinstance(p, dict)], []
    except (ValueError, AttributeError):
        return salvage(answer)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--print-prompt", action="store_true")
    ap.add_argument("--from-raw", action="store_true", help="use the saved raw reply instead of calling the LLM")
    ap.add_argument("--recheck", metavar="ID", help="revise one program with the feedback in --input")
    ap.add_argument("--input", type=Path, help="Recheck input: {feedback, samples}")
    args = ap.parse_args()
    if args.recheck:
        sys.exit(recheck(args.recheck, args.input))
    cfg = load_settings()
    user = build_prompt(cfg)
    if args.print_prompt:
        print(SYSTEM + "\n\n" + user)
        return
    raw = programs.path().with_suffix(".raw.txt")
    if args.from_raw:
        answer = raw.read_text(encoding="utf-8")
        print(f"using saved reply {raw}")
    else:
        print(f"prompt: {len(user)} chars; asking {cfg.hf_model} ...", flush=True)
        cfg = dataclasses.replace(cfg, hf_max_new_tokens=max(cfg.hf_max_new_tokens, MAX_TOKENS))
        answer = llm.ask(SYSTEM, user, cfg)
        raw.write_text(answer, encoding="utf-8")  # always kept, for --from-raw
    progs, broken = parse_reply(answer)
    if broken:
        print(f"reply was not valid JSON as a whole; salvaged {len(progs)} program(s), could not parse: {', '.join(broken)}")
    if not progs:
        print(f"no program could be read; raw reply in {raw}")
        sys.exit(1)
    old_links = implied_of(answer)  # replies in the former shape ({"implied": ...}) still count
    if old_links:
        progs += programs.links_as_entries(old_links)
    stats = programs.merge_compiled(progs)
    view = programs.view()["programs"]
    bad = sum(1 for p in view if p["errors"])
    warn = sum(1 for p in view if p.get("warnings"))
    print(f"{len(progs)} programs from the LLM: {stats}; {bad} with validation errors, {warn} with field-order "
          f"warnings; {stats['skipped_covered']} skipped (already enforced by the rules) -> {programs.path()}")


if __name__ == "__main__":
    main()
