"""Use a LangChain chat model as an autobot-flow model.

``langchain_core`` is imported only when a ``LangChainModel`` is built. The wrapped object must be
a real chat model: agents, graphs and runnables with tools are refused, because their own tools
would run without autobot-flow's rules. autobot-flow keeps its own JSON text protocol, so
``json_output`` is ignored and any tool call in a reply is an error.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from autobot_flow.adapters.base import Completion, Message, ModelError
from autobot_flow.adapters.frameworks._lazy import require

__all__ = ["LangChainModel", "Price"]

_NAME = re.compile(r"^[^:\s]+:\S+$")
_ROLES = {"system": "system", "user": "human", "assistant": "ai"}
_MILLION = Decimal(1_000_000)
_MESSAGE_LIMIT = 200
_RETRY_STATUS = frozenset({408, 409, 429})


@dataclass(frozen=True)
class Price:
    """USD per million tokens. Without one, cost is never reported."""

    input_per_million: Decimal
    output_per_million: Decimal

    def __post_init__(self) -> None:
        for value in (self.input_per_million, self.output_per_million):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError("a price must be a non-negative Decimal")

    def cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        return (
            Decimal(input_tokens) * self.input_per_million / _MILLION
            + Decimal(output_tokens) * self.output_per_million / _MILLION
        )


def _text(content: Any) -> str:
    """Only plain text counts: a string, or the text blocks of a list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif (
                isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            ):
                parts.append(block["text"])
        return "".join(parts)
    return ""


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _pair(first: Any, second: Any) -> tuple[int, int] | None:
    a, b = _count(first), _count(second)
    return None if a is None or b is None else (a, b)


def _usage(reply: Any) -> tuple[int, int] | None:
    """Token counts the reply really reports, or None. Nothing is estimated."""
    usage = getattr(reply, "usage_metadata", None)
    if isinstance(usage, dict):
        found = _pair(usage.get("input_tokens"), usage.get("output_tokens"))
        if found is not None:
            return found
    meta = getattr(reply, "response_metadata", None)
    token_usage = meta.get("token_usage") if isinstance(meta, dict) else None
    if isinstance(token_usage, dict):
        return _pair(token_usage.get("prompt_tokens"), token_usage.get("completion_tokens"))
    return None


def _status(exc: BaseException) -> int | None:
    value = getattr(exc, "status_code", None)
    if value is None:
        value = getattr(getattr(exc, "response", None), "status_code", None)
    return value if type(value) is int else None


class LangChainModel:
    """A ``Model`` backed by a LangChain chat model that you built and configured yourself."""

    def __init__(
        self, chat_model: object, *, name: str | None = None, price: Price | None = None
    ) -> None:
        base = require("langchain", "language_models").BaseChatModel
        if not isinstance(chat_model, base):
            raise ModelError(
                "expected a LangChain chat model (BaseChatModel). Agents, graphs and bound "
                "runnables are not accepted: their own tools would skip autobot-flow's rules"
            )
        if name is None:
            label = getattr(chat_model, "model_name", None) or getattr(chat_model, "model", None)
            kind = label if isinstance(label, str) and label else type(chat_model).__name__
            name = f"langchain:{kind}"
        if not _NAME.fullmatch(name):
            raise ModelError("the model name must look like provider:model")
        self._chat: Any = chat_model
        self._name = name
        self._price = price

    @property
    def name(self) -> str:
        return self._name

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300.0
    ) -> Completion:
        pairs = [(_ROLES[message.role], message.content) for message in messages]
        try:
            async with asyncio.timeout(timeout):
                reply = await self._chat.ainvoke(pairs)
        except TimeoutError:
            raise ModelError(
                f"{self._name} didn't answer in {timeout:g} seconds", retryable=True
            ) from None
        except Exception as exc:
            status = _status(exc)
            retryable = status is not None and (status in _RETRY_STATUS or status >= 500)
            detail = f"{type(exc).__name__}: {str(exc)[:_MESSAGE_LIMIT]}"
            raise ModelError(detail, retryable=retryable) from None
        if getattr(reply, "tool_calls", None) or getattr(reply, "invalid_tool_calls", None):
            raise ModelError(
                "the model replied with a tool call; autobot-flow handles tools itself"
            )
        text = _text(getattr(reply, "content", None))
        if not text.strip():
            raise ModelError("the model returned an empty reply")
        counts = _usage(reply)
        cost = None
        if counts is not None and self._price is not None:
            cost = self._price.cost(*counts)
        return Completion(
            text,
            self._name,
            None if counts is None else counts[0],
            None if counts is None else counts[1],
            cost,
        )
