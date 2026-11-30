"""Unit-level data tools: read values and count records of ONE unit (a parent record + its related tables).

The app binds a unit with `bind(draft)`; tools then take only names like "PolStakes.StakerCodes.Unique",
never the data itself. Fields are "Table.Field" (split at the first dot; field names may contain dots).
`where` is a LIST of filters, all combined with AND: a record must match EVERY filter, and every field in a
filter: [{"Gender": "F"}, {"StakerStatus": "active"}] = F and active.
A filter value may be a list ("any of"). A key may also be "Parent.Field" (the unit's parent record).
A single dict is accepted as a one-filter list. Values match ignoring case, spaces and punctuation.

Helpers below are COPIES of the weighted-pairs logic (DataGenerator/weights.py: holders, _parent_matches;
LLMEffects/feedback.py: norm) - kept separate on purpose, the originals are untouched.
Functions never raise on bad input - they return {"error": "..."}.
"""
from __future__ import annotations

import contextlib
import contextvars
import re
from typing import Any, Generator

_UNIT: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("unit", default=None)


# ---------------------------------------------------------------- copied helpers
def norm(v: Any) -> str:
    """Copy of LLMEffects/feedback.norm: case/space/punctuation-insensitive form ("Tamil Nadu" == "TamilNadu")."""
    return re.sub(r"[^0-9a-z]", "", str(v).lower())


def _parent_matches(draft: dict[str, Any], parent: str, field: str, wanted: list[Any]) -> bool:
    """Adapted copy of Weights._parent_matches: does the parent record's field hold one of `wanted`?"""
    row = draft.get(parent)
    return isinstance(row, dict) and norm(row.get(field)) in {norm(w) for w in wanted}


def _holders(recs: list[tuple[int | None, dict]], fld: str, value: Any) -> list[int | None]:
    """Adapted copy of the `holders` helper in Weights.adjust_counts: records whose fld equals value."""
    return [i for i, r in recs if norm(r.get(fld)) == norm(value)]


# ---------------------------------------------------------------- binding
@contextlib.contextmanager
def bind(draft: dict[str, Any]) -> Generator[None, None, None]:
    """Make `draft` (one unit: {parent: {...}, child: [{...}, ...]}) the unit the tools read."""
    tok = _UNIT.set(draft)
    try:
        yield
    finally:
        _UNIT.reset(tok)


def _draft() -> dict[str, Any]:
    d = _UNIT.get()
    if d is None:
        raise LookupError("no unit bound")
    return d


def parent_of(draft: dict[str, Any]) -> str:
    return next(t for t, d in draft.items() if isinstance(d, dict))


def split(field: str) -> tuple[str, str]:
    t, _, f = str(field).partition(".")
    if not t or not f:
        raise ValueError(f"field must be Table.Field, got {field!r}")
    return t, f


def records(draft: dict[str, Any], table: str) -> list[tuple[int | None, dict]]:
    """(record index or None for the parent, record)."""
    data = draft.get(table)
    if isinstance(data, dict):
        return [(None, data)]
    if isinstance(data, list):
        return list(enumerate(data))
    raise KeyError(f"unknown table {table!r}; tables: {sorted(draft)}")


def matching(draft: dict[str, Any], table: str, where: list[dict] | dict | None) -> list[tuple[int | None, dict]]:
    """Records of `table` that pass EVERY filter in `where` (AND; no filter: all records), in record order."""
    recs = records(draft, table)
    filters = [where] if isinstance(where, dict) else list(where or [])
    if not filters:
        return recs
    if not all(isinstance(f, dict) for f in filters):
        raise TypeError("where must be a list of {Field: value} filters")
    for flt in filters:
        recs = _filter(draft, table, recs, flt)
    return recs


def _filter(draft: dict[str, Any], table: str, recs: list[tuple[int | None, dict]],
            flt: dict) -> list[tuple[int | None, dict]]:
    """Records passing ONE filter: every field in it must match."""
    parent = parent_of(draft)
    for key, want in flt.items():
        wanted = want if isinstance(want, list) else [want]
        t, f = split(key) if "." in key and key.split(".", 1)[0] in draft else (table, key)
        if t == table:
            recs = [(i, r) for i, r in recs if norm(r.get(f)) in {norm(w) for w in wanted}]
        elif t == parent:
            if not _parent_matches(draft, parent, f, wanted):
                return []
        else:
            raise KeyError(f"where key {key!r}: only {table} fields or {parent} fields")
    return recs


def _safe(fn):
    def run(*a, **k):
        try:
            return fn(*a, **k)
        except (LookupError, ValueError, TypeError) as e:
            return {"error": str(e).strip("'\"")}
    run.__name__, run.__doc__, run.__wrapped__ = fn.__name__, fn.__doc__, fn
    run.__annotations__ = fn.__annotations__
    return run


