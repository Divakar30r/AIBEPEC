import pytest

from Tools.OprDS import data, registry

UNIT = {
    "PolMaster": {"PolicyNumber": "P1", "PolicyType": "CI", "PolicyStatus": "Cancelled",
                  "SystemDate": "2020-11-03", "EffectiveDate": "2021-09-10"},
    "PolStakes": [
        {"StakerName": "A", "StakerStatus": "active", "StakerCodes.Unique": "SPS", "Gender": "M"},
        {"StakerName": "B", "StakerStatus": "active", "StakerCodes.Unique": "INS", "Gender": "F"},
        {"StakerName": "C", "StakerStatus": "inactive", "StakerCodes.Unique": "INS", "Gender": "F"},
    ],
}


@pytest.fixture(autouse=True)
def bound():
    with data.bind(UNIT):
        yield


def test_count_values():
    assert data.count_values("PolStakes.StakerCodes.Unique") == {"count": 3}  # no value: all records
    assert data.count_values("PolStakes.StakerCodes.Unique", "ins") == {"count": 2}
    assert data.count_values("PolStakes.StakerCodes.Unique", "INS", where={"StakerStatus": "active"}) == {"count": 1}
    assert data.count_values("PolStakes.StakerName", where={"Gender": ["M", "F"]}) == {"count": 3}


def test_where_on_parent():
    assert data.count_values("PolStakes.StakerName", where={"PolMaster.PolicyType": "CI"}) == {"count": 3}
    assert data.count_values("PolStakes.StakerName", where={"PolMaster.PolicyType": "TL"}) == {"count": 0}


def test_where_list_is_and():
    w = [{"Gender": "F"}, {"StakerStatus": "active"}]
    assert data.get_values("PolStakes.StakerName", where=w) == {"values": ["B"], "records": [1]}
    assert data.count_values("PolStakes.StakerName", where=[{"Gender": "F"}, {"StakerCodes.Unique": "SPS"}]) == {"count": 0}
    assert data.count_values("PolStakes.StakerName", where=[{"Gender": "F"}, {"PolMaster.PolicyType": "CI"}]) == {"count": 2}
    assert data.count_values("PolStakes.StakerName", where=[]) == {"count": 3}
    assert "list of" in data.count_values("PolStakes.StakerName", where=["Gender"])["error"]


def test_get_values():
    assert data.get_values("PolStakes.StakerStatus", where={"StakerCodes.Unique": "INS"}) == {
        "values": ["active", "inactive"], "records": [1, 2]}


def test_get_value_single_record_only():
    assert data.get_value("PolMaster.EffectiveDate") == {"value": "2021-09-10", "record": None}
    assert data.get_value("PolStakes.StakerName", where={"StakerCodes.Unique": "SPS"}) == {"value": "A", "record": 0}
    assert "exactly 1" in data.get_value("PolStakes.StakerName", where={"StakerCodes.Unique": "INS"})["error"]
    assert "exactly 1" in data.get_value("PolStakes.StakerName")["error"]


def test_errors():
    assert "error" in data.count_values("Nope.Field")
    assert "error" in data.get_values("NoDot")
    # a dotted key that is not a table name is a field of the same table (fields may contain dots)
    assert data.count_values("PolStakes.X", where={"StakerCodes.Unique": "SPS"}) == {"count": 1}
    two = {**UNIT, "Payments": [{"Amount": 1}]}
    with data.bind(two):
        assert "only PolStakes fields" in data.count_values("PolStakes.X", where={"Payments.Amount": 1})["error"]


def test_unbound_is_error():
    with data.bind(None):  # type: ignore[arg-type]
        assert "error" in data.count_values("PolStakes.X")


def test_schemas_and_call():
    s = {t["function"]["name"]: t["function"]["parameters"] for t in registry.schemas()}
    assert set(s) == {"get_value", "get_values", "count_values"}
    assert s["count_values"]["required"] == ["field"]
    assert s["count_values"]["properties"]["where"]["type"] == "array"
    assert "type" not in s["count_values"]["properties"]["value"]  # any JSON value
    assert registry.call("count_values", '{"field": "PolStakes.Gender", "value": "F"}') == {"count": 2}


def test_delete_records_removes_from_the_working_copy():
    import copy
    work = copy.deepcopy(UNIT)
    with data.bind(work), data.collect_deletes() as sink:
        out = data.delete_records("PolStakes", [{"StakerCodes.Unique": "INS"}, {"StakerStatus": "inactive"}])
        assert data.count_values("PolStakes.StakerCodes.Unique", "INS") == {"count": 1}  # later counts see it
        assert "every" in data.delete_records("PolStakes", [{"Gender": ["M", "F"]}])["error"]  # never all
    assert out["deleted"] == [2] and out["records_left"] == 2
    assert sink == [{"table": "PolStakes", "records": [2],
                     "where": [{"StakerCodes.Unique": "INS"}, {"StakerStatus": "inactive"}]}]
    assert len(UNIT["PolStakes"]) == 3  # the bound copy changed, not the original
    assert "parent" in data.delete_records("PolMaster", [{"PolicyNumber": "P1"}])["error"]
    assert "required" in data.delete_records("PolStakes", [])["error"]
    assert "delete_records" not in {t["function"]["name"] for t in registry.schemas()}  # not for programs


def test_delete_is_not_a_program_function():
    from Tools import steps
    assert "delete_records" not in steps.FUNCS
