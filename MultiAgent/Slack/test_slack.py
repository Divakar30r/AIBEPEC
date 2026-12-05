"""No Slack calls: command parsing and the assignments file (temp path).

    uv run python -m pytest Slack -q        (from MultiAgent/)
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

os.environ["SLACK_ASSIGNMENTS_PATH"] = str(Path(tempfile.mkdtemp(prefix="slack_")) / "assignments.json")

from Slack import assignments  # noqa: E402
from Slack.bot import find_policy, parse_assign  # noqa: E402


def test_parse_assign():
    assert parse_assign("Case P1001 assign it to 'CI'") == {"policy": "P1001", "user": None, "name": "CI"}
    assert parse_assign("<@UBOT> case 'POL-7' Assign it to <@U12AB>") == {"policy": "POL-7", "user": "U12AB", "name": None}
    assert parse_assign("Case P1001 assign it to ‘NonCI’")["name"] == "NonCI"
    assert parse_assign("<@UBOT> hello") is None


def test_find_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("REVIEWUI_RUNS_DIR", str(tmp_path))
    (tmp_path / "run_20261130_1.json").write_text(json.dumps({"run_id": "20261130_1", "units": [{"unit_id": 3, "key": "P1"}]}))
    (tmp_path / "run_20261201_1.json").write_text(json.dumps({"run_id": "20261201_1", "units": [{"unit_id": 5, "key": "P1"}]}))
    assert find_policy("P1") == ("20261201_1", 5)  # newest run first
    assert find_policy("NOPE") is None


def test_assignments_roundtrip():
    assignments.assign("R1", 3, "CI")
    assignments.assign("R1", 3, "NonCI")
    assignments.assign("R2", 1, "CI")
    assert assignments.for_run("R1") == {3: "NonCI"}
    assert assignments.for_run("R2") == {1: "CI"}
