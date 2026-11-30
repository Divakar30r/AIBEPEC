"""Agent2 with 'context from the reviewer' and tool calling - every LLM call is MOCKED; nothing leaves the machine.

    uv run python -m pytest LLMEffects/test_agent2_tools.py -q        (from MultiAgent/)
"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

HERE = Path(__file__).resolve().parent


@pytest.fixture(scope="module")
def mods():
    """review / llm / settings from LLMEffects (DataGenerator has a 'settings' module too)."""
    names = ("settings", "llm", "review", "prompts", "context", "feedback", "masking")
    saved = {k: sys.modules.pop(k) for k in names if k in sys.modules}
    sys.path.insert(0, str(HERE))
    try:
        review = importlib.import_module("review")
        review.LOG_DIR = Path(__import__("tempfile").mkdtemp(prefix="agent2_test_logs_"))  # never the real logs/
        yield SimpleNamespace(review=review, llm=sys.modules["llm"], cfg=sys.modules["settings"].load_settings())
    finally:
        sys.path.remove(str(HERE))
        for k in names:
            sys.modules.pop(k, None)
        sys.modules.update(saved)


UNITS = [{"unit_id": 3, "key": "K3", "halted_before_level": 2, "violations": [], "draft": {
    "PolMaster": {"PolicyNumber": "K3", "PolicyType": "CI"},
    "PolStakes": [{"PolicyNumber": "K3", "StakerName": "Secret A", "StakerCodes.Unique": "INS"},
                  {"PolicyNumber": "K3", "StakerName": "Secret B", "StakerCodes.Unique": "INS"}]}}]
CTX_ITEM = {"id": "one-ins", "rule": "exactly one INS per policy",
            "context": "If two INS: propose delete_records for the second one",
            "check": {"op": "eq", "args": [{"fn": "count_values", "args": {"field": "PolStakes.StakerCodes.Unique", "value": "INS"}}, 1]}}
BASE = {"rules": "{}", "count_rules": "[]", "field_desc": "(none)", "blocked": "(none)"}
REPLY = json.dumps({"units": {"3": {"conversions": [], "count_decisions": [], "suggestions": []}}})


def test_no_context_means_todays_prompt_and_no_tools(mods):
    with patch.object(mods.review, "ask", return_value=REPLY) as ask, patch.object(mods.review, "ask_tools") as tools:
        mods.review._call(UNITS, dict(BASE), mods.cfg, "", False, {"run_id": "t", "round": 1})
    user = ask.call_args.args[1]
    assert "CONTEXT FROM THE REVIEWER" not in user and "(none)\n\nUNITS" in user  # unchanged layout
    tools.assert_not_called()


def test_tools_bind_the_unit_and_deletes_become_count_decisions(mods):
    seen = {}

    def fake_ask_tools(system, user, cfg, schemas, run_tool, max_rounds=4):
        seen["user"], seen["names"] = user, {s["function"]["name"] for s in schemas}
        req = {s["function"]["name"]: s["function"]["parameters"]["required"] for s in schemas}
        seen["unit_id_required"] = all("key" in req[n] for n in mods.review.UNIT_TOOLS) and "key" not in req["date_status"]
        seen["count"] = run_tool("count_values", {"key": "K3", "field": "PolStakes.StakerCodes.Unique", "value": "INS"})
        seen["names_read"] = run_tool("get_values", {"key": "K3", "field": "PolStakes.StakerName"})
        seen["delete"] = run_tool("delete_records", {"key": "K3", "table": "PolStakes",
                                                     "where": [{"StakerCodes.Unique": "INS"}, {"PolicyNumber": "K3"}]})
        seen["bad_unit"] = run_tool("count_values", {"key": "K99", "field": "PolStakes.StakerName"})
        return REPLY, [{"name": "count_values"}]

    ctx = {**BASE, "_context_items": [CTX_ITEM], "_tools": True}
    with patch.object(mods.review, "ask_tools", side_effect=fake_ask_tools), patch.object(mods.review, "ask") as ask:
        answers = mods.review._call(UNITS, ctx, mods.cfg, "", False, {"run_id": "t", "round": 1})
    ask.assert_not_called()
    assert "CONTEXT FROM THE REVIEWER" in seen["user"] and "one-ins" in seen["user"] and "call the tools" in seen["user"]
    assert {"delete_records", "count_values", "date_difference", "pincode_lookup", "get_units", "update_record"} <= seen["names"]
    assert seen["unit_id_required"]
    assert '"violations": []' in seen["user"] and '"draft"' not in seen["user"]  # tools on: violations only
    assert seen["count"] == {"count": 2}
    assert seen["names_read"]["values"] == [None, None]  # masked StakerName withheld from the tools too
    assert "every" in seen["delete"]["error"]  # both INS = every related record: refused
    assert "error" in seen["bad_unit"]
    assert answers["3"]["count_decisions"] == []
    assert len(UNITS[0]["draft"]["PolStakes"]) == 2  # nothing deleted by the tool itself


def test_no_fallback_a_tool_failure_is_an_error(mods):
    ctx = {**BASE, "_context_items": [CTX_ITEM], "_tools": True}
    with patch.object(mods.review, "ask_tools", side_effect=mods.llm.ToolsUnsupported("no tools")), \
            patch.object(mods.review, "ask") as ask:
        with pytest.raises(mods.llm.ToolsUnsupported):
            mods.review._call(UNITS, ctx, mods.cfg, "", False, {"run_id": "t", "round": 1})
    ask.assert_not_called()  # no second call with the drafts


def test_tools_on_without_context_entries(mods):
    seen = {}

    def fake(system, user, cfg, schemas, run_tool, max_rounds=4):
        seen["user"] = user
        return REPLY, []
    with patch.object(mods.review, "ask_tools", side_effect=fake):
        mods.review._call(UNITS, {**BASE, "_tools": True}, mods.cfg, "", False, {"run_id": "t", "round": 1})
    assert "CONTEXT FROM THE REVIEWER" not in seen["user"] and "get_units" in seen["user"] and '"draft"' not in seen["user"]


def test_context_without_tools_gets_facts(mods):
    ctx = {**BASE, "_context_items": [CTX_ITEM], "_tools": False}
    with patch.object(mods.review, "ask", return_value=REPLY) as ask:
        mods.review._call(UNITS, ctx, mods.cfg, "", False, {"run_id": "t", "round": 1})
    assert "unit 3: one-ins BROKEN" in ask.call_args.args[1]


class _Client:
    """Fake OpenAI client: first reply asks for a tool, second answers."""
    def __init__(self, *a, **k):
        self.n = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.sent = []

    def create(self, **kw):
        self.sent.append(kw)
        self.n += 1
        if self.n == 1:
            call = SimpleNamespace(id="c1", function=SimpleNamespace(name="count_values", arguments='{"x": 1}'))
            msg = SimpleNamespace(content="", tool_calls=[call])
        else:
            msg = SimpleNamespace(content="done", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")])


def test_ask_tools_loop(mods):
    fake = _Client()
    with patch.object(mods.llm, "OpenAI", return_value=fake):
        text, calls = mods.llm.ask_tools("s", "u", mods.cfg, [{"type": "function", "function": {"name": "count_values"}}],
                                         lambda name, args: {"count": 2, "args": args})
    assert text == "done" and calls[0]["result"] == {"count": 2, "args": {"x": 1}}
    roles = [m["role"] for m in fake.sent[1]["messages"]]
    assert "tools" in fake.sent[0] and roles[:4] == ["system", "user", "assistant", "tool"]
    assert len(fake.sent) == 3 and "tools" not in fake.sent[2]  # "done" had no JSON: asked once more, no tools



def test_agent2_own_delete_decision_wins(mods):
    """Agent2 keeps record 0 and drops record 1 itself; its broad delete_records(where) matched both."""
    def fake(system, user, cfg, schemas, run_tool, max_rounds=4):
        r = run_tool("delete_records", {"key": "K3", "table": "PolStakes", "where": [{"StakerCodes.Unique": "INS"}]})
        assert "every" in r["error"]  # would empty the table: refused
        return json.dumps({"units": {"3": {"conversions": [], "suggestions": [], "count_decisions": [
            {"table": "PolStakes", "record": 1, "field": "__delete__", "to": None, "reason": "keep the first INS"}]}}}), []
    ctx = {**BASE, "_context_items": [CTX_ITEM], "_tools": True}
    with patch.object(mods.review, "ask_tools", side_effect=fake):
        answers = mods.review._call(UNITS, ctx, mods.cfg, "", False, {"run_id": "t", "round": 1})
    assert [c["record"] for c in answers["3"]["count_decisions"]] == [1]  # record 0 is NOT deleted


def test_session_log_shows_what_agent2_got(mods, tmp_path, monkeypatch):
    monkeypatch.setattr(mods.review, "LOG_DIR", tmp_path)
    cfg = mods.cfg.__class__(**{**mods.cfg.__dict__, "session_log": True})
    ctx = {**BASE, "_context_items": [CTX_ITEM], "_tools": True}
    with patch.object(mods.review, "ask_tools", return_value=(REPLY, [])):
        mods.review._call(UNITS, ctx, cfg, "", False, {"run_id": "t", "round": 1})
    log = json.loads(next(tmp_path.glob("session_*.json")).read_text(encoding="utf-8"))
    assert log["context_rules"] == ["one-ins"] and log["tools_offered"] is True
    assert "CONTEXT FROM THE REVIEWER" in log["context_sent"] and "one-ins" in log["context_sent"]


def test_deleting_every_related_record_is_a_conflict_and_counts_still_apply(mods):
    draft = UNITS[0]["draft"]
    _, conflicts = mods.review._apply(draft, [{"table": "PolStakes", "record": 0, "field": "__delete__"},
                                              {"table": "PolStakes", "record": 1, "field": "__delete__"}])
    assert any("every PolStakes record" in c for c in conflicts)
    import json as _j
    count_dump = _j.loads(mods.cfg.count_dump.read_text(encoding="utf-8"))
    sys.path.insert(0, str(HERE.parent / "DAGRegistry"))
    from load_rules import load_rules
    empty = {"PolMaster": dict(draft["PolMaster"]), "PolStakes": []}
    left = mods.review._validate(empty, load_rules(), count_dump, draft)
    assert any(v["kind"] == "count" and v["value"] == "INS" for v in left)  # 0 INS breaks 'exactly 1'


class _EmptyClient(_Client):
    def create(self, **kw):
        return SimpleNamespace(choices=None, error={"message": "context too long"})


def test_reply_without_choices_is_retried_then_raises(mods, monkeypatch):
    monkeypatch.setattr(mods.llm, "RETRIES", 1)
    monkeypatch.setattr(mods.llm.time, "sleep", lambda s: None)
    with patch.object(mods.llm, "OpenAI", return_value=_EmptyClient()):
        with pytest.raises(mods.llm.EmptyReply, match="context too long"):
            mods.llm.ask_tools("s", "u", mods.cfg, [], lambda n, a: {})
    ctx = {**BASE, "_context_items": [CTX_ITEM], "_tools": True}
    with patch.object(mods.review, "ask_tools", side_effect=mods.llm.EmptyReply("no choices")):
        with pytest.raises(mods.llm.EmptyReply):  # no fallback review without tools
            mods.review._call(UNITS, ctx, mods.cfg, "", False, {"run_id": "t", "round": 1})


@pytest.mark.parametrize("tools_on, expected", [(True, [[0, 1, 2], [3, 4, 5], [6]]), (False, [[0, 1, 2, 3, 4, 5, 6]])])
def test_fewer_units_per_call_when_tools_are_on(mods, tmp_path, tools_on, expected):
    units = [{**UNITS[0], "unit_id": i, "key": f"K{i}", "status": "needs_review", "attempts": 0} for i in range(7)]
    run = tmp_path / "run_b.json"
    run.write_text(json.dumps({"run_id": "b", "units": units, "levels": []}), encoding="utf-8")
    calls = []

    def fake_call(part, ctx, cfg, note, show, meta):
        calls.append([u["unit_id"] for u in part])
        return {str(u["unit_id"]): {"conversions": [], "count_decisions": [], "suggestions": []} for u in part}
    cfg = mods.cfg.__class__(**{**mods.cfg.__dict__, "tool_batch_size": 3, "max_rounds": 1})
    with patch.object(mods.review, "_call", side_effect=fake_call), \
            patch.object(mods.review, "_context", return_value=([CTX_ITEM], tools_on)):
        mods.review.review(run, cfg)
    assert calls == expected



def test_tool_delete_reports_original_record_numbers(mods):
    """Records are numbered as Agent2 was given them, even after an earlier delete shifted the list."""
    stakes = UNITS[0]["draft"]["PolStakes"] + [{"PolicyNumber": "K3", "StakerName": "C", "StakerCodes.Unique": "SPS"},
                                               {"PolicyNumber": "K3", "StakerName": "D", "StakerCodes.Unique": "CH"}]
    units = [{**UNITS[0], "draft": {**UNITS[0]["draft"], "PolStakes": stakes}}]

    def fake(system, user, cfg, schemas, run_tool, max_rounds=4):
        a = run_tool("delete_records", {"key": "K3", "table": "PolStakes", "where": [{"StakerCodes.Unique": "SPS"}]})
        b = run_tool("delete_records", {"key": "K3", "table": "PolStakes", "where": [{"StakerCodes.Unique": "CH"}]})
        assert a["deleted"] == [2] and b["deleted"] == [3] and b["records_left"] == 2
        return REPLY, []
    ctx = {**BASE, "_context_items": [CTX_ITEM], "_tools": True}
    with patch.object(mods.review, "ask_tools", side_effect=fake):
        answers = mods.review._call(units, ctx, mods.cfg, "", False, {"run_id": "t", "round": 1})
    assert [(c["record"], c["field"]) for c in answers["3"]["count_decisions"]] == [(2, "__delete__"), (3, "__delete__")]
    assert len(units[0]["draft"]["PolStakes"]) == 4  # the run's unit is changed only when B is applied


def test_to_delete_is_one_deletion_merged_with_the_tool(mods):
    answers = {"7": {"count_decisions": [
        {"table": "PolStakes", "record": 1, "field": "StakerCodes.Unique", "from": "INS", "to": "__delete__", "reason": "surplus"},
        {"table": "PolStakes", "record": 0, "field": "Gender", "from": "M", "to": "F"}]}}
    mods.review._normalize_deletes(answers)
    mods.review._merge_deletes(answers, {"7": [{"table": "PolStakes", "records": [1], "where": [{"x": 1}]}]})
    cds = answers["7"]["count_decisions"]
    assert [(c["record"], c["field"], c["to"]) for c in cds] == [(1, "__delete__", None), (0, "Gender", "F")]
    assert cds[0]["reason"] == "surplus"  # Agent2's own decision kept, the tool's duplicate not added


def test_update_record_becomes_a_decision_and_shows_violations(mods):
    units = [{**UNITS[0], "violations": [{"kind": "field", "table": "PolStakes", "record": 1, "field": "StakerCodes.Unique"},
                                         {"kind": "count", "table": "PolStakes", "record": None, "field": "StakerCodes.Unique"}]}]
    seen = {}

    def fake(system, user, cfg, schemas, run_tool, max_rounds=4):
        seen["units"] = run_tool("get_units", {"keys": ["K3"]})
        seen["a"] = run_tool("update_record", {"field": "PolStakes.StakerCodes.Unique", "key": "K3", "value": "SPS", "record": 1})
        seen["b"] = run_tool("update_record", {"field": "PolMaster.PolicyType", "key": "K3", "value": "AC"})  # no violation
        seen["c"] = run_tool("update_record", {"field": "PolStakes.StakerCodes.Unique", "key": "K3", "value": "CH", "record": 0})
        seen["count"] = run_tool("count_values", {"key": "K3", "field": "PolStakes.StakerCodes.Unique", "value": "INS"})
        return REPLY, []
    ctx = {**BASE, "_context_items": [CTX_ITEM], "_tools": True, "_registry": object(), "_count_dump": None}
    with patch.object(mods.review, "ask_tools", side_effect=fake), \
            patch.object(mods.review, "_validate", return_value=[{"kind": "field", "why": "stub"}]) as val:
        answers = mods.review._call(units, ctx, mods.cfg, "", False, {"run_id": "t", "round": 1})
    assert "StakerName" not in seen["units"]["units"]["K3"]["PolStakes"][0]["values"]  # masked never leaves
    assert seen["a"]["violations_after"] == [{"kind": "field", "why": "stub"}] and seen["count"] == {"count": 0}
    assert "no reported violation" in seen["b"]["error"] and "suggestions (C)" in seen["b"]["error"]  # C: human, UI
    full = val.call_args.args[0]  # Agent1's check ran on the FULL draft (masked fields back) with the change
    assert full["PolStakes"][1]["StakerName"] == "Secret B" and full["PolStakes"][1]["StakerCodes.Unique"] == "SPS"
    a = answers["3"]
    assert [(c["field"], c["to"]) for c in a["conversions"]] == [("StakerCodes.Unique", "SPS")]  # had a field violation
    assert [(c["record"], c["field"], c["to"]) for c in a["count_decisions"]] == [(0, "StakerCodes.Unique", "CH")]  # B
    assert len(UNITS[0]["draft"]["PolStakes"]) == 2 and UNITS[0]["draft"]["PolMaster"]["PolicyType"] == "CI"


def test_own_decision_wins_over_update(mods):
    answers = {"3": {"conversions": [{"table": "PolStakes", "record": 1, "field": "Gender", "to": "F"}]}}
    mods.review._merge_updates(answers, {"3": [
        {"key": "K3", "table": "PolStakes", "record": 1, "field": "Gender", "from": "M", "to": "T"},
        {"key": "K3", "table": "PolStakes", "record": 0, "field": "Gender", "from": "M", "to": "F"},
        {"key": "K3", "table": "PolStakes", "record": 0, "field": "Gender", "from": "F", "to": "T"},
        {"key": "K3", "table": "PolMaster", "record": None, "field": "EffectiveDate", "from": "a", "to": "b"}]},
        {"3": [{"kind": "field", "table": "PolStakes", "record": 1, "field": "Gender"},
               {"kind": "field", "table": "PolStakes", "record": 0, "field": "Gender"}]})
    assert answers["3"]["conversions"] == [{"table": "PolStakes", "record": 1, "field": "Gender", "to": "F"},
                                           {"table": "PolStakes", "record": 0, "field": "Gender", "from": "M", "to": "T",
                                            "reason": "update_record"}]
    assert "count_decisions" not in answers["3"]  # EffectiveDate had no violation: dropped, never applied


class _Scripted:
    """Fake OpenAI client replying from a script: ("tool", name) or ("text", content)."""
    def __init__(self, script):
        self.script, self.sent = list(script), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.sent.append(kw)
        kind, val = self.script.pop(0)
        calls = [SimpleNamespace(id=f"c{len(self.sent)}", function=SimpleNamespace(name=val, arguments="{}"))] \
            if kind == "tool" else None
        msg = SimpleNamespace(content="" if kind == "tool" else val, tool_calls=calls)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")])


def test_tool_rounds_end_with_a_json_answer(mods):
    c = _Scripted([("tool", "a"), ("tool", "b"), ("text", '{"units": {}}')])
    with patch.object(mods.llm, "OpenAI", return_value=c):
        text, calls = mods.llm.ask_tools("s", "u", mods.cfg, [{"x": 1}], lambda n, a: {}, max_rounds=2)
    assert text == '{"units": {}}' and len(calls) == 2
    assert "tools" not in c.sent[2] and c.sent[2]["messages"][-1]["content"] == mods.llm.FINAL_NUDGE
    c = _Scripted([("text", "I checked everything, all fine."), ("text", '{"units": {}}')])  # prose -> asked for JSON
    with patch.object(mods.llm, "OpenAI", return_value=c):
        text, _ = mods.llm.ask_tools("s", "u", mods.cfg, [{"x": 1}], lambda n, a: {}, max_rounds=4)
    assert text == '{"units": {}}' and len(c.sent) == 2
    assert c.sent[1]["messages"][-1]["content"] == mods.llm.JSON_NUDGE and "tools" not in c.sent[1]


def test_plain_ask_retries_a_reply_without_choices_then_raises(mods, monkeypatch):
    """compile / Recheck / the no-tools review use ask(): a reply without choices must not crash with a TypeError."""
    monkeypatch.setattr(mods.llm, "RETRIES", 1)
    monkeypatch.setattr(mods.llm.time, "sleep", lambda s: None)
    with patch.object(mods.llm, "OpenAI", return_value=_EmptyClient()):
        with pytest.raises(mods.llm.EmptyReply, match="context too long"):
            mods.llm.ask("s", "u", mods.cfg)


def test_reply_keyed_by_unit_key_is_mapped_to_unit_id(mods):
    """Run 20261130_215248: Agent2 answered {"WED575AL": {...}} - its C) suggestion must not be lost."""
    reply = json.dumps({"units": {"K3": {"conversions": [], "count_decisions": [], "suggestions": [
        {"table": "PolMaster", "record": None, "field": "PolMaster.EffectiveDate", "current": "2022-11-07",
         "suggested": "2022-08-18", "reason": "81 days after SystemDate"}]}}})
    ctx = {**BASE, "_tools": True}
    with patch.object(mods.review, "ask_tools", return_value=(reply, [])):
        answers = mods.review._call(UNITS, ctx, mods.cfg, "", False, {"run_id": "t", "round": 1})
    assert list(answers) == ["3"]
    assert answers["3"]["suggestions"][0]["field"] == "EffectiveDate"  # "PolMaster.EffectiveDate" -> field name
