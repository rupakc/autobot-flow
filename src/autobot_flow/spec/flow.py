"""The plan that autobot-flow creates, saves and runs."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, JsonValue, field_validator

from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.values import FlowError, FrozenModel, Problem, digest

__all__ = ["AgentSpec", "Effect", "FlowPlan", "Risk", "StepSpec", "check_plan", "plan_source"]

Effect = Literal["read", "change"]
Risk = Literal["low", "high"]


class AgentSpec(FrozenModel):
    """One specialist. ``model`` is a key from the config's ``models``."""

    name: str = Field(min_length=1)
    instructions: str = Field(min_length=1)
    tools: list[str] = Field(default_factory=list)
    model: str = "default"


class StepSpec(FrozenModel):
    """One task for one agent. It starts once every step in ``after`` has finished."""

    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    agent: str
    task: str = Field(min_length=1)
    after: list[str] = Field(default_factory=list)


class FlowPlan(FrozenModel):
    """A team of agents and the steps they follow. ``source`` detects changes to the config."""

    schema_version: int = 1
    summary: str
    agents: list[AgentSpec] = Field(min_length=1)
    steps: list[StepSpec] = Field(min_length=1)
    result_step: str
    clarifications: dict[str, str] = Field(default_factory=dict)
    source: str = ""

    @field_validator("schema_version")
    @classmethod
    def _version_is_one(cls, value: int) -> int:
        if value != 1:
            raise ValueError("only plan version 1 is supported")
        return value


def plan_source(config: WorkflowConfig, mcp_digest: str = "") -> str:
    """A digest of the config fields that shape a plan. Models and autonomy can change freely."""
    data: dict[str, JsonValue] = {
        "goal": config.goal,
        "inputs": dict(config.inputs),
        "outputs": dict(config.outputs),
        "evaluation": list(config.evaluation),
        "tools": list(config.tools),
    }
    if config.mcp:
        data["mcp"] = {name: server.model_dump(mode="json") for name, server in config.mcp.items()}
        data["mcp_pins"] = mcp_digest
    if config.knowledge:
        data["knowledge"] = {source.name: source.description for source in config.knowledge}
    return digest(data)


def check_plan(plan: FlowPlan, *, tools: set[str], models: set[str]) -> None:
    """Raise FlowError listing everything that would stop this plan from running."""
    problems: list[Problem] = []

    def bad(path: str, message: str) -> None:
        problems.append(Problem("E_PLAN", path, message))

    agents = [agent.name for agent in plan.agents]
    steps = [step.id for step in plan.steps]
    if len(set(agents)) != len(agents):
        bad("agents", "agent names must be unique")
    if len(set(steps)) != len(steps):
        bad("steps", "step ids must be unique")
    for a, agent in enumerate(plan.agents):
        for name in agent.tools:
            if name not in tools:
                bad(f"agents[{a}].tools", f"unknown tool; available: {sorted(tools) or 'none'}")
        if agent.model not in models:
            bad(f"agents[{a}].model", f"unknown model key; available: {sorted(models)}")
    for s, step in enumerate(plan.steps):
        if step.agent not in agents:
            bad(f"steps[{s}].agent", "no agent has this name")
        if any(name not in steps for name in step.after):
            bad(f"steps[{s}].after", "refers to a step that doesn't exist")
    if plan.result_step not in steps:
        bad("result_step", "must be the id of a step")
    done: set[str] = set()
    remaining = {step.id: set(step.after) & set(steps) for step in plan.steps}
    while ready := [name for name, after in remaining.items() if after <= done]:
        done.update(ready)
        for name in ready:
            del remaining[name]
    if remaining:
        bad("steps", "steps wait for each other in a loop")
    if problems:
        raise FlowError(tuple(problems))
