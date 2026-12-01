"""Write a saved plan for a config on disk, for the service command tests."""

from __future__ import annotations

from pathlib import Path

from flow_helpers import make_plan

from autobot_flow.spec.config import WorkflowConfig


def write_plan(config: WorkflowConfig, root: Path, tools: list[str]) -> None:
    plan = make_plan(config, tools)
    (root / "autobot.plan.json").write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
