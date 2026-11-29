# OprDate - date tools for the LLM

Deterministic date checks the LLM calls instead of reasoning about dates itself.

- `dates.py`: the tools. `date_status` (past / current / future vs a reference, default today) and `date_difference` (days between two dates, or a date shifted by N days). Dates are always day before month (never MM/DD) and come back in the format they were sent in. Errors return `{"error"}`; nothing raises.
- `registry.py`: `schemas()` gives the tool definitions to send with an LLM request (OpenAI / HF-router format); `call(name, arguments)` runs a tool call.

To add a tool, write a function with type hints and a docstring (first paragraph = description, `Args:` = parameter help) in `dates.py`, then add it to `TOOLS` in `registry.py`.

Tests: `uv run python -m pytest Tools/OprDate/test_dates.py`