# ---------------------------------------------------------------- tools
@_safe
def count_values(field: str, value: Any = None, where: list[dict] | None = None) -> dict:
    """Count records of the unit's table; with value, only those whose field equals it.

    Args:
        field: Table.Field, e.g. PolStakes.StakerCodes.Unique.
        value: Optional value to count; omit to count all records matching where.
        where: Optional list of filters [{Field: value or [values]}]; all must match (AND).
    """
    t, f = split(field)
    recs = matching(_draft(), t, where)
    n = len(recs) if value is None else len(_holders(recs, f, value))
    return {"count": n}


@_safe
def get_values(field: str, where: list[dict] | None = None) -> dict:
    """Get a field's values from every record matching where, with their record numbers.

    Args:
        field: Table.Field, e.g. PolStakes.StakerStatus.
        where: Optional list of filters [{Field: value or [values]}]; all must match (AND).
    """
    t, f = split(field)
    recs = matching(_draft(), t, where)
    return {"values": [r.get(f) for _, r in recs], "records": [i for i, _ in recs]}


@_safe
def get_value(field: str, where: list[dict] | None = None) -> dict:
    """Get one field value; where must match exactly one record (parent fields need no where).

    Args:
        field: Table.Field, e.g. PolMaster.EffectiveDate.
        where: List of filters [{Field: value or [values]}] that must select exactly one record.
    """
    n = count_values.__wrapped__(field, where=where)["count"]  # single-record check reuses count_values
    if n != 1:
        return {"error": f"{field}: where matches {n} records, need exactly 1 (use get_values)"}
    t, f = split(field)
    i, r = matching(_draft(), t, where)[0]
    return {"value": r.get(f), "record": i}


# ---------------------------------------------------------------- Agent2 only: proposed deletions
_DELETES: contextvars.ContextVar[list | None] = contextvars.ContextVar("deletes", default=None)
REC = "__record__"  # original record number, set by the caller on the working copy (Agent2)


@contextlib.contextmanager
def collect_deletes() -> Generator[list, None, None]:
    """Collect the delete_records proposals made inside this block (Agent2's tool loop reads them)."""
    sink: list = []
    tok = _DELETES.set(sink)
    try:
        yield sink
    finally:
        _DELETES.reset(tok)


@_safe
def delete_records(table: str, where: list[dict] | None = None) -> dict:
    """Delete related records that match where (key values and/or other fields); never the parent or all.

    Args:
        table: Related table, e.g. PolStakes (the parent table can never be deleted).
        where: List of filters [{Field: value or [values]}] that must all match; required.
    """
    draft = _draft()
    if table == parent_of(draft):
        return {"error": f"{table} is the parent record - deleting it would delete the unit"}
    if not where:
        return {"error": "where is required - say which records to delete"}
    recs = matching(draft, table, where)
    if not recs:
        return {"deleted": [], "table": table, "records_left": len(draft[table]), "note": "no record matches where"}
    if len(recs) >= len(draft[table]):
        return {"error": f"where matches every {table} record - at least one must stay; narrow where"}
    hit_ids = {id(r) for _, r in recs}
    numbers = [r.get(REC, i) for i, r in recs]  # record numbers as the unit was given (stable across deletes)
    draft[table][:] = [r for r in draft[table] if id(r) not in hit_ids]  # gone from the working copy
    sink = _DELETES.get()
    if sink is not None:
        sink.append({"table": table, "records": numbers, "where": where})
    out = {"deleted": numbers, "table": table, "records_left": len(draft[table]),
           "note": "removed from this unit's working copy (later counts see it); the run is updated after screening"}
    if len(numbers) > 1:
        out["warning"] = f"where matched {len(numbers)} records - all of them were removed"
    return out


# ---------------------------------------------------------------- Agent2 only: units addressed by key
# The app binds every unit of Agent2's batch by its key (bind_units); these tools take the key themselves, so one
# call can read several units. Child record numbers are the ORIGINAL seq# (REC), stable after a delete_records.
_UNITS: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("units", default=None)
_UPDATES: contextvars.ContextVar[list | None] = contextvars.ContextVar("updates", default=None)


@contextlib.contextmanager
def bind_units(drafts: dict[str, dict[str, Any]], locked: set[str] | frozenset = frozenset(),
               validate=None, allow=None) -> Generator[None, None, None]:
    """drafts: {key: working draft}. locked: 'Table.Field' that update_record may never change (masked fields).
    validate(key) -> the unit's violations after a change (Agent1's checks), shown by update_record.
    allow(key, table, record, field) -> None when that cell may be changed, else why not (only reported
    violations - A / B - may be fixed with update_record; C) suggestions are corrected by a human)."""
    tok = _UNITS.set({"drafts": drafts, "locked": set(locked), "validate": validate, "allow": allow})
    try:
        yield
    finally:
        _UNITS.reset(tok)


