"""Shared builders for the toolbox tests."""

from __future__ import annotations

from typing import Any

from autobot_flow.adapters.frameworks.protocols import ToolSpec
from autobot_flow.spec.config import WorkflowConfig

ALLOW: list[dict[str, Any]] = [{"action": "*", "effect": "allow", "approval": "never"}]


def make_config(**settings: Any) -> WorkflowConfig:
    return WorkflowConfig.model_validate({"goal": "Test", **settings})


class StubToolbox:
    """A stand-in for GovernedTools that records how an adapter uses it."""

    def __init__(self, specs: list[ToolSpec], reply: str = "ok") -> None:
        self._specs = specs
        self.reply = reply
        self.calls: list[tuple[str, Any]] = []
        self.touched: set[str] = set()

    def specs(self) -> list[ToolSpec]:
        self.touched.add("specs")
        return list(self._specs)

    async def call(self, name: str, arguments: Any) -> str:
        self.touched.add("call")
        self.calls.append((name, arguments))
        return self.reply


def spec(name: str, description: str = "Does it.") -> ToolSpec:
    return ToolSpec(
        name,
        description,
        {"type": "object", "properties": {"x": {"type": "integer"}}, "additionalProperties": False},
        "change",
        "high",
    )
