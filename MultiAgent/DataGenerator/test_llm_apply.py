"""Agent2's B) count decisions are applied like A) conversions: deletions + value changes, never emptying a table;
the unit as it was before the LLM is kept (Before / After view). Temp run files; the LLM is never called.

    uv run python -m pytest DataGenerator/test_llm_apply.py -q        (from MultiAgent/)
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
TMP = Path(tempfile.mkdtemp(prefix="llm_apply_"))
(TMP / "no_links.json").write_text('{"programs": []}', encoding="utf-8")
os.environ["RULE_PROGRAMS_PATH"] = str(TMP / "no_links.json")
import generator  # noqa: E402
from settings import load_config  # noqa: E402


@pytest.fixture(scope="module")
def run_with_surplus():
    """A run with a halted unit that has >= 2 related records."""
    for seed in (7, 11, 23, 31, 47, 53):
        cfg = load_config(units=8, seed=seed, llm_review=False, per_key={"PolStakes": (2, 3)})
        out = TMP / f"s{seed}"
        out.mkdir(exist_ok=True)
        path = Path(generator.run(dataclasses.replace(cfg, output_dir=out)))
        data = json.loads(path.read_text(encoding="utf-8"))
        u = next((u for u in data["units"] if u["status"] == "needs_review" and len(u["draft"]["PolStakes"]) >= 2), None)
        if u:
            return cfg, path, u
    pytest.skip("no halted unit with 2+ related records")


def write_review(path: Path, u: dict, decisions: list, conflicts=None):
    run = json.loads(path.read_text(encoding="utf-8"))
    (path.parent / f"llm_review_{run['run_id']}.json").write_text(json.dumps({"units": [{
        "unit_id": u["unit_id"], "attempts": u.get("attempts", 0), "conversions": [], "suggestions": [],
        "count_decisions": decisions, "conflicts": conflicts or []}]}), encoding="utf-8")


def copy_run(path: Path, tmp_path: Path) -> Path:
    dst = tmp_path / path.name
    dst.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    return dst


def unit_of(path: Path, uid: int) -> dict:
    return next(x for x in json.loads(path.read_text(encoding="utf-8"))["units"] if x["unit_id"] == uid)


def test_b_deletion_is_applied_and_before_is_kept(run_with_surplus, tmp_path):
    cfg, path, u = run_with_surplus
    p = copy_run(path, tmp_path)
    n = len(u["draft"]["PolStakes"])
    write_review(p, u, [{"table": "PolStakes", "record": n - 1, "field": "__delete__", "to": None, "reason": "surplus"}])
    with patch.object(generator, "llm_review", return_value=None):  # never call the LLM
        generator.apply_llm_conversions(p, [u["unit_id"]], cfg)
    after = unit_of(p, u["unit_id"])
    assert len(after["draft"]["PolStakes"]) == n - 1  # deleted in the run
    assert after["before_llm"]["PolStakes"] == u["draft"]["PolStakes"]  # Before LLM view keeps the record
    assert after["llm_deleted"][0]["record"] == n - 1 and after["llm_deleted"][0]["values"] == u["draft"]["PolStakes"][n - 1]
    assert after["attempts"] == u.get("attempts", 0) + 1


def test_b_never_empties_a_table_and_conflicts_block_it(run_with_surplus, tmp_path):
    cfg, path, u = run_with_surplus
    n = len(u["draft"]["PolStakes"])
    every = [{"table": "PolStakes", "record": i, "field": "__delete__", "to": None} for i in range(n)]
    p = copy_run(path, tmp_path)
    write_review(p, u, every)
    assert generator.llm_count_decisions(p, u) == ([], {})  # would empty PolStakes: not applied
    write_review(p, u, every[:1], conflicts=["something conflicted"])
    assert generator.llm_count_decisions(p, u) == ([], {})  # a conflicted review is never applied
    write_review(p, u, every[:1] + [{"table": "PolStakes", "record": 0, "field": "Gender", "to": "F"}])
    fixes, dels = generator.llm_count_decisions(p, u)
    assert dels == {"PolStakes": [0]} and fixes == []  # a change on a record being deleted is dropped


def test_before_llm_survives_later_reruns(run_with_surplus, tmp_path):
    cfg, path, u = run_with_surplus
    p = copy_run(path, tmp_path)
    write_review(p, u, [{"table": "PolStakes", "record": 0, "field": "__delete__", "to": None}])
    with patch.object(generator, "llm_review", return_value=None):
        generator.apply_llm_conversions(p, [u["unit_id"]], cfg)
    mid = unit_of(p, u["unit_id"])
    if mid["status"] != "needs_review":
        pytest.skip("unit completed after the LLM step")
    generator.rerun_in_file(p, u["unit_id"], [], cfg, llm=False)  # a later human re-run
    assert unit_of(p, u["unit_id"])["before_llm"] == mid["before_llm"]
