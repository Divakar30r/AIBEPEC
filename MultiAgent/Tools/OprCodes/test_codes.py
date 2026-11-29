import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from Tools.OprCodes import codes, registry


@pytest.mark.parametrize("q", ["TN", "tn", "IN-TN", "Tamil Nadu", "tamilnadu", "TAMIL NADU", "Tamil Nādu"])
def test_state_by_code_or_name(q):
    assert codes.state_lookup(q) == {"code": "TN", "name": "Tamil Nadu", "type": "State"}


@pytest.mark.parametrize("q, code", [("WestBengal", "WB"), ("Pondicherry", "PY"), ("TG", "TS"),
                                     ("Jammu & Kashmir", "JK"), ("Orissa", "OD")])
def test_state_aliases(q, code):
    assert codes.state_lookup(q)["code"] == code


def test_state_list_and_errors():
    all_ = codes.state_lookup()["states"]
    assert len(all_) == 36 and {"code": "WB", "name": "West Bengal"} in all_
    assert "error" in codes.state_lookup("ROI")
    assert "error" in codes.state_lookup("TN", country="XX")


def fake_row(state, district="Chennai"):
    return SimpleNamespace(state_name=state, county_name=district)


@pytest.fixture
def postal():
    """Mock the GeoNames lookup so tests need no download."""
    with patch.object(codes, "_postal") as p:
        yield p.return_value


def test_pincode_valid(postal):
    postal.query_postal_code.return_value = fake_row("Tamil Nadu")
    assert codes.pincode_lookup("600001") == {"valid": True, "pincode": "600001", "state_code": "TN",
                                              "state": "Tamil Nadu", "district": "Chennai"}


def test_pincode_in_state(postal):
    postal.query_postal_code.return_value = fake_row("Pondicherry", "Pondicherry")
    assert codes.pincode_lookup("605001", state="PY")["in_state"] is True
    assert codes.pincode_lookup("605001", state="Tamil Nadu")["in_state"] is False


def test_pincode_invalid(postal):
    assert codes.pincode_lookup("6000")["valid"] is False  # wrong length: no lookup at all
    postal.query_postal_code.assert_not_called()
    postal.query_postal_code.return_value = fake_row(float("nan"), float("nan"))  # pgeocode returns NaN when not found
    assert codes.pincode_lookup("999999") == {"valid": False, "pincode": "999999", "reason": "not found"}
    assert "error" in codes.pincode_lookup("600001", state="Atlantis")


def test_schemas_and_call(postal):
    s = {t["function"]["name"]: t["function"] for t in registry.schemas()}
    assert set(s) == {"state_lookup", "pincode_lookup"}
    assert s["pincode_lookup"]["parameters"]["required"] == ["pincode"]
    assert s["state_lookup"]["parameters"]["required"] == []
    assert registry.call("state_lookup", json.dumps({"state": "wb"}))["name"] == "West Bengal"
