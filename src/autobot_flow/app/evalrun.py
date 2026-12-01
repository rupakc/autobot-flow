"""Run eval cases through the ordinary runner, and score a plan against a suite."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from autobot_flow.actions.tools import Tool
from autobot_flow.adapters.base import Model
from autobot_flow.app.runner import RunResult
from autobot_flow.app.simulate import fake_tools
from autobot_flow.app.workflow import Workflow
from autobot_flow.evals.scoring import Observation, ToolCall
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.evals import EvalCase, EvalSuite
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.values import FlowError, Problem
from autobot_flow.store.evals import EvalStore
from autobot_flow.store.runs import RunStore

__all__ = ["EvalOptions", "eval_tools", "observe", "preflight", "run_case"]


@dataclass(frozen=True)
class EvalOptions:
    """How to run eval cases.

    ``simulate``: fake tools and a temporary database; models you did not pass to the workflow
    are replaced by the generic fake. ``stubs`` map a tool name to a plain function that returns a
    realistic value (for a pinned MCP tool the function may be sync or async).
    """

    simulate: bool = False
    stubs: Mapping[str, Callable[..., Any]] = field(default_factory=dict)
    store_path: Path | None = None


def observe(store: RunStore, result: RunResult) -> Observation:
    """What the grader may look at: output, finished tool calls and the reviewer's answers."""
    calls = tuple(
        ToolCall(str(row["tool"]), row["arguments"]) for row in store.tool_results(result.run_id)
    )
    review: dict[str, bool | None] = {}
    for entry in result.review:
        passed = entry.get("passed")
        review[str(entry.get("criterion"))] = passed if isinstance(passed, bool) else None
    return Observation(result.status, result.output, calls, review, bool(result.review))


def preflight(workflow: Workflow, plan: FlowPlan, suite: EvalSuite, options: EvalOptions) -> None:
    """Refuse a live run that could change something real, or a stub for an unknown tool."""
    problems = [
        Problem("E_EVAL_STUB", f"stubs.{name}", "the workflow has no tool with this name")
        for name in sorted(options.stubs)
        if name not in workflow.tools
    ]
    if not options.simulate and not suite.allow_live_changes:
        used = sorted({name for agent in plan.agents for name in agent.tools})
        for name in used:
            tool = workflow.tools.get(name)
            if tool is not None and tool.effect == "change" and name not in options.stubs:
                message = "a live eval would run this change tool for real; add a stub"
                problems.append(Problem("E_EVAL_LIVE_CHANGE", f"tools.{name}", message))
    if problems:
        raise FlowError(problems)


def _as_async(function: Callable[..., Any]) -> Callable[..., Any]:
    if inspect.iscoroutinefunction(function):
        return function

    async def call(**arguments: Any) -> Any:
        return function(**arguments)

    return call


def eval_tools(workflow: Workflow, options: EvalOptions) -> dict[str, Tool]:
    """Fake tools in simulation, real tools otherwise; stubs replace either."""
    tools = fake_tools(workflow.tools) if options.simulate else dict(workflow.tools)
    for name, function in options.stubs.items():
        if name in tools:
            tool = tools[name]
            tools[name] = replace(
                tool, function=_as_async(function) if tool.json_schema is not None else function
            )
    return tools


async def run_case(
    workflow: Workflow,
    plan: FlowPlan,
    case: EvalCase,
    trial: int,
    *,
    store: EvalStore,
    tools: Mapping[str, Tool],
    model_graded: str,
    config: WorkflowConfig | None = None,
    model_for: Callable[[str], Model] | None = None,
    review: bool = True,
    on_start: Callable[[str], None] = lambda run_id: None,
) -> tuple[RunResult, Observation]:
    """Run one trial as an ordinary run. It never answers an approval or a question."""
    settings = config if config is not None else workflow.config
    run = store.create(
        settings.model_dump_json(),
        plan.model_dump_json(),
        dict(case.inputs),
        [step.id for step in plan.steps],
    )
    on_start(run)
    runner = workflow.make_runner(
        run,
        store,
        plan=plan,
        config=settings,
        tools=tools,
        review=review and model_graded != "off",
        model_for=model_for,
    )
    result = await runner.drive()
    return result, observe(store, result)
