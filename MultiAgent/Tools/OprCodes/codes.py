"""State codes / names and pincodes, offered to an LLM as tools (no LLM knowledge needed).

Sources: pycountry (ISO 3166-2 subdivisions) and pgeocode (GeoNames postal data, downloaded once and cached).
Names match loosely: case, spaces, accents and '&' vs 'and' are ignored ('WestBengal' = 'West Bengal').
Functions never raise on bad input - they return {"error": "..."}.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

import pgeocode
import pycountry

# common alternative short codes / names -> the ISO one
CODE_ALIAS = {"IN": {"TG": "TS", "OR": "OD", "UT": "UK", "CT": "CG", "DD": "DH", "DN": "DH"}}
NAME_ALIAS = {"IN": {"pondicherry": "puducherry", "orissa": "odisha", "uttaranchal": "uttarakhand"}}
PIN_DIGITS = {"IN": 6}


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _plain(text).lower().replace("&", "and"))


@lru_cache
def _states(country: str) -> dict[str, dict]:
    """short code -> {code, name, type}; empty for an unknown country."""
    subs = pycountry.subdivisions.get(country_code=country) or []
    return {s.code.split("-", 1)[1]: {"code": s.code.split("-", 1)[1], "name": _plain(s.name), "type": s.type}
            for s in subs if s.parent_code is None}


def _find_state(state: str, country: str) -> dict | None:
    states = _states(country)
    code = str(state).strip().upper().removeprefix(f"{country}-")
    code = CODE_ALIAS.get(country, {}).get(code, code)
    if code in states:
        return states[code]
    key = _norm(state)
    key = NAME_ALIAS.get(country, {}).get(key, key)
    return next((s for s in states.values() if _norm(s["name"]) == key), None)


@lru_cache
def _postal(country: str) -> pgeocode.Nominatim:
    return pgeocode.Nominatim(country)


def state_lookup(state: str | None = None, country: str = "IN") -> dict:
    """Get a state's short code and official name from either one; omit state to list all states.

    Args:
        state: State short code (TN, IN-TN) or name (Tamil Nadu, tamilnadu); omit to list all.
        country: ISO 2-letter country code; default IN.
    """
    country = country.strip().upper()
    if not _states(country):
        return {"error": f"unknown country {country!r} or it has no states"}
    if not state:
        return {"states": [{"code": s["code"], "name": s["name"]} for s in _states(country).values()]}
    found = _find_state(state, country)
    return found or {"error": f"no state matches {state!r} in {country}; call without state to list all"}


def pincode_lookup(pincode: str, state: str | None = None, country: str = "IN") -> dict:
    """Validate a pincode and get its state and district; pass state to check the pincode belongs to it.

    Args:
        pincode: Postal code to check, e.g. 600001.
        state: Optional state code or name; adds in_state true/false.
        country: ISO 2-letter country code; default IN.
    """
    country = country.strip().upper()
    pin = str(pincode).strip().replace(" ", "")
    digits = PIN_DIGITS.get(country)
    if digits and not (pin.isdigit() and len(pin) == digits):
        return {"valid": False, "pincode": pin, "reason": f"must be {digits} digits"}
    want = None
    if state:
        want = _find_state(state, country)
        if want is None:
            return {"error": f"no state matches {state!r} in {country}"}
    try:
        row = _postal(country).query_postal_code(pin)
    except (ValueError, OSError) as e:
        return {"error": f"postal data unavailable for {country}: {e}"}
    if not isinstance(row.state_name, str):
        return {"valid": False, "pincode": pin, "reason": "not found"}
    found = _find_state(row.state_name, country)
    out = {"valid": True, "pincode": pin,
           "state_code": found["code"] if found else None, "state": found["name"] if found else row.state_name,
           "district": row.county_name if isinstance(row.county_name, str) else None}
    if want is not None:
        out["in_state"] = bool(found and found["code"] == want["code"])
    return out
