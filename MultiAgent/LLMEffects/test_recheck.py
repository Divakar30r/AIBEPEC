"""Recheck (revise one rule program with the user's feedback) - the LLM call is MOCKED; temp programs file only.

    uv run python -m pytest LLMEffects/test_recheck.py -q        (from MultiAgent/)
"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

HERE = Path(__file__).resolve().parent


@pytest.fixture(scope="module")
def cr():
    """Import compile_rules with LLMEffects' own `settings` / `llm` (DataGenerator has a `settings` module too)."""
    saved = {k: sys.modules.pop(k) for k in ("settings", "llm", "compile_rules") if k in sys.modules}
    sys.path.insert(0, str(HERE))
    try:
        mod = importlib.import_module("compile_rules")
        yield mod
    finally:
        sys.path.remove(str(HERE))
        for k in ("settings", "llm", "compile_rules"):
            sys.modules.pop(k, None)
        sys.modules.update(saved)


@pytest.fixture(autouse=True)
def own_programs_file(monkeypatch, tmp_path):
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(tmp_path / "rule_programs.json"))


EXPIRED = {
    "id": "expired-needs-past-expiration", "rule": "Expired policy has an expiration date in the past",
    "fields": ["PolMaster.PolicyStatus", "PolMaster.ExpirationDate"],
    "check": {"op": "or", "args": [{"op": "ne", "args": [{"get": "PolMaster.PolicyStatus"}, "Expired"]},
                                   {"op": "eq", "args": [{"fn": "date_status", "args": {
                                       "date": {"get": "PolMaster.ExpirationDate"}}}, "past"]}]},
    "fix": {"set": "PolMaster.PolicyStatus", "to": "Expired"},  # the useless fix the user complained about
}
REVISED = {**EXPIRED, "fix": {"set": "PolMaster.PolicyStatus", "to": "Active"}}
FEEDBACK = "Fix PolicyStatus (level 0, list), never ExpirationDate (EffectiveDate + Term)."


def reply(program, why="PolicyStatus is changed instead of re-setting Expired"):
    return json.dumps({"program": program, "explanation": why})


def run_recheck(cr, tmp_path, answer, feedback=FEEDBACK, samples=None):
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps({"feedback": feedback, "samples": samples or []}), encoding="utf-8")
    with patch.object(cr.llm, "ask", return_value=answer) as ask:
        code = cr.recheck(EXPIRED["id"], inp, cr.load_settings())
    return code, (ask.call_args.args[1] if ask.called else "")


def test_recheck_stores_proposal_and_keeps_program(cr, tmp_path):
    from Tools import programs
    programs.save([{**EXPIRED, "status": "draft"}])
    samples = [{"unit": "K1", "result": "fail", "values": {"PolMaster.PolicyStatus": "Expired"}}]
    code, prompt = run_recheck(cr, tmp_path, reply(REVISED), samples=samples)
    assert code == 0
    assert FEEDBACK in prompt and '"unit": "K1"' in prompt and "(none - first round)" in prompt
    assert "## Functions" in prompt and "FieldDesc" in prompt  # same reference sections as the compile
    p = programs.get(EXPIRED["id"])
    assert p["fix"] == EXPIRED["fix"]  # unchanged until Accept
    assert p["proposal"]["program"]["fix"]["to"] == "Active" and p["proposal"]["errors"] == []
    assert p["proposal"]["explanation"].startswith("PolicyStatus")


def test_accept_then_next_round_carries_history(cr, tmp_path):
    from Tools import programs
    programs.save([{**EXPIRED, "status": "approved"}])
    run_recheck(cr, tmp_path, reply(REVISED))
    p = programs.accept(EXPIRED["id"])
    assert p["fix"]["to"] == "Active" and p["status"] == "draft" and "proposal" not in p
    assert p["history"][0]["outcome"] == "accepted" and p["history"][0]["before"]["fix"]["to"] == "Expired"
    _, prompt = run_recheck(cr, tmp_path, reply(REVISED), feedback="second round")
    assert FEEDBACK in prompt and "second round" in prompt and '"outcome": "accepted"' in prompt


def test_discard_keeps_program_and_feedback(cr, tmp_path):
    from Tools import programs
    programs.save([{**EXPIRED, "status": "draft"}])
    run_recheck(cr, tmp_path, reply(REVISED))
    p = programs.discard(EXPIRED["id"])
    assert p["fix"] == EXPIRED["fix"] and "proposal" not in p
    assert p["history"][0]["outcome"] == "discarded" and p["history"][0]["feedback"] == FEEDBACK
    with pytest.raises(ValueError):
        programs.discard(EXPIRED["id"])  # nothing left to discard


def test_bad_replies(cr, tmp_path):
    from Tools import programs
    programs.save([{**EXPIRED, "status": "draft"}])
    code, _ = run_recheck(cr, tmp_path, "sorry, I cannot")
    assert code == 1 and "proposal" not in programs.get(EXPIRED["id"])
    broken = '{"program": ' + json.dumps(REVISED) + ', "explanation": "x"'  # not closed: salvaged
    code, _ = run_recheck(cr, tmp_path, broken)
    assert code == 0 and programs.get(EXPIRED["id"])["proposal"]["program"]["fix"]["to"] == "Active"
    bad = {**REVISED, "check": {"fn": "nope"}}
    run_recheck(cr, tmp_path, reply(bad))
    assert programs.get(EXPIRED["id"])["proposal"]["errors"]  # stored, but flagged


def test_compile_prompt_formats(cr):
    p = cr.build_prompt(cr.load_settings())  # the {"op": "or"} hint must not break str.format
    assert '{"op": "or"}' in p and 'Reply: {"programs"' in p


def test_implied_salvaged_from_broken_reply(cr):
    raw = ('{"programs": [{"id": "a", "check": {"op": "eq", "args": [1, 1]}}}}, {"id": "b", "check": true}], '
           '"implied": {"derived": [{"field": "PolMaster.ExpirationDate", "from": ["PolMaster.EffectiveDate", '
           '"PolMaster.Term"], "note": "EffectiveDate + Term"}], "checks": []}}')
    progs, _ = cr.parse_reply(raw)
    assert [p["id"] for p in progs] == ["a", "b"] or "b" in [p["id"] for p in progs]
    assert cr.implied_of(raw)["derived"][0]["field"] == "PolMaster.ExpirationDate"
