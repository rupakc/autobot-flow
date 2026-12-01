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
from collections.abc import Callable, Iterable, Mapping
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


def _error(message: str) -> FlowError:
    return FlowError((Problem("E_TOOLBOX", "expose", message),))


def _no_model(key: str) -> Model:
    raise ModelError("an external session has no model")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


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
        """Mark the session run completed."""
        self._store.finish(self.run_id, "completed")

    async def call(self, name: str, arguments: JsonValue) -> str:
        """Run one exposed tool. Policy outcomes are returned as text, never raised."""
        async with self._lock:
            return await self._call(name, arguments)

    async def _call(self, name: str, arguments: JsonValue) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: no exposed tool has that name. The tools are {sorted(self._tools)}."
        try:
            parsed = tool.parse(arguments)
        except (ArgumentError, ValidationError):
            return await self._host.use_tool(0, name, arguments)  # the error text; saves nothing
        index = self._store.external_index(self.run_id, STEP, name, parsed)
        try:
            return await self._host.use_tool(index, name, arguments)
        except Paused:
            return self._waiting(name, parsed)
        except BudgetError as exc:
            return f"Blocked: {exc}. Don't try this action again."
        except AgentError as exc:
            return f"Error: {exc}"

    def _waiting(self, name: str, parsed: dict[str, JsonValue]) -> str:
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
                    )
                return (
                    f"Approval needed. Ask a person to answer item `{item.id}`, then call this "
                    "tool again with the same arguments."
                )
        return "Waiting for a person to answer. Call this tool again with the same arguments."
