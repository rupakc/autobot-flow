"""The two ways a sandboxed call can end without a result."""

from __future__ import annotations

from pydantic import JsonValue

__all__ = ["SandboxRefused", "SandboxUncertain"]


class SandboxRefused(Exception):
    """Nothing was started. It is safe to try again with different arguments."""


class SandboxUncertain(Exception):
    """A process ran and what it changed is unknown. It is never retried automatically."""

    def __init__(self, message: str, outcome: dict[str, JsonValue]) -> None:
        super().__init__(message)
        self.outcome = outcome
