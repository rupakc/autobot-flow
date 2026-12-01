"""The connection interface the MCP hub drives. This file never imports the ``mcp`` package.

The hub (in ``autobot_flow.actions.mcp``) talks to a server only through an :class:`McpConnection`.
A real connection that speaks the protocol lives in a separate adapter that does import ``mcp``;
keeping the interface here lets the hub, its tests and the rest of the base install stay free of
the optional dependency.

The error classes draw the one line that matters for safety: whether a tool call may have reached
the server. :class:`McpConnectError` (and :class:`McpUnavailable`) mean nothing was sent, so the
caller is free to treat the failure as "changed nothing". :class:`McpOutcomeUnknown` and its two
subclasses mean a request may have run, so the outcome is unknown and must never be presented as a
clean failure. None of these is a ``ToolError``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import JsonValue

from autobot_flow.spec.mcp import McpServer

__all__ = [
    "Connector",
    "McpCallError",
    "McpConnectError",
    "McpConnection",
    "McpOutcomeUnknown",
    "McpToolError",
    "McpUnavailable",
    "RawResult",
    "RawTool",
]


@dataclass(frozen=True)
class RawTool:
    """One tool exactly as a server described it, before autobot-flow interprets anything."""

    name: str
    description: str
    input_schema: dict[str, JsonValue]
    annotations: dict[str, JsonValue]


@dataclass(frozen=True)
class RawResult:
    """One tool result. ``omitted`` notes name the non-text parts the connection dropped."""

    is_error: bool
    text: str
    structured: JsonValue = None
    omitted: tuple[str, ...] = field(default=())


class McpConnection(Protocol):
    """A live connection to one MCP server. One call at a time; the hub serializes callers."""

    async def list_tools(self) -> list[RawTool]:
        """Every tool the server offers, across all pages."""
        ...

    async def call_tool(
        self, name: str, arguments: dict[str, JsonValue], timeout: float
    ) -> RawResult:
        """Call one tool once. Never retries; a timeout is an unknown outcome, not a clean fail."""
        ...


Connector = Callable[[McpServer, Mapping[str, str]], AbstractAsyncContextManager[McpConnection]]
"""Opens a connection to a server. The context manager owns the connection's whole lifetime."""


class McpUnavailable(Exception):
    """The optional ``mcp`` extra is not installed, so no server can be reached."""


class McpConnectError(Exception):
    """A connection failed before any request could have reached the server."""


class McpOutcomeUnknown(Exception):
    """A request may have reached the server; whether it ran, and with what effect, is unknown."""


class McpToolError(McpOutcomeUnknown):
    """The server returned a result it marked as an error. The tool may have changed things."""


class McpCallError(McpOutcomeUnknown):
    """A transport or protocol failure after the request was sent. The outcome is unknown."""
