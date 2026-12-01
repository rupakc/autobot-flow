"""Try out a plan with fake models and tools. Nothing outside this process is called or changed."""

from __future__ import annotations

import itertools
import json
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from autobot_flow.actions.tools import Tool
from autobot_flow.adapters.base import Completion, Message, Model
from autobot_flow.app.runner import Event, Runner
from autobot_flow.sandbox.runtime import SandboxRuntime
from autobot_flow.sandbox.simulated import SimulatedSandbox
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.values import Budget
from autobot_flow.store.runs import RunStore

__all__ = ["SimulationReport", "fake_model", "fake_tools", "simulate"]

_MAX_TOOLS = 15


@dataclass(frozen=True)
class SimulationReport:
    """What would happen. ``approvals`` were approved only inside the simulation."""

    status: str
    order: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    approvals: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    sandbox: list[str] = field(default_factory=list)


def _sample(schema: JsonValue, root: Mapping[str, Any]) -> JsonValue:
    """Make a small example value for a JSON Schema."""
    if not isinstance(schema, dict):
        return "example"
    if "default" in schema:
        return schema["default"]
    if "const" in schema:
        return schema["const"]
    for key in ("enum", "examples"):
        options = schema.get(key)
        if isinstance(options, list) and options:
            return options[0]
    reference = schema.get("$ref")
    if isinstance(reference, str):
        return _sample(root.get("$defs", {}).get(reference.rsplit("/", 1)[-1]), root)
    choices = schema.get("anyOf")
    if isinstance(choices, list) and choices:
        return _sample(choices[0], root)
    kind = schema.get("type")
    if kind == "object":
        properties = schema.get("properties")
        required = schema.get("required")
        if not isinstance(properties, dict) or not isinstance(required, list):
            return {}
        return {str(name): _sample(properties.get(str(name)), root) for name in required}
    if kind == "array":
        return []
    if kind in ("integer", "number"):
        minimum = schema.get("minimum", 1)
        return minimum if isinstance(minimum, int | float) else 1
    return {"boolean": True, "null": None}.get(str(kind), "example")


class _FakeModel:
    """Uses each of the agent's tools once, then finishes."""

    name = "simulated"

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300.0
    ) -> Completion:
        tools = json.loads(messages[0].content.rsplit("\nTools:\n", 1)[1])[:_MAX_TOOLS]
        turn = sum(message.role == "assistant" for message in messages)
        reply: dict[str, Any] = {"type": "final", "output": "simulated result"}
        if turn < len(tools):
            schema = tools[turn]["arguments"]
            arguments = _sample(schema, schema)
            reply = {"type": "tool", "tool": tools[turn]["name"], "arguments": arguments}
        return Completion(json.dumps(reply), self.name, 0, 0)


def fake_model() -> Model:
    """The generic fake model: it uses each tool once, then finishes with a constant result."""
    return _FakeModel()


async def _fake_tool(**_: Any) -> dict[str, bool]:
    return {"simulated": True}


def fake_tools(tools: Mapping[str, Tool]) -> dict[str, Tool]:
    """The same tools, with their schemas, but each runs its own simulation or ``{"simulated": True}``."""
    return {
        name: replace(tool, function=tool.simulated or _fake_tool, contextual=False)
        for name, tool in tools.items()
    }


async def simulate(
    config: WorkflowConfig,
    plan: FlowPlan,
    tools: Mapping[str, Tool],
    inputs: dict[str, JsonValue],
    on_event: Callable[[Event], None] = lambda event: None,
    sandbox: SandboxRuntime | None = None,
) -> SimulationReport:
    """Run every step once, using the real rules, scheduler and store code."""
    events: list[Event] = []

    def record(event: Event) -> None:
        events.append(event)
        on_event(event)

    unlimited = config.model_copy(update={"budget": Budget()})
    fakes = fake_tools(tools)
    approvals: list[str] = []
    blocked: list[str] = []
    warnings: list[str] = []
    with tempfile.TemporaryDirectory(prefix="autobot-flow-") as folder:
        store = RunStore(Path(folder) / "simulation.db")
        run = store.create(
            unlimited.model_dump_json(),
            plan.model_dump_json(),
            inputs,
            [step.id for step in plan.steps],
        )
        while True:
            runner = Runner(
                run_id=run,
                store=store,
                config=unlimited,
                plan=plan,
                tools=fakes,
                model_for=lambda key: _FakeModel(),
                on_event=record,
                review=False,
                sandbox=sandbox or SimulatedSandbox(config.sandbox, Path(folder)),
                root=Path(folder),
            )
            result = await runner.drive()
            if not result.waiting:
                break
            for item in result.waiting:
                name = item.details.get("tool") if isinstance(item.details, dict) else ""
                approvals.append(f"{item.step}: {name}")
                store.answer(item.id, "approve")
        for step in plan.steps:
            messages = store.messages(run, step.id)
            for request, reply in itertools.pairwise(messages):
                if request.role != "assistant" or reply.role != "user":
                    continue
                name = json.loads(request.content).get("tool", "")
                if reply.content.startswith("Blocked:"):
                    blocked.append(f"{step.id}: {name}")
                elif reply.content.startswith("Error:"):
                    warnings.append(f"{step.id}: couldn't make example arguments for {name}")
    for agent in plan.agents:
        if len(agent.tools) > _MAX_TOOLS:
            warnings.append(f"{agent.name}: only the first {_MAX_TOOLS} tools were simulated")
    used = {
        tools[name].origin.removeprefix("mcp:")
        for agent in plan.agents
        for name in agent.tools
        if name in tools and tools[name].origin.startswith("mcp:")
    }
    warnings.extend(
        f"mcp.{server}: simulated from the pinned list; no server was started"
        for server in sorted(used)
    )
    gaps = list(
        dict.fromkeys(
            f"{event.step}: {event.message}" for event in events if event.kind == "sandbox"
        )
    )
    warnings.extend(gaps)
    return SimulationReport(
        result.status,
        [event.step for event in events if event.kind == "done"],
        [f"{event.step}: {event.message}" for event in events if event.kind == "tool"],
        approvals,
        blocked,
        warnings,
        result.errors,
        gaps,
    )
