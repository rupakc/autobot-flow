"""The Python API. The command line uses it too."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import JsonValue

from autobot_flow.actions.knowledge import build_knowledge_tool
from autobot_flow.actions.tools import Tool, collect, load_tools
from autobot_flow.adapters.base import Model
from autobot_flow.adapters.embeddings import create_embedder
from autobot_flow.adapters.registry import create_model
from autobot_flow.app.runner import Event, Runner, RunResult
from autobot_flow.app.sandbox_check import SandboxReport, check_sandbox, sandbox_report
from autobot_flow.app.simulate import SimulationReport, simulate
from autobot_flow.app.toolbox import GovernedToolbox
from autobot_flow.authority.policy import Forecast, Policy
from autobot_flow.compiler.planner import PlanDraft, make_plan
from autobot_flow.retrieval.sources import scan_source
from autobot_flow.retrieval.types import RetrievalError
from autobot_flow.sandbox.capabilities import Platform
from autobot_flow.sandbox.runtime import SandboxRuntime
from autobot_flow.sandbox.simulated import SimulatedSandbox
from autobot_flow.spec.config import WorkflowConfig, load_config
from autobot_flow.spec.flow import FlowPlan, check_plan, plan_source
from autobot_flow.spec.knowledge import RETRIEVE_TOOL
from autobot_flow.spec.sandbox import SandboxConfig
from autobot_flow.spec.values import FlowError, Problem, digest, load_model
from autobot_flow.store.runs import IndexRecord, Item, RunRecord, RunStore

if TYPE_CHECKING:  # typing only; nothing from ``mcp`` is imported at runtime
    from autobot_flow.actions.mcp import McpHub
    from autobot_flow.adapters.mcp_base import Connector, McpConnection
    from autobot_flow.app.evalrun import EvalOptions, EvalReport
    from autobot_flow.app.hillclimb import ClimbReport
    from autobot_flow.spec.evals import EvalSuite
    from autobot_flow.spec.mcp import McpCatalog

__all__ = ["Workflow"]

T = TypeVar("T")


def _error(code: str, path: str, message: str) -> FlowError:
    return FlowError((Problem(code, path, message),))


def _sdk_connector(
    server: Any, environ: Mapping[str, str]
) -> AbstractAsyncContextManager[McpConnection]:
    """The default connector: the real MCP SDK adapter, imported only when it is needed."""
    from autobot_flow.adapters.mcp_sdk import connect

    return connect(server, environ)


def _sync(make: Callable[[], Any], name: str) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(make())
    raise RuntimeError(f"an event loop is already running; use 'await workflow.a{name}(...)'")


class Workflow:
    """A workflow that can be planned, simulated, run and resumed.

    ``tools`` are functions with the ``@tool`` decorator, or ready-made ``Tool`` objects.
    ``models`` can replace configured models with your own objects.
    """

    def __init__(
        self,
        config: WorkflowConfig,
        *,
        root: Path | None = None,
        tools: Iterable[Callable[..., Any] | Tool] = (),
        models: Mapping[str, Model] | None = None,
        on_event: Callable[[Event], None] = lambda event: None,
        mcp_connector: Connector | None = None,
        sandbox: SandboxRuntime | None = None,
        state_dir: Path | None = None,
    ) -> None:
        self.config = config
        self._sandbox = sandbox
        self.root = (root or Path.cwd()).resolve()
        self.state_dir = state_dir.resolve() if state_dir else self.root / ".autobot-flow"
        self.on_event = on_event
        self._mcp_connector = mcp_connector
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
        self._given: dict[str, Model] = dict(models or {})
        self._models: dict[str, Model] = dict(self._given)
        functions = [*load_tools(config.tools, self.root), *tools]
        self.catalog: McpCatalog | None = None
        self.mcp_hub: McpHub | None = None
        mcp_tools: list[Tool] = []
        if config.mcp:
            # Only a workflow with configured MCP servers reads the lock or touches the hub.
            from autobot_flow.actions import mcp

            self.catalog = mcp.load_catalog(self.root / mcp.LOCK_NAME)
            mcp.check_pinned(config, self.catalog)
            self.mcp_hub = mcp.McpHub(
                self.catalog,
                config.mcp,
                mcp_connector or _sdk_connector,
                root=self.root,
            )
            mcp_tools = mcp.build_tools(config, self.catalog, self.mcp_hub)
        self.tools: dict[str, Tool] = collect(functions)
        for mcp_tool in mcp_tools:
            if mcp_tool.name in self.tools:
                message = f"two tools are named {mcp_tool.name!r}"
                raise _error("E_TOOL", "tools", message)
            self.tools[mcp_tool.name] = mcp_tool
        if config.knowledge:
            if RETRIEVE_TOOL in self.tools:
                message = f"{RETRIEVE_TOOL!r} is built in when knowledge is set; rename your tool"
                raise _error("E_TOOL", "tools", message)
            self.tools[RETRIEVE_TOOL] = build_knowledge_tool(
                config.knowledge, self.root, create_embedder
            )
        check_sandbox(config.sandbox, self.tools)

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
        return RunStore(self.state_dir / "runs.db")

    def _model(self, key: str) -> Model:
        if key not in self._models:
            if key not in self.config.models:
                message = 'add it under models, such as "default: claude-code:default"'
                raise _error("E_MODEL", f"models.{key}", message)
            self._models[key] = create_model(self.config.models[key])
        return self._models[key]

    def _model_keys(self) -> set[str]:
        return {"default", *self.config.models, *self._models}

    @property
    def source(self) -> str:
        """The digest a plan carries to detect config changes, including pinned MCP tools."""
        if self.config.mcp and self.catalog is not None:
            from autobot_flow.actions.mcp import exposed_digest

            return plan_source(self.config, exposed_digest(self.config, self.catalog))
        return plan_source(self.config)

    def check(self, plan: FlowPlan) -> None:
        """Raise FlowError if the plan can't run or no longer matches the config."""
        check_plan(plan, tools=set(self.tools), models=self._model_keys())
        if plan.source != self.source:
            message = "the config changed after this plan was made; run 'autobot-flow plan' again"
            raise _error("E_PLAN_STALE", "source", message)

    async def aplan(self, answers: Mapping[str, str] | None = None) -> PlanDraft:
        """Make a plan with the ``planner`` model, or ``default`` if there isn't one."""
        key = "planner" if "planner" in self._model_keys() else "default"
        return await make_plan(
            self.config, self.tools, self._model_keys(), self._model(key), answers, self.source
        )

    def save_plan(self, plan: FlowPlan) -> Path:
        self.check(plan)
        self.plan_path.write_text(
            plan.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
        )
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

    def check_knowledge(self, config: WorkflowConfig | None = None) -> list[str]:
        """Problems with the knowledge sources, from file metadata only. Empty when all is well."""
        problems: list[str] = []
        for source in (config or self.config).knowledge:
            try:
                scan_source(self.root, source)
            except RetrievalError as exc:
                problems.append(f"knowledge {exc}")
        return problems

    def indexes(self, run_id: str) -> list[IndexRecord]:
        """The knowledge indexes a run built: one row per source, with status and digest."""
        return self.store.indexes(run_id)

    async def asimulate(self, plan: FlowPlan | None = None) -> SimulationReport:
        """Try the plan without calling models or running tool functions."""
        plan = plan or self.load_plan()
        self.check(plan)
        example: dict[str, JsonValue] = {name: f"example {name}" for name in self.config.inputs}
        # A simulation never uses the real sandbox, even if one was passed in for runs.
        sandbox = SimulatedSandbox(self.config.sandbox, self.root)
        report = await simulate(
            self.config, plan, self.tools, example, self.on_event, sandbox=sandbox
        )
        problems = self.check_knowledge()
        return replace(report, warnings=[*report.warnings, *problems]) if problems else report

    def sandbox_report(self, platform: Platform | None = None) -> SandboxReport:
        """What each sandbox backend can do on this machine and what each command tool gets."""
        return sandbox_report(self.config.sandbox, self.tools, self.root, platform)

    def create_run(
        self,
        inputs: Mapping[str, JsonValue] | None = None,
        plan: FlowPlan | None = None,
        *,
        key: str | None = None,
        actor: str = "",
    ) -> tuple[str, bool]:
        """Check and save a new run without driving it. It stays ``running`` until resumed.

        With a ``key``, a repeated key returns the first run and ``False``.
        """
        plan = plan or self.load_plan()
        self.check(plan)
        checked = self._inputs(inputs)
        if problems := self.check_knowledge():
            raise FlowError(tuple(Problem("E_KNOWLEDGE", "knowledge", text) for text in problems))
        for agent in plan.agents:
            self._model(agent.model)
        steps = [step.id for step in plan.steps]
        config = self.config.model_dump_json()
        if key is None:
            return self.store.create(config, plan.model_dump_json(), checked, steps), True
        return self.store.create_once(
            config, plan.model_dump_json(), checked, steps, key=key, actor=actor
        )

    def forecast(self, plan: FlowPlan | None = None) -> dict[str, Forecast]:
        """For each tool a planned agent can use: runs, depends, holds or blocked."""
        plan = plan or self.load_plan()
        policy = Policy(self.config)
        names = sorted({name for agent in plan.agents for name in agent.tools})
        return {
            name: policy.hold_forecast(name, self.tools[name].effect, self.tools[name].risk)
            for name in names
        }

    async def arun(
        self, inputs: Mapping[str, JsonValue] | None = None, plan: FlowPlan | None = None
    ) -> RunResult:
        """Start a run. If it needs the user, it returns with status ``waiting``."""
        run, _ = self.create_run(inputs, plan)
        return await self.aresume(run)

    def make_runner(
        self,
        run_id: str,
        store: RunStore,
        *,
        plan: FlowPlan,
        config: WorkflowConfig | None = None,
        tools: Mapping[str, Tool] | None = None,
        review: bool = True,
        model_for: Callable[[str], Model] | None = None,
    ) -> Runner:
        """Build the runner that real runs and eval runs share.

        The reviewer is the model keyed ``reviewer`` if there is one, else ``default``.
        """
        return Runner(
            run_id=run_id,
            store=store,
            config=config if config is not None else self.config,
            plan=plan,
            tools=self.tools if tools is None else tools,
            model_for=model_for or self._model,
            on_event=self.on_event,
            review=review,
            reviewer="reviewer" if "reviewer" in self._model_keys() else "default",
            sandbox=self._sandbox,
            root=self.root,
        )

    async def aresume(self, run_id: str) -> RunResult:
        """Continue a run, using the plan, rules, models and MCP servers it started with."""
        store = self.store
        record = store.run(run_id)
        config = load_model(WorkflowConfig, record.config.encode())
        plan = load_model(FlowPlan, record.plan.encode())
        saved = Workflow(
            config.model_copy(
                update={"tools": [], "mcp": {}, "knowledge": [], "sandbox": SandboxConfig()}
            ),
            root=self.root,
            models=self._models,
            on_event=self.on_event,
            sandbox=self._sandbox,
        )
        # Keep this run's own Python/file tools; rebuild its MCP tools from the saved config, so a
        # resumed run uses the servers, facts and pins it started with, not the ones in effect now.
        tools = {
            name: tool
            for name, tool in self.tools.items()
            if not tool.origin.startswith("mcp:") and name != RETRIEVE_TOOL
        }
        if config.knowledge:  # the saved sources, not the current ones
            tools[RETRIEVE_TOOL] = build_knowledge_tool(
                config.knowledge, self.root, create_embedder
            )
        hub: McpHub | None = None
        if config.mcp:
            from autobot_flow.actions import mcp

            catalog = mcp.load_catalog(self.root / mcp.LOCK_NAME)
            mcp.check_pinned(config, catalog)
            hub = mcp.McpHub(
                catalog, config.mcp, self._mcp_connector or _sdk_connector, root=self.root
            )
            for mcp_tool in mcp.build_tools(config, catalog, hub):
                tools[mcp_tool.name] = mcp_tool
        check_plan(plan, tools=set(tools), models=saved._model_keys())
        runner = saved.make_runner(run_id, store, plan=plan, config=config, tools=tools)
        if hub is None:
            return await runner.drive()
        try:
            return await runner.drive()
        finally:
            await hub.close()

    async def aevaluate(
        self,
        suite: EvalSuite,
        *,
        plan: FlowPlan | None = None,
        options: EvalOptions | None = None,
    ) -> EvalReport:
        """Score the plan against the eval suite. Every trial is recorded as an ordinary run."""
        from autobot_flow.app.evalrun import EvalOptions, evaluate

        return await evaluate(self, suite, plan or self.load_plan(), options or EvalOptions())

    async def aimprove(
        self,
        suite: EvalSuite,
        *,
        plan: FlowPlan | None = None,
        options: EvalOptions | None = None,
        proposer: Model | None = None,
        resume: str | None = None,
    ) -> ClimbReport:
        """Run a bounded hill climb over the tunable fields. The saved plan is never changed.

        ``proposer`` defaults to the model named by ``climb.proposer``.
        """
        from autobot_flow.app.evalrun import EvalOptions
        from autobot_flow.app.hillclimb import climb

        if suite.climb is None:
            raise _error("E_EVAL_CLIMB", "climb", "the eval file has no climb section")
        model = proposer or self._model(suite.climb.proposer)
        return await climb(
            self, suite, plan or self.load_plan(), options or EvalOptions(), model, resume=resume
        )

    def evaluate(
        self,
        suite: EvalSuite,
        *,
        plan: FlowPlan | None = None,
        options: EvalOptions | None = None,
    ) -> EvalReport:
        result: EvalReport = _sync(
            lambda: self.aevaluate(suite, plan=plan, options=options), "evaluate"
        )
        return result

    def improve(
        self,
        suite: EvalSuite,
        *,
        plan: FlowPlan | None = None,
        options: EvalOptions | None = None,
        proposer: Model | None = None,
        resume: str | None = None,
    ) -> ClimbReport:
        result: ClimbReport = _sync(
            lambda: self.aimprove(
                suite, plan=plan, options=options, proposer=proposer, resume=resume
            ),
            "improve",
        )
        return result

    def adopt(self, session: str, *, store_path: Path | None = None) -> Path:
        """Replace the saved plan with a session's best plan. The only call that does so.

        The saved plan must still be the session's base plan. The old plan is kept as
        ``autobot.plan.previous.json``.
        """
        from pydantic import TypeAdapter

        from autobot_flow.evals.tunables import GuardError, assert_only_tunables_changed
        from autobot_flow.spec.evals import Tunable
        from autobot_flow.store.evals import EvalStore

        path = store_path or self.root / ".autobot-flow" / "evals.db"
        if not path.is_file():
            raise _error("E_EVAL_SESSION", "session", "there are no saved eval sessions here")
        store = EvalStore(path)
        try:
            record = store.session(session)
        except KeyError:
            raise _error("E_EVAL_SESSION", "session", "there is no session with this id") from None
        base = load_model(FlowPlan, record.base_plan.encode())
        if not self.plan_path.is_file() or digest(
            load_model(FlowPlan, self.plan_path.read_bytes()).model_dump(mode="json")
        ) != digest(base.model_dump(mode="json")):
            message = "the saved plan is not the plan this session started from"
            raise _error("E_EVAL_CHANGED", "plan", message)
        if not record.best_plan:
            raise _error("E_EVAL_NOTHING", "session", "this session has no best plan to adopt")
        best = load_model(FlowPlan, record.best_plan.encode())
        if best == base:
            raise _error("E_EVAL_NOTHING", "session", "the best plan is the current plan")
        tunables = TypeAdapter(list[Tunable]).validate_python(record.settings.get("tunable", []))
        try:
            assert_only_tunables_changed(base, best, tunables)
        except GuardError as exc:
            raise _error("E_EVAL_FROZEN", "plan", exc.message) from None
        self.check(best)
        previous = self.root / "autobot.plan.previous.json"
        previous.write_bytes(self.plan_path.read_bytes())
        self.plan_path.write_text(
            best.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        return self.plan_path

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

    def toolbox(self, expose: Iterable[str], *, run_id: str | None = None) -> GovernedToolbox:
        """Let another framework's agent call the listed tools, through the same rules and records.

        ``expose`` must name the tools; there is no "everything". Pass ``run_id`` to continue an
        earlier session. See ``GovernedToolbox`` for what is and isn't controlled.
        """
        return GovernedToolbox(
            store=self.store,
            config=self.config,
            tools=self.tools,
            expose=expose,
            run_id=run_id,
            on_event=self.on_event,
        )

    def answer(self, item_id: str, answer: str) -> Item:
        """Answer a question. For approvals, use ``approve`` or ``deny``.

        If it's unclear whether a change happened, use ``done`` (it did) or ``retry`` (it didn't).
        """
        return self.store.answer(item_id, answer)

    def waiting(self, run_id: str | None = None) -> list[Item]:
        return self.store.open_items(run_id)

    def runs(self) -> list[RunRecord]:
        return self.store.runs()
