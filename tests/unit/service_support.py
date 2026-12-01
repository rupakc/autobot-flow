"""Builders shared by the service tests: a workflow with fake models and fake tools."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from flow_helpers import Script, call, final, make_plan

from autobot_flow import Workflow
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan

__all__ = ["ALLOW", "Script", "call", "final", "make", "wait_until"]

ALLOW = [{"action": "send", "effect": "allow", "approval": "never"}]


def make(
    tmp_path: Path,
    model: Script,
    *tools: Any,
    steps: Any = None,
    state_dir: Path | None = None,
    **config: Any,
) -> tuple[Workflow, FlowPlan]:
    settings = WorkflowConfig.model_validate({"goal": "Test", **config})
    workflow = Workflow(
        settings, root=tmp_path, tools=tools, models={"default": model}, state_dir=state_dir
    )
    return workflow, make_plan(settings, [t.__name__ for t in tools], steps)


def wait_until(check: Callable[[], bool], seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.01)
