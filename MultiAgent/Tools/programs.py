"""Rule programs store (DAGRegistry/rule_programs.json): load / save / merge compiled drafts / test on a run.

One record per IMPLIED rule (a relation the registry dump does not already define):
  * a program  - check (+ fix): also a consistency check between the fields it reads;
  * "derives": {field, from, value?} - the field is computed from `from` (child of them in the Field order);
    Agent1 computes it with the `value` formula; its check defaults to field = value;
  * "kind": "dependency" - no check / fix: only declares the relation (shapes the Field order, never runs).
Approved entries drive the Field order. Entries the dump already covers are flagged `covered` (hidden in the
UI, never run, dropped at compile time).

Status per program: draft (just compiled) | approved (the app may run it) | rejected.
Each program records the dump version it was compiled against; when registry_dump.json / count_dump.json
change, older programs are reported as stale ("needs review"). Env RULE_PROGRAMS_PATH overrides the file (tests).
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from . import fieldorder, steps

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_DUMP = ROOT / "DAGRegistry" / "registry_dump.json"
COUNT_DUMP = ROOT / "DAGRegistry" / "count_dump.json"
STATUSES = ("draft", "approved", "context", "rejected", "duplicate")
DECIDED = ("approved", "context", "rejected", "duplicate")  # a human's decision: kept when compiled again
COUNT_DUMP_PATH = COUNT_DUMP


def path() -> Path:
    return Path(os.environ.get("RULE_PROGRAMS_PATH") or ROOT / "DAGRegistry" / "rule_programs.json")


def dump_version() -> str:
    """'<registry_dump version>/<count_dump version>' - what the programs were compiled against."""
    def ver(p: Path) -> str:
        try:
            return str(json.loads(p.read_text(encoding="utf-8")).get("version", "?"))
        except (OSError, ValueError):
            return "none"
    return f"{ver(REGISTRY_DUMP)}/{ver(COUNT_DUMP)}"


def load() -> dict[str, Any]:
    p = path()
    if not p.exists():
        return {"programs": []}
    text = p.read_text(encoding="utf-8")
    if not text.strip():
        return {"programs": []}  # an empty file (e.g. created by hand, or an interrupted write) = nothing yet
    data = json.loads(text)
    if _migrate(data):
        _write(data)  # old 'implied' links folded into the programs - written back once
    return data


def checked(p: dict[str, Any], fields: set[str] | None = None,
            order: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """The program with its validation problems ('errors', block approval) and field-order 'warnings'
    (shown, do not block) refreshed; status forced to a known one."""
    p = {k: v for k, v in p.items() if k not in ("errors", "stale", "warnings", "covered")}
    p["status"] = p.get("status") if p.get("status") in STATUSES else "draft"
    p["errors"] = entry_errors(p, fields)
    p["warnings"] = order_warnings(p, order) if order is not None else []
    return p


def _sets(n: Any, out: list[str]) -> list[str]:
    """Fields a fix sets, in the order its steps run."""
    if isinstance(n, list):
        for x in n:
            _sets(x, out)
    elif isinstance(n, dict):
        if "set" in n and isinstance(n["set"], str):
            out.append(n["set"])
        for k, v in n.items():
            if k != "set":
                _sets(v, out)
    return out


def _reads(n: Any, out: set[str]) -> set[str]:
    if isinstance(n, list):
        for x in n:
            _reads(x, out)
    elif isinstance(n, dict):
        if isinstance(n.get("get"), str):
            out.add(n["get"])
        args = n.get("args")
        if isinstance(args, dict) and isinstance(args.get("field"), str):  # op args are a list
            out.add(args["field"])
        for v in n.values():
            _reads(v, out)
    return out


def order_warnings(p: dict[str, Any], order: dict[str, dict[str, Any]]) -> list[str]:
    """Nested dependencies: a fix should only change a field the check reads that is not derived and has no
    children, and several fixes should follow the field order (level, then rank)."""
    sets = _sets(p.get("fix"), [])
    reads = _reads(p.get("check"), set())
    out = []
    for f in dict.fromkeys(sets):
        why = fieldorder.fixable(order, f)
        if why:
            out.append(f"fix sets {why} - leave it to Agent2 / a human, or fix another field")
        if reads and f not in reads:
            out.append(f"fix sets {f}, which the check does not read")
    keys = [fieldorder.sort_key(order, f) for f in sets]
    if keys != sorted(keys):
        out.append("fix steps are not in field order (lower level first, then rank): "
                   + " -> ".join(f"{order.get(f, {}).get('label', '?')} {f}" for f in sets))
    return out


# --------------------------------------------------------------------------- implied relations = approved programs
def _dump() -> dict[str, Any]:
    try:
        return json.loads(REGISTRY_DUMP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _edges(dump: dict[str, Any]) -> set[frozenset]:
    """Field pairs the registry dump already relates (dependency_graph + depends_on)."""
    out = {frozenset((a, b)) for a, kids in dump.get("dependency_graph", {}).items() for b in kids}
    out |= {frozenset((f, d)) for f, r in dump.get("rules", {}).items() for d in r.get("depends_on", [])}
    return out


def _fields_of(p: dict[str, Any]) -> list[str]:
    """Declared fields + those the check reads and the fix sets + the derivation's fields."""
    fs = [f for f in (p.get("fields") or []) if isinstance(f, str) and "." in f]
    for f in sorted(_reads(p.get("check"), set())) + _sets(p.get("fix"), []):
        if "." in f and f not in fs:
            fs.append(f)
    d = p.get("derives") or {}
    for f in [d.get("field"), *(d.get("from") or [])]:
        if isinstance(f, str) and "." in f and f not in fs:
            fs.append(f)
    return fs


