"""Programs agent on temp run files and a temp rule_programs.json (the real ones are never written). No LLM.

    uv run python -m pytest Supervisor/test_programs_agent.py -q        (from MultiAgent/)
"""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="programs_agent_"))

from Supervisor import programs_agent  # noqa: E402
import generator  # noqa: E402
from settings import load_config  # noqa: E402
from Tools import programs  # noqa: E402

CFG = load_config()


@pytest.fixture(autouse=True)
def own_programs_file(monkeypatch, tmp_path):
    """A temp rule_programs.json per test - never leaks approved test programs into other test modules."""
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(tmp_path / "rule_programs.json"))


def approve(*progs):
    """Test programs also 'read' PolicyStatus + StakerStatus so they count as implied (not covered by the dump)."""
    pair = ["PolMaster.PolicyStatus", "PolStakes.StakerStatus"]
    programs.save([{**p, "fields": p.get("fields") or pair, "status": "approved",
                    "dump_version": programs.dump_version()} for p in progs])


# a free-text field (no rule) on the parent, and a list field set to a value outside its rule
RENAME = {"id": "rename-first-staker", "check": {"op": "eq", "args": [
    {"fn": "count_values", "args": {"field": "PolStakes.StakerName", "value": "Program Test"}}, 1]},
    "fix": {"set": "PolStakes.StakerName", "where": [{"StakerName": {"get": "PolStakes.StakerName", "where": [{}]}}],
            "to": "Program Test"}}
BAD_TYPE = {"id": "bad-policy-type", "check": {"op": "eq", "args": [{"get": "PolMaster.PolicyType"}, "NOT-A-TYPE"]},
            "fix": {"set": "PolMaster.PolicyType", "to": "NOT-A-TYPE"}}
SET_TERM = {"id": "noop-term", "check": True}


def latest_completed_run() -> Path:
    runs = sorted(Path(CFG.output_dir).glob("run_*.json"))
    for p in reversed(runs):
        d = json.loads(p.read_text(encoding="utf-8"))
        if any(u["status"] == "completed" and len(u["draft"].get("PolStakes", [])) == 1 for u in d["units"]):
            dst = TMP / p.name
            shutil.copy(p, dst)
            return dst
    for seed in (3, 7, 11, 23, 31):  # no suitable real run: generate one (temp folder, LLM off)
        out = TMP / f"gen{seed}"
        out.mkdir(exist_ok=True)
        cfg = load_config(units=10, seed=seed, llm_review=False, per_key={"PolStakes": (1, 2)})
        path = Path(generator.run(dataclasses.replace(cfg, output_dir=out)))
        d = json.loads(path.read_text(encoding="utf-8"))
        if any(u["status"] == "completed" and len(u["draft"].get("PolStakes", [])) == 1 for u in d["units"]):
            return path
    pytest.skip("no run with a single-staker completed unit")


def test_no_approved_programs_is_a_noop():
    programs.save([{**RENAME, "status": "draft"}])
    p = latest_completed_run()
    before = p.read_text(encoding="utf-8")
    assert programs_agent.run_programs(p, CFG)["programs"] == 0
    assert p.read_text(encoding="utf-8") == before


def test_completed_unit_fix_and_rule_screen():
    rename = {**RENAME, "fix": {"set": "PolStakes.StakerName", "to": "Program Test"}}  # one-staker units only
    approve(rename, BAD_TYPE, SET_TERM)
    p = latest_completed_run()
    before = p.read_text(encoding="utf-8")
    dry = programs_agent.run_programs(p, CFG, dry_run=True)
    assert dry["rejected"] >= 1  # NOT-A-TYPE fails the PolicyType rule - never applied
    assert all(c["rule"] != "bad-policy-type" for u in dry["units"] for c in u["kept"])
    assert p.read_text(encoding="utf-8") == before  # a dry run writes nothing

    st = programs_agent.run_programs(p, CFG)
    data = json.loads(p.read_text(encoding="utf-8"))
    single = [u for u in data["units"] if u["status"] == "completed" and len(u["draft"]["PolStakes"]) == 1]
    assert st["cells"] >= len(single) > 0
    for u in single:
        assert u["draft"]["PolStakes"][0]["StakerName"] == "Program Test"
        assert u["program_applied"][-1]["rule"] == "rename-first-staker"
        assert u["draft"]["PolMaster"]["PolicyType"] != "NOT-A-TYPE"
    assert programs_agent.run_programs(p, CFG)["cells"] == 0  # idempotent: checks now pass


def test_halted_unit_goes_through_rerun():
    tmp_runs = TMP / "runs"
    tmp_runs.mkdir(exist_ok=True)
    for seed in (7, 11, 23, 31, 47):
        cfg = load_config(units=6, seed=seed, llm_review=False, per_key={"PolStakes": (1, 3)})
        path = Path(generator.run(dataclasses.replace(cfg, output_dir=tmp_runs)))
        data = json.loads(path.read_text(encoding="utf-8"))
        halted = [u for u in data["units"] if u["status"] == "needs_review"]
        if halted:
            break
    else:
        pytest.skip("no halted unit generated")
    u0 = halted[0]
    keep_lang = {"id": "keep-language", "check": {"op": "eq", "args": [{"get": "PolMaster.Language"}, "__never__"]},
                 "fix": {"set": "PolMaster.Language", "to": {"get": "PolMaster.Language"}}}  # same value: no change
    rename = {"id": "rename-parent-key", "check": False, "fix": None}
    approve(keep_lang, rename)
    st = programs_agent.run_programs(path, cfg)
    assert st["cells"] == 0 and st["errors"] == 0  # nothing to change, nothing breaks
    # a real fix on a halted unit is applied through the re-run and recorded as program_applied
    first = u0["draft"]["PolStakes"][0]["StakerName"] if u0["draft"].get("PolStakes") else None
    if first is None:
        pytest.skip("halted unit has no stakers")
    fix = {"id": "rename-staker0", "check": {"op": "eq", "args": [
        {"fn": "count_values", "args": {"field": "PolStakes.StakerName", "value": "Renamed By Program"}}, 1]},
        "fix": {"set": "PolStakes.StakerName", "where": [{"StakerName": first}], "to": "Renamed By Program", "all": True}}
    approve(fix)
    st = programs_agent.run_programs(path, cfg)
    after = next(u for u in json.loads(path.read_text(encoding="utf-8"))["units"] if u["unit_id"] == u0["unit_id"])
    assert any(c["field"] == "StakerName" for c in after.get("program_applied", []))
    assert after.get("attempts", 0) == u0.get("attempts", 0) + 1  # went through rerun_unit


def test_fix_that_breaks_another_approved_program_is_rejected():
    """Two approved programs must not undo each other: the second fix would break the first check."""
    p = latest_completed_run()
    data = json.loads(p.read_text(encoding="utf-8"))
    u = next(x for x in data["units"] if x["status"] == "completed")
    lang = u["draft"]["PolMaster"]["Language"]
    keep = {"id": "keep-language", "check": {"op": "eq", "args": [{"get": "PolMaster.Language"}, lang]}, "fix": None}
    flip = {"id": "flip-language", "check": False, "fix": {"set": "PolMaster.Language", "to": "ENGLISH" if lang != "ENGLISH" else "HINDI"}}
    approve(keep, flip)
    from schema import build_plan
    res = programs_agent.propose(u, programs.approved(), CFG, build_plan(CFG), generator.load_rules())
    assert res["kept"] == []
    assert [c["rejected"] for c in res["rejected"]] == ["would break approved program(s): keep-language"]
