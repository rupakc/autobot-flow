"""The adapter that speaks to a real MCP server through the optional ``mcp`` package.

This is the only file that imports ``mcp`` (and ``httpx2``), and it does so only inside functions,
so importing autobot-flow never loads the extra. ``typing.Any`` appears only where SDK objects
cross in. Every error raised here is scrubbed of this server's secret values first, because the
hub re-raises unknown-outcome errors as they are.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import unicodedata
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from pydantic import JsonValue
from pydantic_core import to_jsonable_python

from autobot_flow.adapters.mcp_base import (
    McpCallError,
    McpConnectError,
    McpConnection,
    McpUnavailable,
    RawResult,
    RawTool,
)
from autobot_flow.spec.mcp import McpServer

__all__ = ["CONNECT_TIMEOUT", "connect", "sdk_status"]

CONNECT_TIMEOUT = 30.0
_MAX_PAGES = 50
_MESSAGE_LIMIT = 1000
_INSTALL_HINT = "install the extra: pip install 'autobot-flow[mcp]'"

_log = logging.getLogger(__name__)
_Scrub = Callable[[str], str]


def sdk_status() -> tuple[bool, str]:
    """Whether the ``mcp`` package is installed, found without importing it."""
    if importlib.util.find_spec("mcp") is None:
        return False, _INSTALL_HINT
    return True, "ready"


def _scrubber(secrets: list[str]) -> _Scrub:
    ordered = sorted((s for s in secrets if s), key=len, reverse=True)

    def scrub(text: str) -> str:
        for secret in ordered:
            text = text.replace(secret, "[hidden]")
        return text

    return scrub


def _describe(exc: BaseException, scrub: _Scrub) -> str:
    """``Type: message`` with the message scrubbed, then cleaned of control characters and cut."""
    message = "".join(
        ch for ch in scrub(str(exc)) if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    )[:_MESSAGE_LIMIT]
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _lookup(names: list[str], environ: Mapping[str, str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for name in names:
        value = environ.get(name, "")
        if not value:
            raise McpConnectError(f"the environment variable '{name}' is not set or is empty")
        values[name] = value
    return values


def _json(value: Any) -> JsonValue:
    result: JsonValue = to_jsonable_python(value)
    return result


class _SdkConnection:
    """Wraps a connected SDK ``Client`` as an :class:`McpConnection`."""

    def __init__(self, client: Any, scrub: _Scrub) -> None:
        self._client = client
        self._scrub = scrub

    async def list_tools(self) -> list[RawTool]:
        tools: list[RawTool] = []
        cursor: str | None = None
        for _ in range(_MAX_PAGES):
            try:
                page = await self._client.list_tools(cursor=cursor)
            except Exception as exc:
                raise McpConnectError(_describe(exc, self._scrub)) from None
            for tool in page.tools:
                annotations = tool.annotations
                tools.append(
                    RawTool(
                        name=tool.name,
                        description=tool.description or "",
                        input_schema=_json(tool.input_schema),  # type: ignore[arg-type]
                        annotations=(
                            _json(annotations.model_dump(exclude_none=True))  # type: ignore[arg-type]
                            if annotations is not None
                            else {}
                        ),
                    )
                )
            cursor = page.next_cursor
            if cursor is None:
                return tools
        raise McpConnectError("too many pages")

    async def call_tool(
        self, name: str, arguments: dict[str, JsonValue], timeout: float
    ) -> RawResult:
        try:
            async with asyncio.timeout(timeout + 5):
                result = await self._client.call_tool(name, arguments, read_timeout_seconds=timeout)
        except TimeoutError:
            raise McpCallError(f"timed out after {timeout:g} seconds") from None
        except Exception as exc:
            raise McpCallError(_describe(exc, self._scrub)) from None
        return self._map(result)

    @staticmethod
    def _map(result: Any) -> RawResult:
        texts: list[str] = []
        omitted: list[str] = []
        for block in result.content or []:
            if block.type == "text":
                texts.append(block.text)
                continue
            mime = getattr(block, "mime_type", None) or getattr(block, "mimeType", None)
            omitted.append(f"[{mime or block.type} omitted]")
        structured = result.structured_content
        return RawResult(
            is_error=bool(result.is_error),
            text="\n".join(texts),
            structured=None if structured is None else _json(structured),
            omitted=tuple(omitted),
        )


@asynccontextmanager
async def connect(server: McpServer, environ: Mapping[str, str]) -> AsyncIterator[McpConnection]:
    """Open a connection to ``server``; closes it (and any HTTP client) on exit."""
    try:
        from mcp import Client, StdioServerParameters
    except ImportError:
        raise McpUnavailable(_INSTALL_HINT) from None

    env_values = _lookup(server.env_from, environ)
    header_values = _lookup(list(server.headers_from.values()), environ)
    scrub = _scrubber([*env_values.values(), *header_values.values()])

    stack = AsyncExitStack()
    try:
        connection = await _open(
            stack, server, header_values, env_values, scrub, Client, StdioServerParameters
        )
        yield connection
    finally:
        # Teardown is best-effort: a close failure must neither mask the caller's outcome nor
        # surface a message (which may embed a secret). Cancellation and other BaseExceptions
        # still propagate; the caller's own exceptions are never touched here.
        try:
            await stack.aclose()
        except Exception as exc:
            _log.debug("mcp close failed: %s", _describe(exc, scrub))


async def _open(
    stack: AsyncExitStack[bool | None],
    server: McpServer,
    header_values: dict[str, str],
    env_values: dict[str, str],
    scrub: _Scrub,
    client_cls: Any,
    params_cls: Any,
) -> _SdkConnection:
    try:
        target: Any
        if server.command:
            target = params_cls(
                command=server.command[0],
                args=server.command[1:],
                env={**server.env, **env_values},
                cwd=server.cwd,
            )
        elif server.headers_from:
            import httpx2
            from mcp.client.streamable_http import streamable_http_client

            http = httpx2.AsyncClient(
                headers={h: header_values[v] for h, v in server.headers_from.items()}
            )
            stack.push_async_callback(http.aclose)
            target = streamable_http_client(server.url or "", http_client=http)
        else:
            target = server.url
        async with asyncio.timeout(CONNECT_TIMEOUT):
            client = await stack.enter_async_context(client_cls(target))
    except TimeoutError:
        raise McpConnectError(f"timed out after {CONNECT_TIMEOUT:g} seconds") from None
    except Exception as exc:
        raise McpConnectError(_describe(exc, scrub)) from None
    return _SdkConnection(client, scrub)
