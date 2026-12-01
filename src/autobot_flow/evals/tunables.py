"""The tunable-fields guard.

The hill-climb proposer may change exactly one string field per step, and only a field the author
listed under ``tunable``. Everything else about the plan is frozen, and this module proves it:
``frozen_digest`` is the digest of the plan with every tunable field blanked, and it must be equal
for the base plan and any candidate.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from pydantic import JsonValue

from autobot_flow.spec.evals import (
    TARGET_KINDS,
    AgentInstructions,
    AgentModel,
    StepTask,
    Tunable,
)
from autobot_flow.spec.flow import AgentSpec, FlowPlan, StepSpec
from autobot_flow.spec.values import digest

__all__ = [
    "TARGET_KINDS",
    "GuardError",
    "apply_value",
    "assert_only_tunables_changed",
    "frozen_digest",
    "read_value",
    "tunable_id",
    "validate_value",
]


class GuardError(Exception):
    """A proposal or candidate broke the boundary. ``code`` is ``E_EVAL_VALUE``, ``E_EVAL_FROZEN``
    or ``E_EVAL_TUNABLE``. The message never includes proposed text."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def tunable_id(item: Tunable) -> str:
    """A stable name such as ``agent_instructions:worker``."""
    return f"{item.target}:{item.step if isinstance(item, StepTask) else item.agent}"


def _agent_index(plan: FlowPlan, name: str) -> int:
    found = [i for i, agent in enumerate(plan.agents) if agent.name == name]
    if len(found) != 1:
        raise GuardError("E_EVAL_TUNABLE", "a tunable agent must match exactly one agent")
    return found[0]


def _step_index(plan: FlowPlan, name: str) -> int:
    found = [i for i, step in enumerate(plan.steps) if step.id == name]
    if len(found) != 1:
        raise GuardError("E_EVAL_TUNABLE", "a tunable step must match exactly one step")
    return found[0]


def read_value(plan: FlowPlan, item: Tunable) -> str:
    """The current value of the tunable field."""
    if isinstance(item, AgentInstructions):
        return plan.agents[_agent_index(plan, item.agent)].instructions
    if isinstance(item, AgentModel):
        return plan.agents[_agent_index(plan, item.agent)].model
    return plan.steps[_step_index(plan, item.step)].task


def _text_ok(value: str) -> bool:
    return all(ch in "\n\t" or ch.isprintable() for ch in value)


def validate_value(raw: object, item: Tunable, current: str) -> str:
    """Check a parsed proposer reply. It must be exactly ``{"value": <string>}``."""
    if not isinstance(raw, dict) or set(raw) != {"value"}:
        raise GuardError("E_EVAL_VALUE", 'the reply must be exactly {"value": "<text>"}')
    value = raw["value"]
    if not isinstance(value, str):
        raise GuardError("E_EVAL_VALUE", "the value must be text")
    if isinstance(item, AgentModel):
        if value not in item.options:
            raise GuardError("E_EVAL_VALUE", "the value is not one of the author's options")
        if value == current:
            raise GuardError("E_EVAL_VALUE", "the value is not a change")
        return value
    text = value.strip()
    if not text:
        raise GuardError("E_EVAL_VALUE", "the value is empty")
    if len(text) > item.max_chars:
        raise GuardError("E_EVAL_VALUE", f"the value is longer than {item.max_chars} characters")
    if not _text_ok(text):
        raise GuardError("E_EVAL_VALUE", "the value has control characters")
    if text == current:
        raise GuardError("E_EVAL_VALUE", "the value is not a change")
    return text


def apply_value(plan: FlowPlan, item: Tunable, value: str) -> FlowPlan:
    """Copy the plan, replace the one field and validate the whole plan again from its data."""
    agents: list[AgentSpec] = list(plan.agents)
    steps: list[StepSpec] = list(plan.steps)
    if isinstance(item, StepTask):
        index = _step_index(plan, item.step)
        steps[index] = steps[index].model_copy(update={"task": value})
    else:
        index = _agent_index(plan, item.agent)
        field = "instructions" if isinstance(item, AgentInstructions) else "model"
        agents[index] = agents[index].model_copy(update={field: value})
    candidate = plan.model_copy(update={"agents": agents, "steps": steps})
    return FlowPlan.model_validate(candidate.model_dump())


def frozen_digest(plan: FlowPlan, tunables: Sequence[Tunable]) -> str:
    """The digest of the plan with every tunable field blanked."""
    data = cast("dict[str, JsonValue]", plan.model_dump(mode="json"))
    agents = cast("list[dict[str, JsonValue]]", data["agents"])
    steps = cast("list[dict[str, JsonValue]]", data["steps"])
    for item in tunables:
        if isinstance(item, StepTask):
            for step in steps:
                if step["id"] == item.step:
                    step["task"] = None
        else:
            field = "instructions" if isinstance(item, AgentInstructions) else "model"
            for agent in agents:
                if agent["name"] == item.agent:
                    agent[field] = None
    return digest(data)


def assert_only_tunables_changed(
    base: FlowPlan, candidate: FlowPlan, tunables: Sequence[Tunable]
) -> None:
    """Raise ``GuardError('E_EVAL_FROZEN')`` if anything but tunable fields differs."""
    if frozen_digest(base, tunables) != frozen_digest(candidate, tunables):
        raise GuardError("E_EVAL_FROZEN", "the candidate changed something that is not tunable")
