"""Run eval cases through the ordinary runner, and score a plan against a suite."""

from __future__ import annotations

import inspect
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from autobot_flow.actions.tools import Tool
from autobot_flow.adapters.base import Model
from autobot_flow.app.runner import RunResult
from autobot_flow.app.simulate import fake_model, fake_tools
from autobot_flow.app.workflow import Workflow
from autobot_flow.evals.climb import Spent, case_order
from autobot_flow.evals.scoring import (
    CaseOutcome,
    Observation,
    SplitScore,
    ToolCall,
    grade_case,
    outcome_from_json,
    outcome_to_json,
    split_score,
)
from autobot_flow.evals.validate import check_suite
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.evals import EvalCase, EvalSuite, Split
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.values import Budget, FlowError, Problem, digest
from autobot_flow.store.evals import EvalStore
from autobot_flow.store.runs import RunStore

__all__ = [
    "EvalEnv",
    "EvalOptions",
    "EvalReport",
    "Usage",
    "eval_tools",
    "evaluate",
    "make_env",
    "observe",
    "preflight",
    "run_case",
    "score_split",
    "session_digests",
]

Usage = Spent
SIMULATED_NOTE = "simulated: says nothing about real quality"
MODEL_JUDGED_NOTE = "includes model-judged checks; not validated against human labels"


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


@dataclass(frozen=True)
class EvalEnv:
    """Everything a case run needs besides the plan: tools, config, models and review."""

    tools: Mapping[str, Tool]
    config: WorkflowConfig
    model_for: Callable[[str], Model] | None
    review: bool


def make_env(workflow: Workflow, options: EvalOptions) -> EvalEnv:
    """Live: the workflow as it is. Simulation: fake tools, no usage limits, fake models.

    In simulation a model is only used if the caller passed it to the workflow. Everything else
    is the generic fake, and the reviewer is skipped unless the caller supplied one.
    """
    tools = eval_tools(workflow, options)
    if not options.simulate:
        return EvalEnv(tools, workflow.config, None, True)
    given = workflow._given
    reviewer = "reviewer" if "reviewer" in workflow._model_keys() else "default"
    return EvalEnv(
        tools,
        workflow.config.model_copy(update={"budget": Budget()}),
        lambda key: given[key] if key in given else fake_model(),
        reviewer in given,
    )


def _usage(result: RunResult) -> Usage:
    raw = result.usage
    calls, tokens, usd = raw.get("model_calls", 0), raw.get("tokens", 0), raw.get("usd", "0")
    return Usage(
        calls if isinstance(calls, int) else 0,
        tokens if isinstance(tokens, int) else 0,
        Decimal(str(usd)),
    )


def _starter(
    store: EvalStore, session: str, step: int, case: str, trial: int
) -> Callable[[str], None]:
    def start(run_id: str) -> None:
        store.start_case_run(session, step, case, trial, run_id)

    return start


async def score_split(
    workflow: Workflow,
    plan: FlowPlan,
    suite: EvalSuite,
    split: Split,
    *,
    store: EvalStore,
    session: str,
    step: int,
    env: EvalEnv,
    trials: int,
    seed: int,
    before_run: Callable[[], None] = lambda: None,
    after_run: Callable[[Usage], None] = lambda usage: None,
) -> tuple[SplitScore, list[CaseOutcome], Usage]:
    """Run every case of one split, ``trials`` times each, and record each trial as it goes.

    ``before_run`` is called before each run starts (it may raise to stop the scoring) and
    ``after_run`` gets each finished run's usage."""
    cases = {case.id: case for case in suite.cases if case.split == split}
    saved = {(row.case, row.trial): row for row in store.case_runs(session, step)}
    outcomes: list[CaseOutcome] = []
    spent = Usage()
    for case_id in case_order(seed, step, list(cases)):
        case = cases[case_id]
        for trial in range(trials):
            row = saved.get((case_id, trial))
            if row is not None:
                if row.state != "finished":
                    message = "a case run was started but never finished; it is not repeated"
                    raise FlowError((Problem("E_EVAL_INTERRUPTED", case_id, message),))
                outcomes.append(outcome_from_json(row.outcome))
                continue
            before_run()
            result, observation = await run_case(
                workflow,
                plan,
                case,
                trial,
                store=store,
                tools=env.tools,
                model_graded=suite.model_graded,
                config=env.config,
                model_for=env.model_for,
                review=env.review,
                on_start=_starter(store, session, step, case_id, trial),
            )
            outcome = grade_case(
                case, trial, result.run_id, observation, model_graded=suite.model_graded
            )
            store.finish_case_run(session, step, case_id, trial, outcome_to_json(outcome))
            outcomes.append(outcome)
            used = _usage(result)
            after_run(used)
            spent = spent + used
    return split_score(list(cases.values()), outcomes), outcomes, spent


