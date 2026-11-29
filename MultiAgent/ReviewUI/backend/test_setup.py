"""Setup tab API: rule programs moderation + test on a run, one-time step jobs. Temp files only - the real
rule_programs.json, mapping.json and dumps are never written. No LLM / DB calls.

    uv run python -m pytest ReviewUI/backend/test_setup.py -q        (from MultiAgent/)
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="reviewui_setup_"))
RUNS = Path(os.environ.setdefault("REVIEWUI_RUNS_DIR", str(TMP)))  # shared with test_api when run together
os.environ["RULE_PROGRAMS_PATH"] = str(TMP / "rule_programs.json")
os.environ.setdefault("LLMFEEDBACK_PATH", str(TMP / "LLMfeedback.json"))

from fastapi.testclient import TestClient  # noqa: E402

import ReviewUI.backend.main as api  # noqa: E402
import ReviewUI.backend.setup as setup_api  # noqa: E402

client = TestClient(api.app)


@pytest.fixture(autouse=True)
def own_programs_file(monkeypatch, tmp_path):
    """Each test gets an empty rule_programs.json of its own (other test modules use the same env var)."""
    monkeypatch.setenv("RULE_PROGRAMS_PATH", str(tmp_path / "rule_programs.json"))

EFF = {
    "id": "eff-10", "rule": "EffectiveDate = SystemDate - 10", "fields": ["PolMaster.EffectiveDate"],
    "check": {"op": "eq", "args": [{"fn": "date_difference", "args": {
        "date": {"get": "PolMaster.EffectiveDate"}, "other": {"get": "PolMaster.SystemDate"}}}, 10]},
    "fix": {"set": "PolMaster.EffectiveDate",
            "to": {"fn": "date_difference", "args": {"date": {"get": "PolMaster.SystemDate"}, "days": -10}}},
}


def test_programs_roundtrip_and_guard():
    assert client.get("/api/programs").json()["programs"] == []
    bad = {"id": "bad", "status": "approved", "check": {"fn": "nope"}}
    talked = [{"outcome": "accepted"}]  # discussed with the LLM (Recheck) and accepted; EFF has a concrete fix
    out = client.put("/api/programs", json=[{**EFF, "status": "approved", "history": talked}, bad]).json()
    by = {p["id"]: p for p in out["programs"]}
    assert by["eff-10"]["status"] == "approved" and by["eff-10"]["errors"] == []
    assert by["bad"]["status"] == "draft" and by["bad"]["errors"]  # broken program never stays approved
    assert by["eff-10"]["stale"] is True  # saved without a dump_version
    assert client.put("/api/programs", json=[EFF, EFF]).status_code == 400  # duplicate id


IMPLIED = ["PolMaster.PolicyStatus", "PolStakes.StakerStatus"]  # a pair the dump does not relate


def test_merge_keeps_human_decisions():
    from Tools import programs
    eff = {**EFF, "fields": IMPLIED}
    programs.save([{**eff, "status": "approved", "dump_version": programs.dump_version()},
                   {"id": "old-draft", "check": True, "fields": IMPLIED}])
    stats = programs.merge_compiled([{**eff, "rule": "changed"}, {"id": "old-draft", "check": False, "fields": IMPLIED},
                                     {"id": "new-one", "check": True, "fields": IMPLIED},
                                     {"id": "lang", "check": True, "fields": ["PolMaster.JurisdictionState", "PolMaster.Language"]}])
    assert stats == {"added": 1, "replaced": 1, "kept": 1, "skipped_covered": 1}  # 'lang' is in the rules
    by = {p["id"]: p for p in programs.view()["programs"]}
    assert by["eff-10"]["rule"] == EFF["rule"] and by["eff-10"]["status"] == "approved"
    assert by["new-one"]["status"] == "draft" and by["new-one"]["stale"] is False
    assert [p["id"] for p in programs.approved()] == ["eff-10"]


def test_program_on_run():
    run = {"run_id": "t1", "units": [
        {"unit_id": 1, "key": "A", "status": "completed",
         "draft": {"PolMaster": {"SystemDate": "2020-11-03", "EffectiveDate": "2020-10-24"}, "PolStakes": []}},
        {"unit_id": 2, "key": "B", "status": "needs_review",
         "draft": {"PolMaster": {"SystemDate": "2020-11-03", "EffectiveDate": "2021-09-10"}, "PolStakes": []}},
        {"unit_id": 3, "key": "C", "status": "needs_review",
         "draft": {"PolMaster": {"SystemDate": "bad", "EffectiveDate": "2021-09-10"}, "PolStakes": []}},
    ]}
    (RUNS / "run_t1.json").write_text(json.dumps(run), encoding="utf-8")
    out = client.post("/api/programs/test", json={"program": EFF, "run_id": "t1"}).json()
    assert out["summary"] == {"pass": 1, "fail": 1, "error": 1, "fixes": 1}
    assert out["results"][1]["changes"][0]["to"] == "2020-10-24"
    assert json.loads((RUNS / "run_t1.json").read_text(encoding="utf-8")) == run  # read-only
    assert client.post("/api/programs/test", json={"program": {"check": {"fn": "x"}}, "run_id": "t1"}).json()["errors"]
    assert client.post("/api/programs/test", json={"program": EFF, "run_id": "nope"}).status_code == 404


@pytest.fixture
def fake_steps(monkeypatch):
    script = TMP / "fake_step.py"
    script.write_text("import sys, time\nprint('hello from step')\ntime.sleep(0.3)\nsys.exit(int(sys.argv[1]))\n")
    monkeypatch.setattr(setup_api, "ROOT", TMP)
    monkeypatch.setattr(setup_api, "STEPS", [
        {"id": "good", "label": "g", "help": "", "cwd": ".", "args": [str(script), "0"], "outputs": ["fake_step.py"]},
        {"id": "bad", "label": "b", "help": "", "cwd": ".", "args": [str(script), "3"], "outputs": []}])
    monkeypatch.setattr(setup_api, "_JOBS", {})


def _wait(step: str) -> dict:
    for _ in range(100):
        job = next(s["job"] for s in client.get("/api/setup").json()["steps"] if s["id"] == step)
        if job and job["state"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("step did not finish")


def test_step_jobs(fake_steps):
    assert client.post("/api/setup/good/run").status_code == 200
    assert client.post("/api/setup/bad/run").status_code == 409  # one job at a time
    job = _wait("good")
    assert job["state"] == "ok" and "hello from step" in job["log"]
    assert client.get("/api/setup").json()["steps"][0]["outputs"][0]["exists"] is True
    client.post("/api/setup/bad/run")
    assert _wait("bad")["state"] == "failed"
    assert client.post("/api/setup/nope/run").status_code == 404


def test_mapping_rejects_bad_json(monkeypatch):
    monkeypatch.setattr(setup_api, "MAPPING", TMP / "mapping.json")
    assert client.put("/api/setup/mapping", json={"text": "{not json"}).status_code == 400
    assert client.put("/api/setup/mapping", json={"text": '{"a": 1}'}).json() == {"saved": True}
    assert json.loads(client.get("/api/setup/mapping").json()["text"]) == {"a": 1}


def test_recheck_accept_discard_api(monkeypatch):
    started = {}
    monkeypatch.setattr(setup_api, "_start", lambda key, step: started.update(key=key, step=step) or {"started": key})
    client.put("/api/programs", json=[EFF])
    assert client.post("/api/programs/nope/recheck", json={"feedback": "x"}).status_code == 404
    out = client.post("/api/programs/eff-10/recheck", json={"feedback": "use SystemDate"}).json()
    assert out == {"started": "recheck:eff-10", "samples": 0}
    args = started["step"]["args"]
    assert args[:3] == ["compile_rules.py", "--recheck", "eff-10"]
    assert json.loads(Path(args[4]).read_text(encoding="utf-8"))["feedback"] == "use SystemDate"
    assert client.post("/api/programs/eff-10/accept").status_code == 400  # no proposal yet
    from Tools import programs
    programs.set_proposal("eff-10", {**EFF, "rule": "revised"}, "use SystemDate", [], "why")
    assert client.get("/api/programs").json()["programs"][0]["proposal"]["program"]["rule"] == "revised"
    v = client.post("/api/programs/eff-10/accept").json()
    assert v["programs"][0]["rule"] == "revised" and v["programs"][0]["history"][0]["outcome"] == "accepted"
    assert client.post("/api/programs/eff-10/discard").status_code == 400


def test_field_order_api_follows_approved_programs():
    out = client.get("/api/field-order").json()
    labels = {o["field"]: o["label"] for o in out["order"]}
    assert labels["PolMaster.PolicyType"] == "L0-A" and "PolMaster.ExpirationDate" not in labels
    der = {"id": "exp", "kind": "dependency", "check": None, "fix": None, "rule": "EffectiveDate + Term",
           "derives": {"field": "PolMaster.ExpirationDate", "from": ["PolMaster.EffectiveDate", "PolMaster.Term"]}}
    client.put("/api/programs", json=[{**der, "status": "draft"}])
    assert "PolMaster.ExpirationDate" not in {o["field"] for o in client.get("/api/field-order").json()["order"]}
    from Tools import programs
    programs.save([{**der, "status": "approved"}])  # approved directly (the UI gate is tested separately)
    exp = next(o for o in client.get("/api/field-order").json()["order"] if o["field"] == "PolMaster.ExpirationDate")
    assert exp["derived"] and exp["level"] == 2 and exp["programs"] == ["exp"]
    p = client.get("/api/programs").json()["programs"][0]
    assert p["status"] == "approved" and p["errors"] == [] and p["covered"] is None
    fix = {**EFF, "id": "bad", "fields": IMPLIED, "fix": {"set": "PolMaster.ExpirationDate", "to": "2030-01-01"}}
    programs.save([{**der, "status": "approved"}, fix])
    w = next(x for x in client.get("/api/programs").json()["programs"] if x["id"] == "bad")["warnings"]
    assert any("derived" in x for x in w)


def test_approval_needs_accepted_recheck_and_concrete_fix():
    from Tools import programs
    p = {**EFF, "id": "g", "fields": IMPLIED, "status": "approved"}
    out = client.put("/api/programs", json=[p]).json()["programs"][0]
    assert out["status"] == "draft" and "Recheck" in out["approve_block"]  # never discussed with the LLM
    programs.set_proposal("g", {**EFF, "fix": None}, "fb", [], "why")
    programs.accept("g")  # accepted, but no concrete fix
    out = client.put("/api/programs", json=[{**programs.get("g"), "status": "approved"}]).json()["programs"][0]
    assert out["status"] == "draft" and "concrete fix" in out["approve_block"]
    programs.set_proposal("g", EFF, "fb", [], "why")
    programs.accept("g")  # accepted, with a fix
    out = client.put("/api/programs", json=[{**programs.get("g"), "status": "approved"}]).json()["programs"][0]
    assert out["status"] == "approved" and out["approve_block"] is None


def test_duplicates_are_flagged_and_can_be_ruled_out():
    from Tools import programs
    a = {"id": "rpu-a", "check": True, "fields": IMPLIED}
    b = {"id": "rpu-b", "check": False, "fields": list(reversed(IMPLIED))}
    v = client.put("/api/programs", json=[a, b]).json()["programs"]
    assert {x["id"]: x["similar"] for x in v} == {"rpu-a": ["rpu-b"], "rpu-b": ["rpu-a"]}
    v = client.put("/api/programs", json=[a, {**b, "status": "duplicate"}]).json()["programs"]
    assert next(x for x in v if x["id"] == "rpu-b")["status"] == "duplicate"
    assert all(x["similar"] == [] for x in v)  # ruled out: no longer a candidate
    assert programs.merge_compiled([{**b, "rule": "again"}])["kept"] == 1  # a recompile does not bring it back
