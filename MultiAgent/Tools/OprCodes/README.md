# OprCodes - state and pincode tools for the LLM

Separate from the date tools (`Tools/OprDate`). Shared schema building lives in `Tools/toolkit.py`.

- `codes.py`:
  - `state_lookup(state?, country=IN)`: short code <-> official name; no state lists all. Matching ignores case, spaces, accents and `&`/`and`; common old codes and names (TG, OR, Orissa, Pondicherry) are mapped.
  - `pincode_lookup(pincode, state?, country=IN)`: valid or not, plus state and district; with `state`, also `in_state`.
- Data: `pycountry` (ISO 3166-2) and `pgeocode` (GeoNames postal codes; the first lookup for a country downloads and caches its file).
- `registry.py`: `schemas()` and `call(name, arguments)`, as in OprDate.

Tests (mock the postal lookup, no download): `uv run python -m pytest Tools/OprCodes`
