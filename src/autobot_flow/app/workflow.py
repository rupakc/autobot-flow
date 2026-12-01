"""The Python API. The command line uses it too."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, TypeVar

from pydantic import JsonValue

from autobot_flow.actions.tools import Tool, collect, load_tools
from autobot_flow.adapters.base import Model
from autobot_flow.adapters.registry import create_model
from autobot_flow.app.runner import Event, Runner, RunResult
from autobot_flow.app.simulate import SimulationReport, simulate
from autobot_flow.authority.policy import Policy
from autobot_flow.compiler.planner import PlanDraft, make_plan
from autobot_flow.spec.config import WorkflowConfig, load_config
from autobot_flow.spec.flow import FlowPlan, check_plan, plan_source
from autobot_flow.spec.values import FlowError, Problem, load_model
from autobot_flow.store.runs import Item, RunRecord, RunStore

__all__ = ["Workflow"]

T = TypeVar("T")


def _error(code: str, path: str, message: str) -> FlowError:
    return FlowError((Problem(code, path, message),))


def _sync(make: Callable[[], Any], name: str) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(make())
    raise RuntimeError(f"an event loop is already running; use 'await workflow.a{name}(...)'")


class Workflow:
    """A workflow that can be planned, simulated, run and resumed.

    ``tools`` are functions with the ``@tool`` decorator. ``models`` can replace configured models
    with your own objects.
    """

    def __init__(
        self,
        config: WorkflowConfig,
        *,
        root: Path | None = None,
        tools: Iterable[Callable[..., Any]] = (),
        models: Mapping[str, Model] | None = None,
        on_event: Callable[[Event], None] = lambda event: None,
    ) -> None:
        self.config = config
        self.root = (root or Path.cwd()).resolve()
        self.on_event = on_event
        unsupported = {
            "scenarios": bool(config.scenarios),
            "verification.allow_model_checks": config.verification.allow_model_checks,
            "amendments": config.amendments != "auto",
            "on_expired": config.on_expired != "warn",
        }
        for name, used in unsupported.items():
            if used:
                raise _error("E_UNAVAILABLE", name, "this setting isn't available yet; remove it")
        Policy(config)
        self.tools: dict[str, Tool] = collect([*load_tools(config.tools, self.root), *tools])
        self._models: dict[str, Model] = dict(models or {})

    @classmethod
    def from_file(cls, path: str | Path = "autobot.yaml", **options: Any) -> Workflow:
        """Load a YAML, Markdown or text file. Accepts the same options as ``Workflow``."""
        file = Path(path)
        return cls(load_config(file), **{"root": file.resolve().parent, **options})

    @property
    def plan_path(self) -> Path:
        return self.root / "autobot.plan.json"

    @property
    def store(self) -> RunStore:
        return RunStore(self.root / ".autobot-flow" / "runs.db")

    def _model(self, key: str) -> Model:
        if key not in self._models:
            if key not in self.config.models:
                message = 'add it under models, such as "default: claude-code:default"'
                raise _error("E_MODEL", f"models.{key}", message)
            self._models[key] = create_model(self.config.models[key])
        return self._models[key]

    def _model_keys(self) -> set[str]:
        return {"default", *self.config.models, *self._models}

    def check(self, plan: FlowPlan) -> None:
        """Raise FlowError if the plan can't run or no longer matches the config."""
        check_plan(plan, tools=set(self.tools), models=self._model_keys())
        if plan.source != plan_source(self.config):
            message = "the config changed after this plan was made; run 'autobot-flow plan' again"
            raise _error("E_PLAN_STALE", "source", message)

    async def aplan(self, answers: Mapping[str, str] | None = None) -> PlanDraft:
        """Make a plan with the ``planner`` model, or ``default`` if there isn't one."""
        key = "planner" if "planner" in self._model_keys() else "default"
        return await make_plan(
            self.config, self.tools, self._model_keys(), self._model(key), answers
        )

    def save_plan(self, plan: FlowPlan) -> Path:
        self.check(plan)
        self.plan_path.write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return self.plan_path

    def load_plan(self) -> FlowPlan:
        if not self.plan_path.is_file():
            raise _error("E_NO_PLAN", "", "there's no plan yet; run 'autobot-flow plan' first")
        plan = load_model(FlowPlan, self.plan_path.read_bytes())
        self.check(plan)
        return plan

    def _inputs(self, inputs: Mapping[str, JsonValue] | None) -> dict[str, JsonValue]:
        given = dict(inputs or {})
        missing = sorted(set(self.config.inputs) - set(given))
        unknown = sorted(set(given) - set(self.config.inputs))
        if missing:
            raise _error("E_INPUT", "inputs", f"missing: {', '.join(missing)}")
        if unknown:
            raise _error("E_INPUT", "inputs", f"not in the config: {', '.join(unknown)}")
        return given

    async def asimulate(self, plan: FlowPlan | None = None) -> SimulationReport:
        """Try the plan without calling models or running tool functions."""
        plan = plan or self.load_plan()
        self.check(plan)
        example: dict[str, JsonValue] = {name: f"example {name}" for name in self.config.inputs}
        return await simulate(self.config, plan, self.tools, example, self.on_event)

    async def arun(
        self, inputs: Mapping[str, JsonValue] | None = None, plan: FlowPlan | None = None
    ) -> RunResult:
        """Start a run. If it needs the user, it returns with status ``waiting``."""
        plan = plan or self.load_plan()
        self.check(plan)
        checked = self._inputs(inputs)
        for agent in plan.agents:
            self._model(agent.model)
        run = self.store.create(
            self.config.model_dump_json(),
            plan.model_dump_json(),
            checked,
            [step.id for step in plan.steps],
        )
        return await self.aresume(run)

    async def aresume(self, run_id: str) -> RunResult:
        """Continue a run, using the plan, rules and models it started with."""
        store = self.store
        record = store.run(run_id)
        config = load_model(WorkflowConfig, record.config.encode())
        plan = load_model(FlowPlan, record.plan.encode())
        saved = Workflow(
            config.model_copy(update={"tools": []}), root=self.root, models=self._models
        )
        check_plan(plan, tools=set(self.tools), models=saved._model_keys())
        runner = Runner(
            run_id=run_id,
            store=store,
            config=config,
            plan=plan,
            tools=self.tools,
            model_for=saved._model,
            on_event=self.on_event,
            reviewer="reviewer" if "reviewer" in saved._model_keys() else "default",
        )
        return await runner.drive()

    def plan(self, answers: Mapping[str, str] | None = None) -> PlanDraft:
        result: PlanDraft = _sync(lambda: self.aplan(answers), "plan")
        return result

    def simulate(self, plan: FlowPlan | None = None) -> SimulationReport:
        result: SimulationReport = _sync(lambda: self.asimulate(plan), "simulate")
        return result

    def run(
        self, inputs: Mapping[str, JsonValue] | None = None, plan: FlowPlan | None = None
    ) -> RunResult:
        result: RunResult = _sync(lambda: self.arun(inputs, plan), "run")
        return result

    def resume(self, run_id: str) -> RunResult:
        result: RunResult = _sync(lambda: self.aresume(run_id), "resume")
        return result

    def answer(self, item_id: str, answer: str) -> Item:
        """Answer a question. For approvals, use ``approve`` or ``deny``.

        If it's unclear whether a change happened, use ``done`` (it did) or ``retry`` (it didn't).
        """
        return self.store.answer(item_id, answer)

    def waiting(self, run_id: str | None = None) -> list[Item]:
        return self.store.open_items(run_id)

    def runs(self) -> list[RunRecord]:
        return self.store.runs()
