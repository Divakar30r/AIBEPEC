"""Nested dependencies: field order from the real registry_dump.json + implied links; field-order warnings."""
import json

import pytest

from Tools import fieldorder, programs

EXP_DERIVED = {"field": "PolMaster.ExpirationDate", "from": ["PolMaster.EffectiveDate", "PolMaster.Term"],
               "note": "EffectiveDate + Term", "status": "approved"}
CHECKS = [{"fields": ["PolMaster.PolicyStatus", "PolMaster.ExpirationDate"], "status": "approved"},
          {"fields": ["PolMaster.PolicyStatus", "PolStakes.StakerStatus"], "status": "approved"}]


@pytest.fixture(autouse=True)
def own_programs_file(monkeypatch, tmp_path):
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(tmp_path / "rule_programs.json"))


def test_levels_and_ranks_from_dump():
    o = fieldorder.field_order()
    assert [o[f]["label"] for f in ("PolMaster.PolicyType", "PolMaster.JurisdictionState", "PolMaster.SystemDate",
                                    "PolMaster.PolicyStatus", "PolStakes.Gender")] == ["L0-A", "L0-B", "L0-C", "L0-D", "L0-E"]
    assert o["PolMaster.PolicyType"]["dependants"] == 6
    assert o["PolStakes.StakerCodes.Unique"]["label"] == "L1-A"
    assert o["PolMaster.EffectiveDate"]["level"] == 1 and o["PolMaster.EffectiveDate"]["derived"]
    assert o["PolStakes.StakerCodes.Additional"]["label"] == "L2-A" and o["PolStakes.StakerAge"]["label"] == "L3-A"
    assert "PolMaster.ExpirationDate" not in o  # only FieldDesc knows it


def test_implied_links_only_when_approved():
    draft = {"derived": [{**EXP_DERIVED, "status": "draft"}], "checks": []}
    assert "PolMaster.ExpirationDate" not in fieldorder.field_order(implied=draft)
    o = fieldorder.field_order(implied={"derived": [EXP_DERIVED], "checks": CHECKS})
    exp = o["PolMaster.ExpirationDate"]
    assert exp["level"] == 2 and exp["derived"] and exp["derived_from"] == ["PolMaster.EffectiveDate", "PolMaster.Term"]
    st = o["PolMaster.PolicyStatus"]
    assert st["level"] == 0 and st["children"] == [] and set(st["checks"]) == {"PolMaster.ExpirationDate", "PolStakes.StakerStatus"}
    assert fieldorder.fixable(o, "PolMaster.PolicyStatus") is None  # a check is not a child
    assert "derived" in fieldorder.fixable(o, "PolMaster.ExpirationDate")
    assert "dependant" in fieldorder.fixable(o, "PolMaster.PolicyType")
    assert "L2-B PolMaster.ExpirationDate" in fieldorder.text(o) and "DERIVED" in fieldorder.text(o)


CHECK = {"op": "or", "args": [{"op": "ne", "args": [{"get": "PolMaster.PolicyStatus"}, "Expired"]},
                              {"op": "eq", "args": [{"fn": "date_status", "args": {"date": {"get": "PolMaster.ExpirationDate"}}}, "past"]}]}


def warn(fix):
    o = fieldorder.field_order(implied={"derived": [EXP_DERIVED], "checks": CHECKS})
    return " | ".join(programs.order_warnings({"check": CHECK, "fix": fix}, o))


def test_order_warnings():
    assert warn({"set": "PolMaster.PolicyStatus", "to": "Active"}) == ""
    assert "derived from PolMaster.EffectiveDate" in warn({"set": "PolMaster.ExpirationDate", "to": "2030-01-01"})
    assert "7 dependant(s)" in warn({"set": "PolMaster.PolicyType", "to": "CI"})
    assert "does not read" in warn({"set": "PolStakes.Gender", "to": "M"})
    w = warn({"do": [{"set": "PolStakes.StakerAge", "to": 30}, {"set": "PolMaster.PolicyStatus", "to": "Active"}]})
    assert "not in field order" in w


