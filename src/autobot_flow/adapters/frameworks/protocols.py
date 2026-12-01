"""What an outbound framework adapter is allowed to use.

An adapter receives a ``GovernedTools`` object and nothing else: two methods, no store, no policy
and no raw tool function. Every call goes through autobot-flow's rules and records.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from pydantic import JsonValue

from autobot_flow.spec.flow import Effect, Risk

__all__ = ["GovernedTools", "ToolSpec"]


@dataclass(frozen=True)
class ToolSpec:
    """What a foreign framework needs to describe one tool to its model."""

    name: str
    description: str
    schema: dict[str, JsonValue]
    effect: Effect
    risk: Risk


class GovernedTools(Protocol):
    """The only way a foreign framework reaches a tool."""

    def specs(self) -> list[ToolSpec]:
        """The exposed tools, as copies."""
        ...

    async def call(self, name: str, arguments: JsonValue) -> str:
        """Run one tool through the rules and records. Policy outcomes come back as text."""
        ...
