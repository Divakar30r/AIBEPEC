import json
from datetime import date
from unittest.mock import patch

import pytest

from Tools.OprDate import dates, registry

TODAY = date(2026, 11, 28)


@pytest.fixture(autouse=True)
def fixed_today():
    with patch.object(dates, "_today", return_value=TODAY):  # mock: tests don't depend on the real clock
        yield


@pytest.mark.parametrize("d, status", [("2026-11-29", "future"), ("2026-11-27", "past"), ("2026-11-28", "current")])
def test_status_today(d, status):
    assert dates.date_status(d) == {"status": status, "date": d, "reference": "2026-11-28"}


@pytest.mark.parametrize("d, ref", [("2030-01-05", "2026-11-28"), ("20300105", "20261128"),
                                    ("05/01/2030", "28/11/2026"), ("05-01-2030", "28-11-2026")])
def test_status_keeps_format(d, ref):
    assert dates.date_status(d) == {"status": "future", "date": d, "reference": ref}


def test_status_reference_keeps_its_format():
    assert dates.date_status("01/01/2020", reference="2019-12-31") == {
        "status": "future", "date": "01/01/2020", "reference": "2019-12-31"}


def test_day_before_month():
    assert "error" in dates.date_status("12/31/2020")  # MM/DD is not accepted
    assert dates.date_difference("01/02/2024", days=0) == {"date": "01/02/2024"}  # 1 Feb, not 2 Jan
    assert dates.date_difference("31/01/2024", other="01/02/2024") == {"days": 1}


@pytest.mark.parametrize("bad", ["2026-13-01", "tomorrow", ""])
def test_bad_date_is_error(bad):
    assert "error" in dates.date_status(bad)
    assert "error" in dates.date_difference(bad, days=1)


def test_difference_days():
    assert dates.date_difference("2024-02-28", other="2024-03-01") == {"days": 2}  # leap year
    assert dates.date_difference("01/03/2024", other="28/02/2024") == {"days": -2}
    assert dates.date_difference("20240101", other="01-01-2025") == {"days": 366}


def test_difference_shift_keeps_format():
    assert dates.date_difference("28/02/2024", days=2) == {"date": "01/03/2024"}
    assert dates.date_difference("2024-03-01", days=-1) == {"date": "2024-02-29"}
    assert dates.date_difference("20241231", days=1) == {"date": "20250101"}


def test_difference_needs_exactly_one():
    assert "error" in dates.date_difference("2024-01-01")
    assert "error" in dates.date_difference("2024-01-01", other="2024-01-02", days=1)


def test_schemas():
    s = {t["function"]["name"]: t["function"] for t in registry.schemas()}
    assert set(s) == {"date_status", "date_difference"}
    p = s["date_difference"]["parameters"]
    assert p["required"] == ["date"] and p["properties"]["days"]["type"] == "integer"
    assert all(v["description"] for f in s.values() for v in f["parameters"]["properties"].values())


def test_call():
    assert registry.call("date_status", json.dumps({"date": "2000-01-01"}))["status"] == "past"
    assert registry.call("date_difference", {"date": "2000-01-01", "days": 31}) == {"date": "2000-02-01"}
    assert "error" in registry.call("nope", "{}")
    assert "error" in registry.call("date_status", "{}")
    assert "error" in registry.call("date_status", "not json")


def test_difference_period():
    assert dates.date_difference("2024-01-15", period="2Y") == {"date": "2026-01-15"}
    assert dates.date_difference("31/01/2024", period="1M") == {"date": "29/02/2024"}  # month end, leap year
    assert dates.date_difference("29/02/2024", period="1Y") == {"date": "28/02/2025"}
    assert dates.date_difference("20241231", period="-10D") == {"date": "20241221"}
    assert dates.date_difference("2024-11-30", period="3m") == {"date": "2025-02-28"}
    assert "error" in dates.date_difference("2024-01-01", period="2 years")
    assert "error" in dates.date_difference("2024-01-01", days=1, period="1Y")