@dataclass(frozen=True)
class EvalReport:
    session: str
    simulated: bool
    splits: dict[str, SplitScore]
    outcomes: list[CaseOutcome]
    usage: Usage
    note: str


def session_digests(workflow: Workflow, suite: EvalSuite, plan: FlowPlan) -> dict[str, str]:
    """The three things a resumed session must find unchanged."""
    return {
        "suite": digest(suite.model_dump(mode="json")),
        "config": digest(workflow.config.model_dump(mode="json")),
        "plan": digest(plan.model_dump(mode="json")),
    }


def _settings(workflow: Workflow, suite: EvalSuite, options: EvalOptions) -> dict[str, JsonValue]:
    climb = suite.climb.model_dump(mode="json") if suite.climb else None
    return {
        "simulate": options.simulate,
        "model_graded": suite.model_graded,
        "climb": climb,
        "goal": workflow.config.goal,
    }


async def evaluate(
    workflow: Workflow, suite: EvalSuite, plan: FlowPlan, options: EvalOptions
) -> EvalReport:
    """Score a plan on every split that has cases, and record one session with a baseline step."""
    check_suite(
        suite,
        inputs=workflow.config.inputs,
        criteria=workflow.config.evaluation,
        plan=plan,
        model_keys=workflow._model_keys(),
    )
    workflow.check(plan)
    preflight(workflow, plan, suite, options)
    trials = suite.climb.trials if suite.climb else 1
    seed = suite.climb.seed if suite.climb else 0
    splits: dict[str, SplitScore] = {}
    outcomes: list[CaseOutcome] = []
    spent = Usage()

    async def score(store: EvalStore) -> str:
        nonlocal spent
        session = store.create_session(
            _settings(workflow, suite, options),
            session_digests(workflow, suite, plan),
            plan.model_dump_json(),
        )
        store.add_step(session, 0, "baseline", "", None)
        env = make_env(workflow, options)
        order: tuple[Split, ...] = ("dev", "validation", "holdout")
        for split in order:
            if not any(case.split == split for case in suite.cases):
                continue
            score_, found, used = await score_split(
                workflow,
                plan,
                suite,
                split,
                store=store,
                session=session,
                step=0,
                env=env,
                trials=trials,
                seed=seed,
            )
            splits[split] = score_
            outcomes.extend(found)
            spent = spent + used
        store.finish_session(session, "finished", "eval", plan.model_dump_json())
        return session

    if options.simulate:
        with tempfile.TemporaryDirectory(prefix="autobot-flow-evals-") as folder:
            session = await score(EvalStore(Path(folder) / "evals.db"))
    else:
        path = options.store_path or workflow.root / ".autobot-flow" / "evals.db"
        session = await score(EvalStore(path))
    notes = [SIMULATED_NOTE] if options.simulate else []
    if suite.model_graded == "score":
        notes.append(MODEL_JUDGED_NOTE)
    return EvalReport(session, options.simulate, splits, outcomes, spent, "; ".join(notes))
