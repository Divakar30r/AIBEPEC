"""Deterministic date operations offered to an LLM as tools.

Each public function is one tool: its name and docstring are what the LLM sees.
Accepted formats: YYYY-MM-DD, YYYYMMDD, DD/MM/YYYY, DD-MM-YYYY (day before month, never MM/DD).
Dates come back in the same format they were sent in.
Functions never raise on bad input - they return {"error": "..."} so the LLM can read and react.
"""
from __future__ import annotations

import re
from datetime import date as _date, datetime, timedelta

FORMATS = ("%Y-%m-%d", "%Y%m%d", "%d/%m/%Y", "%d-%m-%Y")
_HINT = "use YYYY-MM-DD, YYYYMMDD, DD/MM/YYYY or DD-MM-YYYY (day before month)"


def _today() -> _date:
    """Today's date (patched in tests)."""
    return _date.today()


def _parse(value: str) -> tuple[_date, str]:
    """(date, the format it was written in)."""
    text = str(value).strip()
    for fmt in FORMATS:
        try:
            return datetime.strptime(text, fmt).date(), fmt
        except ValueError:
            continue
    raise ValueError(f"unrecognised date {value!r}; {_HINT}")


def date_status(date: str, reference: str | None = None) -> dict:
    """Tell whether a date is past, current or future relative to a reference date (default: today).

    Args:
        date: Date to check; YYYY-MM-DD, YYYYMMDD, DD/MM/YYYY or DD-MM-YYYY (always day before month, never MM/DD).
        reference: Date to compare against, same formats; today when omitted.
    """
    try:
        d, fmt = _parse(date)
        r, rfmt = _parse(reference) if reference else (_today(), fmt)
    except ValueError as e:
        return {"error": str(e)}
    status = "past" if d < r else "future" if d > r else "current"
    return {"status": status, "date": d.strftime(fmt), "reference": r.strftime(rfmt)}


_PERIOD = re.compile(r"^\s*([+-]?\d+)\s*([DMY])\s*$", re.I)


def _shift_months(d: _date, months: int) -> _date:
    """d + months, clamped to the month's last day (31 Jan + 1M = 28/29 Feb)."""
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    nxt = _date(year + (month == 12), month % 12 + 1, 1)
    return _date(year, month, min(d.day, (nxt - timedelta(days=1)).day))


def date_difference(date: str, other: str | None = None, days: int | None = None,
                    period: str | None = None) -> dict:
    """Days between two dates (pass other), or a date moved by days or by a period like 2Y / 6M / 10D.

    Args:
        date: Start date; YYYY-MM-DD, YYYYMMDD, DD/MM/YYYY or DD-MM-YYYY (always day before month, never MM/DD).
        other: Second date, same formats; result is other minus date in days.
        days: Days to add to date (negative subtracts); result is in the same format as date.
        period: Years / months / days to add, e.g. a Term '2Y', '6M', '-10D'; result in the same format as date.
    """
    if sum(x is not None for x in (other, days, period)) != 1:
        return {"error": "pass exactly one of other, days or period"}
    try:
        d, fmt = _parse(date)
        if other is not None:
            o, _ = _parse(other)
            return {"days": (o - d).days}
        if days is not None:
            return {"date": (d + timedelta(days=int(days))).strftime(fmt)}
        m = _PERIOD.match(str(period))
        if not m:
            return {"error": f"period must look like 2Y, 6M or 10D, got {period!r}"}
        n, unit = int(m[1]), m[2].upper()
        out = d + timedelta(days=n) if unit == "D" else _shift_months(d, n * (12 if unit == "Y" else 1))
        return {"date": out.strftime(fmt)}
    except (ValueError, TypeError, OverflowError) as e:
        return {"error": str(e)}