def _count_targets() -> set[str]:
    try:
        return {r["target"] for r in json.loads(COUNT_DUMP_PATH.read_text(encoding="utf-8")).get("rules", [])}
    except (OSError, ValueError, KeyError):
        return set()


def _uses_fn(n: Any, name: str) -> bool:
    if isinstance(n, list):
        return any(_uses_fn(x, name) for x in n)
    if isinstance(n, dict):
        return n.get("fn") == name or any(_uses_fn(v, name) for v in n.values())
    return False


def count_based(p: dict[str, Any]) -> bool:
    """A rule about HOW MANY related records carry a value (PolRefCount + what FieldDesc adds on top)."""
    if _uses_fn(p.get("check"), "count_values") or _uses_fn(p.get("fix"), "count_values"):
        return True
    return bool(set(_fields_of(p)) & _count_targets()) and "count" in str(p.get("rule", "")).lower()


def covered(p: dict[str, Any], dump: dict[str, Any] | None = None) -> str | None:
    """Why the registry dump already covers this entry (it is not an implied relation), or None.
    Count-based entries are never covered: PolRefCount relations belong in Rule programs."""
    dump = _dump() if dump is None else dump
    if count_based(p):
        return None
    edges = _edges(dump)
    d = p.get("derives") or {}
    if d.get("field"):
        if all(frozenset((d["field"], f)) in edges for f in d.get("from") or []):
            return f"{d['field']} already depends on {', '.join(d.get('from') or [])} in the rules"
        return None
    fs = _fields_of(p)
    if len(fs) < 2:
        return "reads a single field - not a relation between fields (boundary rules handle it)"
    pairs = [frozenset((a, b)) for i, a in enumerate(fs) for b in fs[i + 1:]]
    if all(x in edges for x in pairs):
        return "every field pair is already related in PolRef / registry_dump"
    return None


def derive_errors(p: dict[str, Any]) -> list[str]:
    d = p.get("derives")
    if d is None:
        return []
    if not isinstance(d, dict) or not isinstance(d.get("field"), str) or "." not in d["field"] or not d.get("from"):
        return ["derives needs {field: 'T.F', from: ['T.F', ...], value?}"]
    errs = [f"derives.from: {f!r} must be 'Table.Field'" for f in d["from"] if not (isinstance(f, str) and "." in f)]
    if d.get("value") is not None:
        errs += [f"derives.value: {e}" for e in steps.validate({"check": d["value"]}, _fields())]
    return errs