FORMULA = {"fn": "date_difference", "args": {"date": {"get": "PolMaster.EffectiveDate"}, "period": {"get": "PolMaster.Term"}}}
DUMP = programs._dump()
IMPLIED = ["PolMaster.PolicyStatus", "PolStakes.StakerStatus"]


@pytest.mark.parametrize("fields, is_covered", [
    (["PolMaster.JurisdictionState", "PolMaster.Language"], True),       # explicit dependency in the dump
    (["PolStakes.StakerAge", "PolStakes.StakerCodes.Unique"], True),
    (["PolMaster.SystemDate", "PolMaster.EffectiveDate"], True),
    (["PolMaster.SumInsured"], True),                                    # one field: not a relation
    (IMPLIED, False),                                                    # FieldDesc only
    (["PolMaster.PolicyStatus", "PolMaster.ExpirationDate"], False),
])
def test_covered_detection(fields, is_covered):
    assert bool(programs.covered({"fields": fields, "check": True}, DUMP)) is is_covered


def test_covered_uses_fields_read_by_the_check():
    p = {"check": {"op": "eq", "args": [{"get": "PolMaster.Language"}, {"get": "PolMaster.JurisdictionState"}]}}
    assert programs.covered(p, DUMP)
    assert programs.covered({"derives": {"field": "PolMaster.EffectiveDate", "from": ["PolMaster.SystemDate"]}}, DUMP)
    assert not programs.covered({"derives": EXP_DERIVED}, DUMP)


def test_approved_entries_drive_the_field_order():
    der = {"id": "exp", "kind": "dependency", "check": None, "fix": None,
           "derives": {k: EXP_DERIVED[k] for k in ("field", "from")}}
    dep = {"id": "status-staker", "kind": "dependency", "fields": IMPLIED, "check": None, "fix": None}
    programs.save([{**der, "status": "draft"}, {**dep, "status": "draft"}])
    assert "PolMaster.ExpirationDate" not in programs.order()
    programs.save([{**der, "status": "approved"}, {**dep, "status": "approved"}])
    o = programs.order()
    assert o["PolMaster.ExpirationDate"]["level"] == 2 and o["PolMaster.ExpirationDate"]["programs"] == ["exp"]
    assert o["PolMaster.PolicyStatus"]["children"] == [] and "PolStakes.StakerStatus" in o["PolMaster.PolicyStatus"]["checks"]
    assert programs.approved_runnable() == []  # dependency-only entries have nothing to run
    programs.save([{**der, "status": "approved", "derives": {**der["derives"], "value": FORMULA},
                    "dump_version": programs.dump_version()}])  # current (not stale): it may run
    assert [p["id"] for p in programs.approved_runnable()] == ["exp"]  # check = field = value
    assert programs.runnable(programs.get("exp"))["check"]["op"] == "eq"


def test_broken_derivation_cannot_stay_approved():
    bad = {"id": "exp", "kind": "dependency", "check": None, "fix": None,
           "derives": {"field": "PolMaster.ExpirationDate", "from": ["PolMaster.EffectiveDate"], "value": {"fn": "nope"}}}
    programs.save([{**bad, "status": "approved"}])
    assert programs.get("exp")["status"] == "draft"


