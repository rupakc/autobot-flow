"""The one choke point for tool calls that come from another framework's agent loop.

A foreign agent loop can't wait for a person, and it can't be trusted to enforce rules. So every
call goes through ``StepHost.use_tool``, the same code the runner uses: check the arguments, apply
deny > ask > allow, ask for approval, count the action, save the call, run the tool, save the
result. Nothing runs when the answer is "ask"; the call returns text naming the item to answer,
and the foreign agent calls again with the same arguments once a person has answered.

This is the governed, trusted-code level and only for the tools exposed here. What the foreign
agent does by other paths (its own tools, model calls, memory, handoffs), and what a wrapped tool
does inside its own call, is not controlled.
"""

from __future__ import annotations

import asyncio
import copy
import json
import shutil
import tempfile
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import Any

from pydantic import JsonValue, ValidationError

from autobot_flow.actions.tools import ArgumentError, Tool
from autobot_flow.adapters.base import Model, ModelError
from autobot_flow.adapters.frameworks.protocols import ToolSpec
from autobot_flow.app.runner import BudgetError, Event, Runner, StepHost
from autobot_flow.harness.agent import AgentError, Paused
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan, plan_source
from autobot_flow.spec.values import FlowError, Problem
from autobot_flow.store.runs import Item, RunStore

__all__ = ["GovernedToolbox"]

STEP = "external"
SESSION = "external-session"
_ACTIVE: ContextVar[frozenset[int]] = ContextVar("autobot_flow_toolbox_active", default=frozenset())


def _error(message: str) -> FlowError:
    return FlowError((Problem("E_TOOLBOX", "expose", message),))


def _no_model(key: str) -> Model:
    raise ModelError("an external session has no model")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


async def _fake_tool(**_: Any) -> dict[str, bool]:
    return {"simulated": True}


