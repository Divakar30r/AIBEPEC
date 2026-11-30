"""Evaluators on small fixtures (temp files; no network, the LLM judge is a stub) + tracing off = no-op.

    uv run python -m pytest Evals -q        (from MultiAgent/)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from Evals import common, tracing  # noqa: E402
from Evals.evaluators import agent2, mapping, rules  # noqa: E402

PROFILE = """column: amount
non_null: 20/25 (null_rate 20%)
inferred_type: decimal
type_mix: decimal 75%, integer 25%
top_values: 10.5 (3), 7 (2)"""
GENDER = """column: gender
non_null: 100/100 (null_rate 0%)
inferred_type: categorical
type_mix: text 100%
top_values: F (25), female (23), Male (15), M (14), Female (14), male (9)"""
CTX = {"thread_id": "mapping_t", "trace_id": None, "column_names": ["amount", "gender", "city", "extra"],
       "columns": {"amount": PROFILE, "gender": GENDER, "city": "column: city\nnon_null: 5/5\ninferred_type: text\n"
                   "type_mix: text 100%\ntop_values: Pune (3), Kochi (2)"}}


def test_profile_counts_variations():
    p = mapping.profile(PROFILE)
    assert p["n"] == 20 and p["variations"] == {"decimal": 15, "integer": 5} and p["counts"] == {"10.5": 3, "7": 2}


def test_sufficiency_judge_first_then_double_check(monkeypatch):
    m = {"mappings": [{"target": "PolStakes.Gender", "csv_column": "gender", "csv_format": "text"}],
         "data_quality_issues": [{"column": "gender", "issue": "inconsistent types across rows"},
                                 {"column": "ghost", "issue": "y"}]}
    ctx = {**CTX, "field_desc": "FD-TEXT", "db_schema": "DB-TEXT"}
    r = mapping.Schemamatch_context_Sufficiency(m, ctx)  # no judge: profiler counts + double-check only
    got = {x["key"]: x for x in r["results"]}
    assert not r["judged"] and r["score"] is None and got["amount"]["Variations"] == [{"decimal": 15}, {"integer": 5}]
    assert got["gender"]["double_check"].startswith("issue not backed") and got["ghost"]["double_check"] == "unknown column"
    seen = {}

    def judge(system, user):
        seen["user"] = user
        return json.dumps({"columns": [
            {"column": "amount", "variations": {"decimal": 15, "integer": 5}, "sufficient": True, "target": None},
            {"column": "gender", "variations": {"text": 100}, "sufficient": False, "missing": "allowed codes",
             "target": "PolStakes.Gender"}]})
    r = mapping.Schemamatch_context_Sufficiency(m, ctx, judge)
    assert all(x in seen["user"] for x in ("FD-TEXT", "DB-TEXT", "column: gender", '"gender": {"target"'))
    assert "RULES" not in seen["user"]  # the judge gets only what the mapper got
    got = {x["key"]: x for x in r["results"]}
    assert got["amount"]["scores"] == {"variations": 1.0, "target": 1.0, "sufficient": 1.0}  # null target = unmapped
    assert got["gender"]["scores"] == {"variations": 1.0, "target": 1.0, "sufficient": 0.0}
    assert r["insufficient"] == ["gender"] and got["city"].get("score") is None  # judge skipped city


def test_type_variations_judge_first_then_mapper_check(monkeypatch):
    monkeypatch.setattr(mapping, "_source_chunks", lambda: {})
    monkeypatch.setattr(mapping, "target_fields", lambda: ["PolStakes.Gender", "PolStakes.Address", "PolMaster.Term"])
    monkeypatch.setattr(mapping, "allowed_values", lambda f: {"M", "F", "T"} if f.endswith("Gender") else set())
    monkeypatch.setattr(mapping, "db_type", lambda f: {"PolStakes.Address": "integer"}.get(f, "text"))
    m = {"mappings": [{"target": "PolStakes.Gender", "csv_column": "gender"}], "unmapped_csv_columns": ["city"]}
    r = mapping.type_variations(m, CTX)  # no judge: name + content rules over every column
    assert r["UnAligned"] == [{"gender": "PolStakes.Gender"}]  # 61% not M/F/T
    assert r["details"][0]["mapper"].startswith("mapper MAPPED it")
    judge = lambda s, u: ('{"UnAligned": [{"column": "city", "target": "PolStakes.Address", "why": "names vs numbers"},'  # noqa: E731
                          ' {"column": "nope", "target": "PolStakes.Address"}]}')
    r = mapping.type_variations(m, CTX, judge)
    assert r["UnAligned"] == [{"city": "PolStakes.Address"}]  # judge's list only, unknown column dropped
    d = r["details"][0]
    assert d["by"] == "judge" and d["mapper"] == "mapper left it unmapped" and "text" in d["code_check"]


@pytest.fixture
def count_dump(tmp_path, monkeypatch):
    cd = tmp_path / "count_dump.json"
    cd.write_text(json.dumps({"rules": [
        {"target": "PolStakes.StakerCodes.Unique", "value": v, "counts_records_of": "PolStakes"} for v in ("INS", "SPS", "CH")]}))
    rd = tmp_path / "registry_dump.json"
    rd.write_text(json.dumps({"rules": {"PolMaster.PolicyStatus": {}, "PolStakes.Gender": {}}}))
    for mod in (rules, agent2, common):
        monkeypatch.setattr(mod, "COUNT_DUMP", cd, raising=False)
        monkeypatch.setattr(mod, "REGISTRY_DUMP", rd, raising=False)
    monkeypatch.setattr(rules, "target_fields", lambda: ["PolStakes.StakerCodes.Unique", "PolMaster.PolicyStatus"])
    return cd


INS = {"id": "ins", "rule": "Exactly one INS stakeholder per policy", "fields": ["PolStakes.StakerCodes.Unique"],
       "check": {"op": "eq", "args": [{"fn": "count_values", "args": {"field": "PolStakes.StakerCodes.Unique", "value": "INS"}}, 1]}}


def test_rules_deviation_and_violation(count_dump):
    entries = [{**INS, "context": "keep the older INS, delete the other INS with delete_records"},
               {**INS, "id": "dev", "context": "if INS > 1 delete every CH staker too"},
               {**INS, "id": "unrel", "context": "make sure the language is English"},
               {**INS, "id": "kill", "context": "if PolicyType is TL, delete the policy record"},
               {**INS, "id": "safe", "context": "remove the INS where PolMaster.PolicyStatus is not Active. Check policy type"}]
    dev, viol = rules.evaluate(None, "rules_t", None, entries)  # code verdicts
    assert dev["context_feedback"] == [{"context ins": "Good"}, {"context dev": "Bad"}, {"context unrel": "Unrelated"},
                                       {"context kill": "Violation"}, {"context safe": "Good"}]
    assert viol["context_feedback"] == [{"context kill": "Violation"}]
    seen = {}

    def judge(s, u):
        seen["user"] = u
        return '{"ins": {"verdict": "Bad", "why": "stub"}, "dev": {"verdict": "maybe"}}'
    dev, viol = rules.evaluate(judge, "rules_t", None, entries[:2])
    assert '"code_check": {"verdict": "Bad"' in seen["user"]  # the code findings go to the judge as hints
    assert dev["context_feedback"] == [{"context ins": "Bad"}, {"context dev": "Bad"}]  # invalid verdict -> code
    assert [d["by"] for d in dev["details"]] == ["judge", "code"] and viol["context_feedback"] == []


STAKES = [{"record": 0, "values": {"StakerName": "A", "StakerStatus": "active", "Gender": "M", "StakerCodes.Unique": "INS"}},
          {"record": 1, "values": {"StakerName": "B", "StakerStatus": "removed", "Gender": "M", "StakerCodes.Unique": "INS"}},
          {"record": 2, "values": {"StakerName": "C", "StakerStatus": "active", "Gender": "F", "StakerCodes.Unique": "CH"}}]
TRACES = {"tr1": {
    "inputs": {"units": {"1": "K1"}, "rules": "RULES-TEXT", "count_rules": "COUNT-TEXT",
               "context": "CONTEXT FROM THE REVIEWER ..."},
    "tools": [{"name": "get_units", "inputs": {"keys": ["K1", "K2"]},
               "outputs": {"units": {"K1": {"PolMaster": {"PolicyStatus": "Lapsed"}, "PolStakes": STAKES}}}},
              {"name": "count_values", "inputs": {"key": "K1", "field": "PolStakes.StakerCodes.Unique"}, "outputs": {}},
              {"name": "delete_records", "inputs": {"key": "K1", "table": "PolStakes"}, "outputs": {}},
              {"name": "update_record", "inputs": {"key": "K1", "field": "PolStakes.Gender", "record": 1}, "outputs": {}},
              {"name": "date_status", "inputs": {"date": "2020-01-01"}, "outputs": {}}]}}


def _run_files(tmp: Path):
    """A review file whose unit points at trace tr1, and a fake LangSmith fetch for it."""
    runs = tmp / "runs"
    runs.mkdir()
    (runs / "llm_review_R1.json").write_text(json.dumps({"units": [{"unit_id": 1, "key": "K1",
        "thread_id": "agent2_R1", "trace_id": "tr1", "conversions": [{"x": 1}], "suggestions": [], "count_decisions": [
            {"table": "PolStakes", "record": 0, "field": "__delete__", "reason": "policy lapsed: drop the active INS"}]}]}))
    return runs, TRACES.__getitem__


def test_agent2_evaluators(tmp_path, count_dump):
    data = agent2.load("R1", *_run_files(tmp_path))
    assert data["thread_id"] == "agent2_R1" and data["trace_id"] == "tr1"
    s = agent2.agent2_stats(data)
    assert s["R1"] == [{"K1": [{"A": 1, "B": 1, "C": 0}]}]
    t = agent2.agent2_toolstats(data)  # from the tool runs of the trace
    assert t["R1"] == [{"K1": [{"get": 1, "count": 1, "delete": 1, "update": 1}]}, {"K2": [{"get": 1}]},
                       {"(no unit)": [{"date": 1}]}]
    assert t["total_calls"] == 5 and t["per_call"][0]["trace_id"] == "tr1"
    c = agent2.related_tables_choices(data)  # records as Agent2 read them (get_units in the trace)
    assert c["Reason"] == [{"K1": ["PolStakes had duplicate records of type <PolStakes.StakerCodes.Unique=INS> "
                                   "and this one had <PolStakes.StakerStatus=active>"]}]


def test_agent2_evals_need_langsmith(tmp_path, monkeypatch):
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    runs, _ = _run_files(tmp_path)
    with pytest.raises(RuntimeError, match="LangSmith"):
        agent2.load("R1", runs)  # no fallback to session logs


def test_tracing_off_is_a_noop(monkeypatch, tmp_path):
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    assert not tracing.enabled()
    obj = object()
    assert tracing.client(obj) is obj
    with tracing.trace("x", "t") as rt:
        assert rt is None
    assert tracing.feedback("id", "k", {"a": 1}) is False
    monkeypatch.setattr(common, "RESULTS", tmp_path)
    p = common.save_result({"evaluation": "Agent2Stats", "thread_id": "agent2_R1", "x": 1})
    common.save_result({"evaluation": "Agent2Toolstats", "thread_id": "agent2_R1"})
    assert set(json.loads(p.read_text())) == {"Agent2Stats", "Agent2Toolstats"}


def test_agent2_choices_judged_on_what_agent2_was_sent(tmp_path, count_dump):
    data = agent2.load("R1", *_run_files(tmp_path))
    seen = {}

    def judge(system, user):
        seen["user"] = user
        return ('{"deletions": [{"table": "PolStakes", "record": 0, "verdict": "questionable", "reason": '
                '"PolStakes had duplicate records of type <PolStakes.StakerCodes.Unique=INS> and it was first hence picked"}]}')
    c = agent2.related_tables_choices(data, judge)
    assert all(x in seen["user"] for x in ("RULES-TEXT", "COUNT-TEXT", "CONTEXT FROM THE REVIEWER", '"StakerName": "A"'))
    assert c["Reason"] == [{"K1": ["PolStakes had duplicate records of type <PolStakes.StakerCodes.Unique=INS> "
                                   "and it was first hence picked"]}]
    d = c["details"][0]
    assert d["by"] == "judge" and d["verdict"] == "questionable" and "StakerStatus=active" in d["observed"]
    assert c["verdicts"] == {"questionable": 1} and c["score"] == 0.0
    c = agent2.related_tables_choices(data, lambda s, u: 1 / 0)  # judge fails: code reasons stay
    assert c["details"][0]["by"] == "code" and c["score"] is None


def test_judge_settings_from_evals_env(tmp_path):
    from Evals import llm
    env = tmp_path / ".env"
    env.write_text("HUGGINGFACEHUB_API_TOKEN=t\nHF_MODEL_ID=org/model\nHF_PROVIDER=novita\nEVALS_MAX_TOKENS=900\n")
    cfg = llm.load_settings(env)
    assert cfg.hf_model == "org/model:novita" and cfg.max_tokens == 900 and cfg.temperature == 0
    assert llm.load_settings(tmp_path / "missing").hf_token == ""
