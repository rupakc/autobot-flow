"""Use a LangChain chat model as an autobot-flow model.

``langchain_core`` is imported only when a ``LangChainModel`` is built. The wrapped object must be
a real chat model: agents, graphs and runnables with tools are refused, because their own tools
would run without autobot-flow's rules. autobot-flow keeps its own JSON text protocol, so
``json_output`` is ignored and any tool call in a reply is an error.
"""

from __future__ import annotations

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


@dataclass(frozen=True)
class Price:
    """USD per million tokens. Without one, cost is never reported."""

    input_per_million: Decimal
    output_per_million: Decimal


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
        reply = await self._chat.ainvoke(pairs)
        if getattr(reply, "tool_calls", None) or getattr(reply, "invalid_tool_calls", None):
            raise ModelError(
                "the model replied with a tool call; autobot-flow handles tools itself"
            )
        text = _text(getattr(reply, "content", None))
        if not text.strip():
            raise ModelError("the model returned an empty reply")
        return Completion(text, self._name)