@contextlib.contextmanager
def collect_updates() -> Generator[list, None, None]:
    """Collect the update_record changes made inside this block (Agent2's tool loop reads them)."""
    sink: list = []
    tok = _UPDATES.set(sink)
    try:
        yield sink
    finally:
        _UPDATES.reset(tok)


def _bound() -> dict[str, Any]:
    b = _UNITS.get()
    if b is None:
        raise LookupError("no units bound")
    return b


def unit_draft(key: str) -> dict[str, Any]:
    drafts = _bound()["drafts"]
    if str(key) not in drafts:
        raise LookupError(f"unknown key {key!r}; keys: {sorted(drafts)}")
    return drafts[str(key)]


def _clean(rec: dict[str, Any]) -> dict[str, Any]:
    """Only FILLED fields (no internal record tag, no empty values), so Agent2 never reasons about blanks."""
    return {k: v for k, v in rec.items() if k != REC and v not in (None, "")}


def _view(draft: dict[str, Any]) -> dict[str, Any]:
    """A unit as Agent2 reads it: parent record + each child table as [{record: seq#, values}]."""
    return {t: _clean(d) if isinstance(d, dict) else
            [{"record": r.get(REC, i), "values": _clean(r)} for i, r in enumerate(d)] for t, d in draft.items()}


def _child(draft: dict[str, Any], table: str, record: int) -> dict[str, Any]:
    for i, r in enumerate(draft[table]):
        if r.get(REC, i) == record:
            return r
    raise LookupError(f"{table} has no record {record} (left: {[r.get(REC, i) for i, r in enumerate(draft[table])]})")


@_safe
def get_units(keys: list[str]) -> dict:
    """Get whole units (parent record + related records with their record numbers) for several keys at once.

    Args:
        keys: Unit keys, e.g. ["K3", "K7"]; pass every key you need in ONE call.
    """
    out, errors = {}, []
    for k in keys or []:
        try:
            out[str(k)] = _view(unit_draft(k))
        except LookupError as e:
            errors.append(str(e).strip("'\""))
    return {"units": out, **({"errors": errors} if errors else {})}


@_safe
def get_parent(key: str) -> dict:
    """Get the unit's parent record (all its fields).

    Args:
        key: Unit key, e.g. K3.
    """
    d = unit_draft(key)
    return {"table": parent_of(d), "record": None, "values": _clean(d[parent_of(d)])}


@_safe
def get_child(key: str, record: int | None = None, table: str | None = None) -> dict:
    """Get related records of a unit: one record (all fields) or, without record, all of them with their numbers.

    Args:
        key: Unit key, e.g. K3.
        record: Optional record number (as given, stable after deletes); omit for all records.
        table: Related table, e.g. PolStakes; optional when the unit has one related table.
    """
    d = unit_draft(key)
    kids = [t for t, v in d.items() if isinstance(v, list)]
    table = table or (kids[0] if len(kids) == 1 else None)
    if table not in kids:
        return {"error": f"name the related table: one of {kids}"}
    if record is None:
        return {"table": table, "records": _view(d)[table]}
    return {"table": table, "record": record, "values": _clean(_child(d, table, int(record)))}


@_safe
def update_record(field: str, key: str, value: Any, record: int | None = None) -> dict:
    """Fix a REPORTED violation: change one field of a unit's record in the working copy (A / B only).

    Args:
        field: Table.Field to change, e.g. PolStakes.StakerCodes.Unique.
        key: Unit key, e.g. K3.
        value: The new value.
        record: Related record number (as given); omit (null) for the parent record.
    """
    b, d = _bound(), unit_draft(key)
    t, f = split(field)
    if field in b["locked"]:
        return {"error": f"{field} is withheld - it cannot be changed"}
    if value == "__delete__":
        return {"error": "to delete a record use delete_records"}
    if t not in d:
        return {"error": f"unknown table {t!r}; tables: {sorted(d)}"}
    rec = d[t] if isinstance(d[t], dict) else _child(d, t, int(record) if record is not None else -1)
    if f not in rec:
        return {"error": f"{field} is not filled in this unit yet - only filled fields can be changed"}
    if str(rec[f]) == str(key):
        return {"error": f"{field} is the unit key - it cannot be changed"}
    num0 = None if isinstance(d[t], dict) else rec.get(REC, int(record))
    why = b.get("allow") and b["allow"](str(key), t, num0, f)
    if why:
        return {"error": why}
    old = rec[f]
    rec[f] = value
    num = None if isinstance(d[t], dict) else rec.get(REC, int(record))
    sink = _UPDATES.get()
    if sink is not None:
        sink.append({"key": str(key), "table": t, "record": num, "field": f, "from": old, "to": value})
    out = {"updated": field, "key": str(key), "record": num, "from": old, "to": value,
           "note": "changed in the working copy (later reads see it); the run is updated after screening"}
    if b["validate"]:
        out["violations_after"] = b["validate"](str(key))
    return out