def test_migration_of_old_implied_links(tmp_path, monkeypatch):
    f = tmp_path / "old.json"
    host = {"id": "expiration-effective-plus-term", "status": "draft", "check": True,
            "fields": ["PolMaster.ExpirationDate", "PolMaster.EffectiveDate", "PolMaster.Term"]}
    pol = {"id": "pol", "status": "approved", "check": True, "fields": ["PolMaster.PolicyStatus", "PolMaster.ExpirationDate"]}
    f.write_text(json.dumps({"programs": [host, pol], "implied": {
        "derived": [{**EXP_DERIVED, "status": "approved"}],
        "checks": [{"fields": ["PolMaster.EffectiveDate", "PolMaster.SystemDate"], "status": "approved"},   # in the rules
                   {"fields": IMPLIED, "note": "at least one active", "status": "approved"},                 # implied: kept
                   {"fields": ["PolMaster.PolicyStatus", "PolMaster.ExpirationDate"], "status": "draft"}]}}),  # 'pol' relates it
        encoding="utf-8")
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(f))
    data = programs.load()
    assert "implied" not in data and "implied" not in json.loads(f.read_text(encoding="utf-8"))  # written back once
    by = {p["id"]: p for p in data["programs"]}
    assert by["expiration-effective-plus-term"]["status"] == "approved"
    assert by["expiration-effective-plus-term"]["derives"]["field"] == "PolMaster.ExpirationDate"
    dep = [p for p in data["programs"] if p.get("kind") == "dependency"]
    assert [(p["fields"], p["status"], p["rule"]) for p in dep] == [(IMPLIED, "approved", "at least one active")]
    assert programs.order()["PolMaster.ExpirationDate"]["derived"]


def test_links_as_entries_for_old_shaped_replies():
    out = programs.links_as_entries({"derived": [EXP_DERIVED], "checks": [{"fields": IMPLIED, "note": "n"}]})
    assert [e["kind"] for e in out] == ["dependency", "dependency"]
    assert out[0]["derives"]["field"] == "PolMaster.ExpirationDate" and out[1]["fields"] == IMPLIED


COUNT_CHECK = {"op": "eq", "args": [{"fn": "count_values", "args": {"field": "PolStakes.StakerCodes.Unique", "value": "INS"}}, 1]}


def test_count_rules_are_in_scope_and_shown_in_field_order():
    p = {"id": "one-ins", "fields": ["PolMaster.PolicyType", "PolStakes.StakerCodes.Unique"], "check": COUNT_CHECK}
    assert programs.count_based(p) and programs.covered(p, DUMP) is None  # PolRefCount: not hidden
    o = fieldorder.field_order()["PolStakes.StakerCodes.Unique"]
    assert o["counted_by"] == ["PolMaster.PolicyType"] and any(x.startswith("INS: 1..1") for x in o["count_limits"])
    assert "COUNTED per PolMaster.PolicyType" in fieldorder.text(fieldorder.field_order())


def test_context_for_agent2_needs_no_approval_but_a_text():
    p = {"id": "one-ins", "fields": ["PolMaster.PolicyType", "PolStakes.StakerCodes.Unique"], "check": COUNT_CHECK,
         "fix": None, "dump_version": programs.dump_version()}
    programs.save([{**p, "status": "context", "context": "keep the oldest INS, propose delete_records for the other"}], gate=True)
    got = programs.get("one-ins")
    assert got["status"] == "context"  # no Recheck / fix needed
    assert [c["id"] for c in programs.contexts()] == ["one-ins"] and programs.contexts(include_count_based=False) == []
    assert programs.approved_runnable() == [] and "PolStakes.StakerCodes.Unique" not in [
        f for f, o in programs.order().items() if o["programs"]]  # context never shapes the order or runs
    programs.save([got, {**p, "id": "empty", "fields": IMPLIED, "check": None, "kind": "dependency", "status": "context"}])
    assert any("needs a text" in e for e in next(x for x in programs.view()["programs"] if x["id"] == "empty")["errors"])
    assert programs.merge_compiled([{**p, "rule": "recompiled"}])["kept"] == 1  # a human decision stays


def test_empty_programs_file_means_none(tmp_path, monkeypatch):
    f = tmp_path / "rule_programs.json"
    f.write_text("", encoding="utf-8")
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(f))
    assert programs.load() == {"programs": []} and programs.view()["programs"] == []
    programs.save([{"id": "x", "check": True, "fields": IMPLIED}])
    assert programs.load()["programs"][0]["id"] == "x" and not (tmp_path / "rule_programs.json.tmp").exists()
