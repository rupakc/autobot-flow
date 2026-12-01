"""The one interface every model connection implements."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

__all__ = ["Completion", "Message", "Model", "ModelError"]


@dataclass(frozen=True)
class Message:
    """One message in a conversation."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class Completion:
    """A model's reply. Usage and cost are None when the provider doesn't report them."""

    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None


class ModelError(Exception):
    """A model call failed. ``retryable`` is true when trying again may help."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class Model(Protocol):
    """A text model. Tool calls are handled by autobot-flow, not by the provider."""

    @property
    def name(self) -> str:
        """The ``provider:model`` name from the config."""
        ...

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300.0
    ) -> Completion:
        """Return one reply, or raise ModelError. ``json_output`` asks for a single JSON object."""
        ...