def entry_errors(p: dict[str, Any], fields: set[str] | None = None) -> list[str]:
    """Validation problems of any entry kind (program / derivation / dependency-only)."""
    errs = derive_errors(p)
    if p.get("status") == "context" and not str(p.get("context") or "").strip() and p.get("check") is None:
        errs.append("context for Agent2 needs a text (or a check program)")
    if len(str(p.get("context") or "")) > CONTEXT_MAX:
        errs.append(f"context is longer than {CONTEXT_MAX} characters - keep it short for Agent2")
    if p.get("check") is None and (p.get("kind") == "dependency" or p.get("derives")):
        if p.get("fix") is not None:
            errs.append("a dependency-only entry has no fix")
        if p.get("kind") == "dependency" and len(_fields_of(p)) < 2:
            errs.append("a dependency needs at least two fields")
        return errs
    return steps.validate(p, fields) + errs


def runnable(p: dict[str, Any]) -> dict[str, Any] | None:
    """The program the app executes for an entry: its own check, or field = value for a derivation; None for a
    dependency-only entry (nothing to run)."""
    if p.get("check") is not None:
        return p
    d = p.get("derives") or {}
    if d.get("value") is not None:
        return {**p, "check": {"op": "eq", "args": [{"get": d["field"]}, d["value"]]}, "fix": None}
    return None


def relations(progs: list[dict[str, Any]], dump: dict[str, Any] | None = None) -> dict[str, list[dict[str, Any]]]:
    """Approved, not-covered entries as Field-order input: derivations + checks (field pairs the dump lacks)."""
    dump = _dump() if dump is None else dump
    edges = _edges(dump)
    out: dict[str, list[dict[str, Any]]] = {"derived": [], "checks": []}
    for p in progs:
        if p.get("status") != "approved" or covered(p, dump) or entry_errors(p, _fields()):
            continue  # only valid approved entries shape the Field order
        d = p.get("derives") or {}
        if d.get("field"):
            out["derived"].append({"field": d["field"], "from": list(d["from"]), "value": d.get("value"),
                                   "status": "approved", "program": p.get("id")})
        fs = [f for f in _fields_of(p) if f != d.get("field")] if d.get("field") else _fields_of(p)
        new = [f for f in fs if any(frozenset((f, g)) not in edges for g in fs if g != f)]
        if len(new) >= 2:
            out["checks"].append({"fields": new, "status": "approved", "program": p.get("id")})
    return out


def order() -> dict[str, dict[str, Any]]:
    """Field order: registry dump + the APPROVED implied entries."""
    dump = _dump()
    return fieldorder.field_order(dump, relations(load().get("programs", []), dump)) if dump else {}