class GovernedToolbox:
    """Exposes chosen tools to a foreign framework. Every call is governed and recorded."""

    def __init__(
        self,
        *,
        store: RunStore,
        config: WorkflowConfig,
        tools: Mapping[str, Tool],
        expose: Iterable[str],
        run_id: str | None = None,
        on_event: Callable[[Event], None] = lambda event: None,
    ) -> None:
        names = sorted(set(expose))
        if not names:
            raise _error("list the tools to expose; there is no 'everything'")
        unknown = [name for name in names if name not in tools]
        if unknown:
            raise _error(f"unknown tools: {unknown}; available: {sorted(tools)}")
        exposed = {name: tools[name] for name in names}
        settings = config.model_copy(update={"evaluation": []})
        plan = FlowPlan.model_validate(
            {
                "summary": SESSION,
                "agents": [{"name": STEP, "instructions": "External session.", "tools": names}],
                "steps": [{"id": STEP, "agent": STEP, "task": "External session."}],
                "result_step": STEP,
                "source": plan_source(settings),
            }
        )
        if run_id is None:
            run_id = store.create(settings.model_dump_json(), plan.model_dump_json(), {}, [STEP])
            store.set_step(run_id, STEP, "done", {"external_session": True})
        else:
            try:
                saved = store.run(run_id)
            except KeyError:
                raise _error(f"no run named {run_id!r}") from None
            if json.loads(saved.plan).get("summary") != SESSION:
                raise _error(f"run {run_id!r} isn't an external session")
        self.run_id = run_id
        self._store = store
        self._tools = exposed
        self._lock = asyncio.Lock()
        self._closed = False
        self._folder: Path | None = None
        self._auto_approve = False
        self.approvals: list[str] = []
        runner = Runner(
            run_id=run_id,
            store=store,
            config=settings,
            plan=plan,
            tools=exposed,
            model_for=_no_model,
            on_event=on_event,
            review=False,
        )
        self._host = StepHost(runner, STEP, exposed, "default")

    @classmethod
    def simulated(
        cls,
        config: WorkflowConfig,
        tools: Mapping[str, Tool],
        expose: Iterable[str],
        *,
        auto_approve: bool = False,
    ) -> GovernedToolbox:
        """A toolbox over a temporary database where no tool function ever runs.

        The real rules and budgets still apply. Each exposed tool returns ``{"simulated": true}``.
        ``auto_approve`` answers approval items with ``approve`` and records the tool names in
        ``approvals``; it exists only here, never on a real toolbox. ``close()`` removes the files.
        """
        folder = Path(tempfile.mkdtemp(prefix="autobot-flow-"))
        fakes = {name: replace(tool, function=_fake_tool) for name, tool in tools.items()}
        box = cls(
            store=RunStore(folder / "simulation.db"), config=config, tools=fakes, expose=expose
        )
        box._folder = folder
        box._auto_approve = auto_approve
        return box

    def specs(self) -> list[ToolSpec]:
        """The exposed tools, sorted by name. The schemas are copies."""
        return [
            ToolSpec(
                tool.name, tool.description, copy.deepcopy(tool.schema), tool.effect, tool.risk
            )
            for tool in self._tools.values()
        ]

    def pending(self) -> list[Item]:
        """Questions for a person: approvals, and changes whose result is unknown."""
        return self._store.open_items(self.run_id)

    def answer(self, item_id: str, answer: str) -> Item:
        """Answer an item of this session (approve or deny; done or retry)."""
        if all(item.id != item_id for item in self.pending()):
            raise KeyError(f"no open item named {item_id!r} in this session")
        return self._store.answer(item_id, answer)

    def close(self) -> None:
        """Mark the session run completed and refuse further calls."""
        self._closed = True
        self._store.finish(self.run_id, "completed")
        if self._folder is not None:
            shutil.rmtree(self._folder, ignore_errors=True)

    async def call(self, name: str, arguments: JsonValue) -> str:
        """Run one exposed tool. Policy outcomes are returned as text, never raised."""
        if self._closed:
            return "Error: this session is closed."
        if id(self) in _ACTIVE.get():
            return "Error: a tool can't call other tools through the toolbox."
        async with self._lock:
            token = _ACTIVE.set(_ACTIVE.get() | {id(self)})
            try:
                out, waiting = await self._call(name, arguments)
                if self._auto_approve and waiting is not None and waiting.kind == "approval":
                    self._store.answer(waiting.id, "approve")
                    self.approvals.append(name)
                    out, _ = await self._call(name, arguments)
                return out
            finally:
                _ACTIVE.reset(token)

    async def _call(self, name: str, arguments: JsonValue) -> tuple[str, Item | None]:
        """The text to return, and the open item it is waiting for (if any)."""
        tool = self._tools.get(name)
        if tool is None:
            return (
                f"Error: no exposed tool has that name. The tools are {sorted(self._tools)}.",
                None,
            )
        try:
            parsed = tool.parse(arguments)
        except (ArgumentError, ValidationError):
            # use_tool returns the error text for these arguments and saves nothing
            return await self._host.use_tool(0, name, arguments), None
        index = self._store.external_index(self.run_id, STEP, name, parsed)
        try:
            return await self._host.use_tool(index, name, arguments), None
        except Paused:
            return self._waiting(name, parsed)
        except BudgetError as exc:
            return f"Blocked: {exc}. Don't try this action again.", None
        except AgentError as exc:
            return f"Error: {exc}", None

    def _waiting(self, name: str, parsed: dict[str, JsonValue]) -> tuple[str, Item | None]:
        wanted = _canonical(parsed)
        for item in self._store.open_items(self.run_id):
            details: Any = item.details
            if (
                isinstance(details, dict)
                and details.get("tool") == name
                and _canonical(details.get("arguments")) == wanted
            ):
                if item.kind == "uncertain":
                    return (
                        f"The result of {name} is unknown, so it was not repeated. Did the "
                        f"change happen? Ask a person to answer item `{item.id}` with done or "
                        "retry, then call this tool again with the same arguments."
                    ), item
                return (
                    f"Approval needed. Ask a person to answer item `{item.id}`, then call this "
                    "tool again with the same arguments."
                ), item
        text = "Waiting for a person to answer. Call this tool again with the same arguments."
        return text, None
