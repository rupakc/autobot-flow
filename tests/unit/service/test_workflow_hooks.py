"""Workflow.create_run, Workflow.forecast and the state_dir option."""

from __future__ import annotations

from pathlib import Path

import pytest
from service_support import ALLOW, Script, call, final, make

from autobot_flow import FlowError, tool


def test_create_run_matches_arun_and_idempotency(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([final("x")]))
    run, created = workflow.create_run(plan=plan, key="k", actor="submit")
    assert created
    assert [r.status for r in workflow.runs()] == ["running"]
    assert workflow.create_run(plan=plan, key="k") == (run, False)
    assert workflow.resume(run).status == "completed"


def test_create_run_without_key_always_creates(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([]))
    first = workflow.create_run(plan=plan)
    second = workflow.create_run(plan=plan)
    assert first[1] and second[1] and first[0] != second[0]


def test_create_run_checks_inputs(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([]), inputs={"who": "a name"})
    with pytest.raises(FlowError, match="missing: who"):
        workflow.create_run(plan=plan)
    with pytest.raises(FlowError, match="not in the config: zzz"):
        workflow.create_run({"who": "x", "zzz": 1}, plan)
    assert workflow.runs() == []


def test_state_dir_changes_only_the_database_location(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([final("x")]), state_dir=tmp_path / "data")
    assert workflow.run(plan=plan).status == "completed"
    assert (tmp_path / "data" / "runs.db").is_file()
    assert not (tmp_path / ".autobot-flow").exists()


def test_forecast_lists_every_planned_tool(tmp_path: Path) -> None:
    @tool
    def send(text: str) -> None: ...

    @tool(effect="read", risk="low")
    def look() -> str:
        return "x"

    workflow, plan = make(tmp_path, Script([call("send", text="x")]), send, look)
    assert workflow.forecast(plan) == {"look": "holds", "send": "holds"}
    allowed, plan2 = make(tmp_path, Script([]), send, rules=ALLOW)
    assert allowed.forecast(plan2) == {"send": "runs"}