def links_as_entries(links: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Links in the former {"derived": [...], "checks": [...]} shape as dependency-only entries (drafts)."""
    out: list[dict[str, Any]] = []
    for link in (links or {}).get("derived", []) if isinstance(links, dict) else []:
        if isinstance(link, dict) and link.get("field") and link.get("from"):
            out.append({"id": f"derives-{str(link['field']).split('.', 1)[-1].lower()}", "kind": "dependency",
                        "rule": link.get("note") or f"{link['field']} derived from {', '.join(link['from'])}",
                        "derives": {"field": link["field"], "from": list(link["from"]),
                                    **({"value": link["value"]} if link.get("value") else {})},
                        "check": None, "fix": None})
    for link in (links or {}).get("checks", []) if isinstance(links, dict) else []:
        fs = list(link.get("fields") or []) if isinstance(link, dict) else []
        if len(fs) >= 2:
            out.append({"id": "check-" + "-".join(f.split(".", 1)[-1].lower().replace(".", "") for f in fs),
                        "kind": "dependency", "fields": fs, "rule": link.get("note") or f"{' and '.join(fs)} must agree",
                        "check": None, "fix": None})
    return out


def _migrate(data: dict[str, Any]) -> bool:
    """One time: the old separate 'implied' links become part of the programs (one record per rule)."""
    imp = data.pop("implied", None)
    if imp is None:
        return False
    progs = data.setdefault("programs", [])
    dump, ver = _dump(), dump_version()
    for link in imp.get("derived", []):
        if not (link.get("field") and link.get("from")):
            continue
        der = {"field": link["field"], "from": list(link["from"]), **({"value": link["value"]} if link.get("value") else {})}
        want = {link["field"], *link["from"]}
        hosts = [p for p in progs if set(_fields_of(p)) == want and not p.get("derives")]
        hosts.sort(key=lambda p: (bool(entry_errors(p, _fields())), p.get("status") == "rejected"))  # valid first
        host = hosts[0] if hosts else None
        if host is not None:
            host["derives"] = der
            if link.get("status") == "approved":
                host["status"] = "approved"
        else:
            progs.append({"id": f"derives-{link['field'].split('.', 1)[1].lower()}", "kind": "dependency",
                          "rule": link.get("note") or f"{link['field']} derived from {', '.join(link['from'])}",
                          "derives": der, "check": None, "fix": None, "status": link.get("status", "draft"),
                          "dump_version": ver})
    for link in imp.get("checks", []):
        fs = list(link.get("fields") or [])
        entry = {"kind": "dependency", "fields": fs}
        if len(fs) < 2 or covered(entry, dump):
            continue  # already in the rules
        if any(p.get("status") == "approved" and set(fs) <= set(_fields_of(p)) for p in progs):
            continue  # an approved program already relates them
        pid = "check-" + "-".join(f.split(".", 1)[1].lower().replace(".", "") for f in fs)
        if any(p.get("id") == pid for p in progs):
            continue
        progs.append({"id": pid, **entry, "rule": link.get("note") or f"{' and '.join(fs)} must agree",
                      "check": None, "fix": None, "status": link.get("status", "draft"), "dump_version": ver})
    return True


def _write(data: dict[str, Any]) -> None:
    """Write to a temp file, then replace: an interrupted write never leaves an empty / half file."""
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, target)


def _fields() -> set[str] | None:
    try:
        return steps.dump_fields(REGISTRY_DUMP)
    except (OSError, ValueError):
        return None


CONTEXT_MAX = 600


def contexts(include_count_based: bool = True) -> list[dict[str, Any]]:
    """Entries the human submitted as 'Add context to Agent2' (valid, not covered) - Agent2's prompt section."""
    out = []
    for p in view()["programs"]:
        if p["status"] != "context" or p["errors"] or p["covered"]:
            continue
        if not include_count_based and p.get("count_based"):
            continue
        out.append({k: p.get(k) for k in ("id", "rule", "fields", "context", "check") if p.get(k) is not None})
    return out


def approval_block(p: dict[str, Any]) -> str | None:
    """Why the human may not approve this entry yet (None = may approve). Approval needs
    1) a Recheck round with the LLM whose suggestion the human ACCEPTED, and
    2) something concrete: a fix, or a formula for the field it derives."""
    if not any(h.get("outcome") == "accepted" for h in p.get("history") or []):
        return "discuss it with the LLM first (Recheck) and accept its suggestion"
    if p.get("fix") is None and not (p.get("derives") or {}).get("value"):
        return "no concrete fix (or derivation formula) yet - ask for one in Recheck"
    return None


def _similar(progs: list[dict[str, Any]], dump: dict[str, Any]) -> dict[str, list[str]]:
    """Possible duplicates: open (draft / approved), not-covered entries relating the same set of fields."""
    groups: dict[frozenset, list[str]] = {}
    for p in progs:
        if p.get("status") in ("draft", "approved") and not covered(p, dump):
            groups.setdefault(frozenset(_fields_of(p)), []).append(p["id"])
    return {i: [j for j in ids if j != i] for ids in groups.values() if len(ids) > 1 for i in ids}


def view() -> dict[str, Any]:
    """For the UI: programs with errors and a stale flag, plus the current dump version."""
    data, cur, fields, fo, dump = load(), dump_version(), _fields(), order(), _dump()
    sim = _similar(data.get("programs", []), dump)
    progs = [{**checked(p, fields, fo), "stale": p.get("dump_version") != cur, "covered": covered(p, dump),
              "approve_block": approval_block(p), "similar": sim.get(p.get("id"), []), "count_based": count_based(p)}
             for p in data.get("programs", [])]
    return {"dump_version": cur, "compiled_at": data.get("compiled_at"), "programs": progs}


VIEW_ONLY = ("warnings", "covered", "approve_block", "similar", "count_based")


def save(programs: list[dict[str, Any]], compiled_at: str | None = None, gate: bool = False) -> dict[str, Any]:
    """Save the moderated list. An approved program with errors is put back to draft (never runs broken).
    gate=True (the UI's Save): a NEW approval also needs approval_block() to be None."""
    fields, ids = _fields(), set()
    before = {p.get("id"): p.get("status") for p in load().get("programs", [])}
    out = []
    for p in programs:
        p = {k: v for k, v in checked(p, fields).items() if k not in VIEW_ONLY}
        if not p.get("id") or p["id"] in ids:
            raise ValueError(f"every program needs a unique id (got {p.get('id')!r})")
        ids.add(p["id"])
        if p["status"] == "approved" and p["errors"]:
            p["status"] = "draft"
        if gate and p["status"] == "approved" and before.get(p["id"]) != "approved" and approval_block(p):
            p["status"] = "draft"
        out.append(p)
    old = load()  # keeps other top-level keys (implied links)
    _write({**old, "compiled_at": compiled_at or old.get("compiled_at"), "programs": out})
    return view()


def merge_compiled(new: list[dict[str, Any]]) -> dict[str, int]:
    """Add freshly compiled programs as drafts. Existing approved / rejected programs with the same id are
    kept as they are (a human decided on them); existing drafts are replaced."""
    cur, ver, dump = {p["id"]: p for p in load().get("programs", []) if p.get("id")}, dump_version(), _dump()
    stats = {"added": 0, "replaced": 0, "kept": 0, "skipped_covered": 0}
    for p in new:
        pid = str(p.get("id") or "").strip()
        if not pid:
            continue
        if covered(p, dump):
            stats["skipped_covered"] += 1  # the rules already enforce it
            continue
        old = cur.get(pid)
        if old and old.get("status") in DECIDED:
            stats["kept"] += 1
            continue
        stats["replaced" if old else "added"] += 1
        talk = {k: old[k] for k in ("history", "proposal") if old and k in old}  # the Recheck conversation stays
        cur[pid] = {**p, **talk, "id": pid, "status": "draft", "dump_version": ver}
    save(list(cur.values()), compiled_at=datetime.now().isoformat(timespec="seconds"))
    return stats


# --------------------------------------------------------------------------- Recheck (conversation with the LLM)
CORE = ("rule", "fields", "check", "fix", "derives", "kind", "context")  # a revision may change these


def get(pid: str) -> dict[str, Any]:
    p = next((x for x in load().get("programs", []) if x.get("id") == pid), None)
    if p is None:
        raise KeyError(f"no program {pid!r}")
    return p


def _replace(pid: str, fn) -> dict[str, Any]:
    progs = load().get("programs", [])
    for i, p in enumerate(progs):
        if p.get("id") == pid:
            progs[i] = fn(dict(p))
            save(progs)
            return get(pid)
    raise KeyError(f"no program {pid!r}")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def set_proposal(pid: str, program: dict[str, Any], feedback: str, samples: list[dict[str, Any]],
                 explanation: str = "") -> dict[str, Any]:
    """Store the LLM's revised program for the human to Accept / Discard (the program itself is unchanged)."""
    rev = {k: program.get(k) for k in CORE if k in program}
    errs = entry_errors(rev, _fields())

    def put(p):
        p["proposal"] = {"program": rev, "explanation": explanation, "feedback": feedback,
                         "samples": len(samples), "errors": errs, "at": _now()}
        return p
    return _replace(pid, put)


def _round(p: dict[str, Any], outcome: str) -> dict[str, Any]:
    prop = p["proposal"]
    return {"at": prop["at"], "feedback": prop["feedback"], "explanation": prop["explanation"],
            "samples": prop["samples"], "before": {k: p.get(k) for k in CORE}, "after": prop["program"],
            "outcome": outcome}


def accept(pid: str) -> dict[str, Any]:
    """Take the proposal: the program is replaced and goes back to DRAFT (approve it again after testing)."""
    def take(p):
        if not p.get("proposal"):
            raise ValueError(f"program {pid!r} has no proposal")
        p.setdefault("history", []).append(_round(p, "accepted"))
        p.update(p["proposal"]["program"])
        p.pop("proposal")
        p["status"], p["dump_version"] = "draft", dump_version()
        return p
    return _replace(pid, take)


def discard(pid: str) -> dict[str, Any]:
    """Drop the proposal; the feedback stays in the history (the next Recheck still sends it)."""
    def drop(p):
        if not p.get("proposal"):
            raise ValueError(f"program {pid!r} has no proposal")
        p.setdefault("history", []).append(_round(p, "discarded"))
        p.pop("proposal")
        return p
    return _replace(pid, drop)


def samples(program: dict[str, Any], run_path: Path | str, n: int = 5) -> list[dict[str, Any]]:
    """Up to n test results for the LLM - failures and errors first - with the values the program reads."""
    out = test_on_run(program, run_path)
    if out["errors"]:
        return [{"validation_errors": out["errors"]}]
    run = {u["unit_id"]: u for u in json.loads(Path(run_path).read_text(encoding="utf-8")).get("units", [])}
    order = {False: 0, None: 1, True: 2}
    picked = sorted(out["results"], key=lambda r: order[r["ok"]])[:n]
    fields = [f for f in (program.get("fields") or []) if isinstance(f, str) and "." in f]
    res = []
    for r in picked:
        draft = run[r["unit_id"]]["draft"]
        vals = {}
        for f in fields:
            t, fld = f.split(".", 1)
            d = draft.get(t)
            vals[f] = d.get(fld) if isinstance(d, dict) else [x.get(fld) for x in (d or [])]
        res.append({"unit": r["key"], "result": "pass" if r["ok"] else "fail" if r["ok"] is False else "error",
                    "error": r["error"], "proposed_changes": r["changes"], "trace": r["trace"], "values": vals})
    return res


def approved() -> list[dict[str, Any]]:
    """Approved, valid, current, not-covered entries (programs, derivations, dependencies)."""
    return [p for p in view()["programs"]
            if p["status"] == "approved" and not p["errors"] and not p["stale"] and not p["covered"]]


def approved_runnable() -> list[dict[str, Any]]:
    """What the programs step executes (dependency-only entries have nothing to run)."""
    return [r for r in (runnable(p) for p in approved()) if r is not None]


def test_on_run(program: dict[str, Any], run_path: Path | str) -> dict[str, Any]:
    """Dry-run one program on every unit of a run file (read-only)."""
    errs = entry_errors(program, _fields())
    if errs:
        return {"errors": errs, "results": [], "summary": {}}
    program = runnable(program)
    if program is None:
        return {"errors": ["a dependency-only entry has nothing to run - it only shapes the Field order"],
                "results": [], "summary": {}}
    run = json.loads(Path(run_path).read_text(encoding="utf-8"))
    results = []
    for u in run.get("units", []):
        r = steps.run_program(program, u["draft"])
        results.append({"unit_id": u["unit_id"], "key": u.get("key"), "status": u.get("status"),
                        "ok": r["ok"], "error": r.get("error"), "changes": r["changes"], "trace": r["trace"]})
    summary = {"pass": sum(r["ok"] is True for r in results), "fail": sum(r["ok"] is False for r in results),
               "error": sum(r["ok"] is None for r in results),
               "fixes": sum(len(r["changes"]) for r in results)}
    return {"errors": [], "results": results, "summary": summary}
