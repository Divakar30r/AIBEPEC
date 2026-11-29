import copy

import pytest

from Tools import steps

UNIT = {
    "PolMaster": {"PolicyNumber": "P1", "PolicyType": "CI", "PolicyStatus": "Cancelled",
                  "SystemDate": "2020-11-03", "EffectiveDate": "2021-09-10"},
    "PolStakes": [
        {"StakerName": "A", "StakerStatus": "active", "StakerCodes.Unique": "SPS"},
        {"StakerName": "B", "StakerStatus": "inactive", "StakerCodes.Unique": "INS"},
    ],
}

# "EffectiveDate must be 10 days behind SystemDate" (date_difference: other minus date)
EFF = {
    "id": "eff-10", "rule": "EffectiveDate = SystemDate - 10 days",
    "check": {"op": "eq", "args": [
        {"fn": "date_difference", "args": {"date": {"get": "PolMaster.EffectiveDate"},
                                           "other": {"get": "PolMaster.SystemDate"}}}, 10]},
    "fix": {"set": "PolMaster.EffectiveDate",
            "to": {"fn": "date_difference", "args": {"date": {"get": "PolMaster.SystemDate"}, "days": -10}}},
}

# "A cancelled policy has no active stakers"
CANCEL = {
    "id": "cancel-inactive", "rule": "PolicyStatus Cancelled -> all StakerStatus inactive",
    "check": {"if": {"op": "eq", "args": [{"get": "PolMaster.PolicyStatus"}, "Cancelled"]},
              "then": {"op": "eq", "args": [{"fn": "count_values", "args": {
                  "field": "PolStakes.StakerStatus", "value": "active"}}, 0]},
              "else": True},
    "fix": {"set": "PolStakes.StakerStatus", "where": {"StakerStatus": "active"}, "to": "inactive", "all": True},
}


def test_date_rule_fails_and_fixes():
    before = copy.deepcopy(UNIT)
    r = steps.run_program(EFF, UNIT)
    assert r["ok"] is False and "error" not in r
    assert r["changes"] == [{"table": "PolMaster", "record": None, "field": "EffectiveDate",
                             "from": "2021-09-10", "to": "2020-10-24", "rule": "eff-10"}]
    assert UNIT == before  # never modifies the unit
    assert any(t.startswith("date_difference") for t in r["trace"])


def test_date_rule_passes():
    ok = copy.deepcopy(UNIT)
    ok["PolMaster"]["EffectiveDate"] = "2020-10-24"
    r = steps.run_program(EFF, ok)
    assert r["ok"] is True and r["changes"] == [] and len(r["trace"]) == 3


def test_count_rule_and_all_records():
    r = steps.run_program(CANCEL, UNIT)
    assert r["ok"] is False
    assert [(c["record"], c["to"]) for c in r["changes"]] == [(0, "inactive")]
    active = copy.deepcopy(UNIT)
    active["PolMaster"]["PolicyStatus"] = "Active"
    assert steps.run_program(CANCEL, active)["ok"] is True  # else branch


def test_set_needs_single_record_unless_all():
    p = {**CANCEL, "fix": {"set": "PolStakes.StakerStatus", "to": "inactive"}}  # 2 records, no all
    r = steps.run_program(p, UNIT)
    assert r["ok"] is None or "error" in r
    assert r["changes"] == []


def test_runtime_error_is_reported():
    p = {"id": "x", "check": {"op": "eq", "args": [{"get": "PolStakes.StakerName"}, "A"]}}  # 2 records
    r = steps.run_program(p, UNIT)
    assert r["ok"] is None and "exactly 1" in r["error"]


def test_validate():
    assert steps.validate(EFF) == [] and steps.validate(CANCEL) == []
    bad = {"check": {"do": [
        {"fn": "nope"}, {"fn": "date_status", "args": {"when": "x"}}, {"op": "xor", "args": []},
        {"set": "PolMaster.PolicyType", "to": "CI"}, {"get": "NoDot"}, {"weird": 1}]}}
    errs = " | ".join(steps.validate(bad))
    for msg in ["unknown function 'nope'", "no argument 'when'", "needs 'date'", "unknown op 'xor'",
                "only allowed in fix", "Table.Field", "unknown node keys"]:
        assert msg in errs
    assert steps.validate({"fix": None}) == ["program needs a 'check'"]


def test_validate_known_fields():
    fields = steps.dump_fields()
    assert "PolMaster.EffectiveDate" in fields
    assert steps.validate(EFF, fields) == []
    assert "unknown field" in " ".join(steps.validate({"check": {"get": "PolMaster.Nope"}}, fields))


def test_where_and_example_from_user():
    """where = AND: only INS stakers of an Active policy (the user's example; not a real rule)."""
    unit = {"PolMaster": {"PolicyStatus": "Active"}, "PolStakes": [
        {"StakerCodes.Unique": "INS", "StakerStatus": "removed"},
        {"StakerCodes.Unique": "SPS", "StakerStatus": "removed"},
        {"StakerCodes.Unique": "INS", "StakerStatus": "removed"}]}
    for where in ([{"PolMaster.PolicyStatus": "Active"}, {"PolStakes.StakerCodes.Unique": "INS"}],
                  [{"PolMaster.PolicyStatus": "Active", "StakerCodes.Unique": "INS"}]):
        p = {"id": "ex", "check": False,
             "fix": {"set": "PolStakes.StakerStatus", "where": where, "to": "active", "all": True}}
        r = steps.run_program(p, unit)
        assert [c["record"] for c in r["changes"]] == [0, 2]
    cancelled = {**unit, "PolMaster": {"PolicyStatus": "Cancelled"}}
    p = {"id": "ex", "check": False, "fix": {"set": "PolStakes.StakerStatus", "to": "active", "all": True,
                                             "where": [{"PolMaster.PolicyStatus": "Active"}, {"StakerCodes.Unique": "INS"}]}}
    assert "matches 0 records" in steps.run_program(p, cancelled)["error"]
