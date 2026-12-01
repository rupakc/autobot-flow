"""Plans shared by the guard tests and the service command tests."""

from __future__ import annotations

from pathlib import Path

from flow_helpers import make_plan

from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.evals import AgentInstructions, AgentModel, StepTask
from autobot_flow.spec.flow import FlowPlan

PLAN = FlowPlan.model_validate(
    {
        "summary": "Answer mail",
        "agents": [
            {"name": "worker", "instructions": "Reply politely.", "tools": ["lookup"]},
            {"name": "checker", "instructions": "Check the reply.", "model": "cheap"},
        ],
        "steps": [
            {"id": "draft", "agent": "worker", "task": "Write a draft."},
            {"id": "final", "agent": "checker", "task": "Check it.", "after": ["draft"]},
        ],
        "result_step": "final",
        "clarifications": {"q": "a"},
        "source": "sha256:abc",
    }
)
TEXT = AgentInstructions(target="agent_instructions", agent="worker")
STEP_TASK = StepTask(target="step_task", step="draft")
MODEL_CHOICE = AgentModel(target="agent_model", agent="worker", options=["default", "cheap"])


def write_plan(config: WorkflowConfig, root: Path, tools: list[str]) -> None:
    """Write a saved plan for a config on disk, for the service command tests."""
    plan = make_plan(config, tools)
    (root / "autobot.plan.json").write_text(
        plan.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
    )
