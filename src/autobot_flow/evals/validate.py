"""Check an eval suite against the workflow it will score."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from autobot_flow.spec.evals import (
    AgentModel,
    EvalSuite,
    ReviewCheck,
    StepTask,
    ToolCalledCheck,
    ToolNotCalledCheck,
)
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.values import FlowError, Problem

__all__ = ["check_suite"]


def check_suite(
    suite: EvalSuite,
    *,
    inputs: Collection[str],
    criteria: Sequence[str],
    plan: FlowPlan,
    model_keys: Collection[str],
) -> None:
    """Raise ``FlowError`` listing every way the suite does not fit the workflow."""
    problems: list[Problem] = []
    agents = {agent.name for agent in plan.agents}
    steps = {step.id for step in plan.steps}
    tools = {name for agent in plan.agents for name in agent.tools}
    wanted = set(inputs)
    for c, case in enumerate(suite.cases):
        if set(case.inputs) != wanted:
            message = f"inputs must be exactly: {', '.join(sorted(wanted)) or 'none'}"
            problems.append(Problem("E_EVAL_INPUT", f"cases[{c}].inputs", message))
        for k, check in enumerate(case.checks):
            path = f"cases[{c}].checks[{k}]"
            if isinstance(check, ReviewCheck) and check.criterion not in criteria:
                message = "this text is not one of the config's evaluation criteria"
                problems.append(Problem("E_EVAL_CRITERION", path, message))
            if isinstance(check, ToolCalledCheck | ToolNotCalledCheck) and check.tool not in tools:
                problems.append(Problem("E_EVAL_CHECK_TOOL", path, "no agent has this tool"))
    for t, item in enumerate(suite.tunable):
        path = f"tunable[{t}]"
        if isinstance(item, StepTask):
            if item.step not in steps:
                problems.append(Problem("E_EVAL_TUNABLE", path, "no step has this id"))
            continue
        if item.agent not in agents:
            problems.append(Problem("E_EVAL_TUNABLE", path, "no agent has this name"))
        if isinstance(item, AgentModel):
            unknown = [option for option in item.options if option not in model_keys]
            if unknown:
                problems.append(Problem("E_EVAL_TUNABLE", path, "an option is not a models key"))
    if problems:
        raise FlowError(problems)
