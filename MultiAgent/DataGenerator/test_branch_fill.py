"""Generation per branch: a wrong field holds back only the fields that depend on it; a re-run regenerates
just that branch and keeps the unrelated fields. Temp run files only; no LLM.

    uv run python -m pytest DataGenerator/test_branch_fill.py -q        (from MultiAgent/)
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generator  # noqa: E402
from schema import build_plan, split_ref  # noqa: E402
from settings import load_config  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="branch_fill_"))
NO_LINKS = TMP / "no_links.json"
NO_LINKS.write_text('{"programs": []}', encoding="utf-8")
os.environ["RULE_PROGRAMS_PATH"] = str(NO_LINKS)  # the real rule_programs.json never affects these tests


@pytest.fixture(autouse=True)
def isolated_links(monkeypatch):
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(NO_LINKS))


def cell_present(draft, node):
    t, f = node
    d = draft[t]
    return f in d if isinstance(d, dict) else any(f in r for r in d)


@pytest.fixture(scope="module")
def blocked_unit():
    for seed in (7, 11, 23, 31, 47, 53):
        cfg = load_config(units=10, seed=seed, llm_review=False)
        out = TMP / f"fixture_{seed}"
        out.mkdir(exist_ok=True)
        path = Path(generator.run(dataclasses.replace(cfg, output_dir=out)))
        data = json.loads(path.read_text(encoding="utf-8"))
        u = next((u for u in data["units"] if u["status"] == "needs_review" and u.get("blocked")), None)
        if u:
            return cfg, path, u
    pytest.skip("no unit with held-back fields generated")


def test_only_dependants_of_a_wrong_field_wait(blocked_unit):
    cfg, _, u = blocked_unit
    plan = build_plan(cfg)
    wrong = {(v["table"], v["field"]) for v in u["violations"]}
    blocked = {split_ref(b) for b in u["blocked"]}
    for b in blocked:
        assert plan.ancestors(b) & (wrong | blocked), b  # held back only because of its own branch
        assert not cell_present(u["draft"], b), b  # and never filled
    # every field whose branch is fine was attempted - also at / after the halted level (level-by-level
    # generation left all of those empty). Rule fields can be left blank only when no rule branch applies.
    for lv in plan.levels:
        for n in lv:
            if n not in blocked and not (plan.ancestors(n) & (wrong | blocked)):
                assert cell_present(u["draft"], n) or n in plan.rules, n
    assert u["halted_before_level"] <= min(plan.level_of(b) for b in blocked)


def test_wrong_parent_field_does_not_stop_other_branches(blocked_unit, tmp_path):
    """A wrong L0 value (here typed in by a reviewer) holds back only ITS children: JurisdictionState -> Language,
    ThirdParty wait, while PolicyType's / SystemDate's L1 children stay filled."""
    cfg, path, u = blocked_unit
    plan = build_plan(cfg)
    copy = tmp_path / path.name
    copy.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    fix = [{"table": "PolMaster", "record": None, "field": "JurisdictionState", "value": "WB"}]  # not an allowed state
    new = generator.rerun_in_file(copy, u["unit_id"], fix, cfg, llm=False)
    js = ("PolMaster", "JurisdictionState")
    assert any((v["table"], v["field"]) == js for v in new["violations"])
    held = {split_ref(b) for b in new["blocked"]}
    kids = {n for lv in plan.levels for n in lv if js in plan.ancestors(n)}
    assert kids and kids <= held
    others = [n for n in plan.levels[1] if not (plan.ancestors(n) & ({js} | {split_ref(b) for b in u["blocked"]}))]
    assert others and all(cell_present(new["draft"], n) or n in plan.rules for n in others)
    assert all(n not in held for n in others)
    assert new["halted_before_level"] == 1  # stopped right after the wrong L0 field


def test_rerun_regenerates_only_the_blocked_branch(blocked_unit, tmp_path):
    cfg, path, u = blocked_unit
    plan = build_plan(cfg)
    copy = tmp_path / path.name
    copy.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    blocked = {split_ref(b) for b in u["blocked"]}

    def values(draft, n):
        d = draft[n[0]]
        return json.dumps(d.get(n[1]) if isinstance(d, dict) else [r.get(n[1]) for r in d], default=str)
    keep_side = {n: values(u["draft"], n) for lv in plan.levels for n in lv
                 if n not in blocked and n not in plan.descendants(blocked) and cell_present(u["draft"], n)}
    new = generator.rerun_in_file(copy, u["unit_id"], [], cfg, llm=False)  # nothing fixed: same branch waits again
    for n, before in keep_side.items():
        assert values(new["draft"], n) == before, f"{n} was regenerated"
    assert set(new["blocked"]) == set(u["blocked"])
    assert new["attempts"] == u.get("attempts", 0) + 1


def test_old_run_files_still_rerun(blocked_unit):
    """A unit without a 'blocked' list (written before this change) re-runs level-by-level from its halt."""
    cfg, path, u = blocked_unit
    data = json.loads(path.read_text(encoding="utf-8"))
    for x in data["units"]:
        x.pop("blocked", None)
    old = TMP / "run_old_style.json"
    old.write_text(json.dumps(data), encoding="utf-8")
    new = generator.rerun_in_file(old, u["unit_id"], [], cfg, llm=False)
    assert new["status"] in ("needs_review", "completed") and "blocked" in new


# --------------------------------------------------------------------------- approved derived links (Field order)
EXP = ("PolMaster", "ExpirationDate")
FORMULA = {"fn": "date_difference", "args": {"date": {"get": "PolMaster.EffectiveDate"}, "period": {"get": "PolMaster.Term"}}}
ROOT = Path(__file__).resolve().parents[1]


def links_file(tmp_path, status="approved", value=FORMULA):
    link = {"field": "PolMaster.ExpirationDate", "from": ["PolMaster.EffectiveDate", "PolMaster.Term"], "status": status}
    if value is not None:
        link["value"] = value
    f = tmp_path / f"rule_programs_{status}.json"
    f.write_text(json.dumps({"programs": [], "implied": {"derived": [link], "checks": []}}), encoding="utf-8")
    return f


def expected(eff, term):
    sys.path.insert(0, str(ROOT))
    from Tools.OprDate import dates
    return dates.date_difference(str(eff), period=term)["date"]


def test_plan_follows_approved_links(tmp_path, monkeypatch):
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(links_file(tmp_path, status="draft")))
    assert build_plan(load_config()).level_of(EXP) == 0  # a draft link changes nothing
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(links_file(tmp_path)))
    plan = build_plan(load_config())
    assert plan.level_of(EXP) == 2
    assert {("PolMaster", "EffectiveDate"), ("PolMaster", "Term")} <= plan.ancestors(EXP)
    assert plan.derived[EXP]["value"] == FORMULA


def test_formula_computes_the_derived_field(tmp_path, monkeypatch):
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(links_file(tmp_path)))
    cfg = load_config(units=10, seed=7, llm_review=False)
    data = json.loads(Path(generator.run(dataclasses.replace(cfg, output_dir=tmp_path))).read_text(encoding="utf-8"))
    checked = 0
    for u in data["units"]:
        pm = u["draft"]["PolMaster"]
        if pm.get("EffectiveDate") and pm.get("Term"):
            assert str(pm["ExpirationDate"]) == expected(pm["EffectiveDate"], pm["Term"])
            checked += 1
    assert checked


def test_failing_formula_leaves_blank_with_reason():
    val, why = generator.derived_value(FORMULA, {"PolMaster": {"EffectiveDate": "2021-09-10", "Term": "2 years"}},
                                       "PolMaster", "PolMaster", {})
    assert val is None and "period must look like" in why
    val, why = generator.derived_value(FORMULA, {"PolMaster": {"EffectiveDate": "2021-09-10", "Term": "2Y"}},
                                       "PolMaster", "PolMaster", {})
    assert (val, why) == ("2023-09-10", None)


def rerun_copy(blocked_unit, tmp_path, fixes):
    cfg, path, u = blocked_unit
    cfg = dataclasses.replace(cfg, rule_programs=links_file(tmp_path))
    copy = tmp_path / path.name
    copy.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    return cfg, u, generator.rerun_in_file(copy, u["unit_id"], fixes, cfg, llm=False)


def test_wrong_term_holds_back_expiration(blocked_unit, tmp_path):
    bad = [{"table": "PolMaster", "record": None, "field": "Term", "value": "99Q"}]  # not an allowed term
    _, _, new = rerun_copy(blocked_unit, tmp_path, bad)
    assert any((v["table"], v["field"]) == ("PolMaster", "Term") for v in new["violations"])
    assert "PolMaster.ExpirationDate" in new["blocked"]


def test_fixing_term_recomputes_expiration(blocked_unit, tmp_path):
    cfg, path, u = blocked_unit
    pm = u["draft"]["PolMaster"]
    branches = [b for b in build_plan(cfg).rules[("PolMaster", "Term")]
                if all(str(pm.get(g[1])) == str(v) for g, v in b.guards)]
    options = [t for t in (branches[0].allowed if branches else []) if t != pm.get("Term")]
    if not options:
        pytest.skip("no other Term allowed for this policy type")
    _, _, new = rerun_copy(blocked_unit, tmp_path,
                           [{"table": "PolMaster", "record": None, "field": "Term", "value": options[0]}])
    npm = new["draft"]["PolMaster"]
    assert npm["Term"] == options[0]
    assert str(npm["ExpirationDate"]) == expected(npm["EffectiveDate"], options[0])  # a descendant: recomputed
