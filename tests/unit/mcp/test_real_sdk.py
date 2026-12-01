"""The MCP SDK adapter, driven against a real stdio server in a real child process.

Every earlier adapter test used a stub ``mcp`` module. These tests run the real ``mcp`` package
(a ``dev`` dependency, so they always run) against ``fake_server.py``, started as a child process
over stdio. They pin the SDK facts the stub could only assume: a raising tool yields
``is_error=True``, a process that exits mid-call and a call that outruns its timeout both surface
as ``McpCallError``, a missing command is an ``McpConnectError``, the child does not inherit the
parent's environment, and a server that asks a question mid-call reaches no model or person.
"""

from __future__ import annotations

import asyncio
import functools
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

from autobot_flow.actions.mcp import McpHub
from autobot_flow.adapters.mcp_base import (
    McpCallError,
    McpConnectError,
    McpOutcomeUnknown,
    McpToolError,
    RawTool,
)
from autobot_flow.adapters.mcp_sdk import connect
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.mcp import (
    McpCatalog,
    McpServer,
    McpServerPin,
    McpToolDef,
    tool_digest,
    transport_digest,
)

_FAKE_SERVER = str(Path(__file__).with_name("fake_server.py"))


def _server(**overrides: Any) -> McpServer:
    """The fake server, started isolated (``-I``) so it loads nothing from the cwd."""
    return McpServer(command=[sys.executable, "-I", _FAKE_SERVER], timeout=10, **overrides)


SERVER = _server()


def _sync(fn: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    """Run an async test body on its own event loop (the suite has no async plugin)."""

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> None:
        asyncio.run(fn(*args, **kwargs))

    return run


@_sync
async def test_real_server_lists_and_calls() -> None:
    async with connect(SERVER, {}) as conn:
        names = {t.name for t in await conn.list_tools()}
        assert {"echo", "fail", "crash", "slow"} <= names
        result = await conn.call_tool("echo", {"text": "hi"}, 10)
        assert result.is_error is False and "hi" in result.text


@_sync
async def test_real_server_tool_error_is_is_error_true() -> None:
    async with connect(SERVER, {}) as conn:
        result = await conn.call_tool("fail", {"text": "x"}, 10)
        assert result.is_error is True


@_sync
async def test_real_server_crash_mid_call_is_a_call_error() -> None:
    # The child calls os._exit(3) while the request is in flight; the SDK raises MCPError
    # ("Connection closed"), which the adapter maps to McpCallError: an unknown outcome.
    async with connect(SERVER, {}) as conn:
        with pytest.raises(McpCallError):
            await conn.call_tool("crash", {}, 10)


@_sync
async def test_real_server_timeout_is_a_call_error() -> None:
    # The SDK's own read timeout fires first (MCPError "Request ... timed out"), before the
    # adapter's outer asyncio.timeout safety net; either way it is an McpCallError.
    async with connect(SERVER, {}) as conn:
        with pytest.raises(McpCallError):
            await conn.call_tool("slow", {"seconds": 5}, 0.3)


@_sync
async def test_missing_command_is_a_connect_error() -> None:
    with pytest.raises(McpConnectError):
        async with connect(McpServer(command=["definitely-not-a-command-xyz"]), {}):
            pass


@_sync
async def test_environment_is_not_inherited(monkeypatch: pytest.MonkeyPatch) -> None:
    # The variable is set in the parent, but the child's env is {**server.env, **env_from}, which
    # is empty here, so the child never sees it. (PATH still shows through the SDK's default
    # environment -- an allow-list of safe variables -- but an arbitrary secret does not.)
    monkeypatch.setenv("AUTOBOT_FLOW_TEST_SECRET", "s3cr3t")
    async with connect(SERVER, {}) as conn:
        secret = await conn.call_tool("show_env", {"name": "AUTOBOT_FLOW_TEST_SECRET"}, 10)
        # Positive control: the same show_env path returns a non-empty value for an allow-listed
        # variable, so an empty secret cannot be a false pass from a broken tool.
        allowed = await conn.call_tool("show_env", {"name": "PATH"}, 10)
    assert secret.is_error is False and secret.text == ""
    assert allowed.is_error is False and allowed.text != ""


@_sync
async def test_server_that_asks_a_question_does_not_reach_a_model_or_person() -> None:
    # The adapter opens the client with no elicitation callback and over a stdio transport with no
    # back-channel, so a server-initiated question cannot leave the server. The SDK raises MCPError
    # ("... no back-channel for server-initiated requests"), which the adapter maps to McpCallError.
    # Nothing is ever shown to a model or a person; the call's outcome is simply unknown.
    async with connect(SERVER, {}) as conn:
        with pytest.raises(McpCallError) as info:
            await conn.call_tool("ask", {}, 10)
        # Pin the real cause: the transport has no back-channel, so the server could not even send
        # the question. This distinguishes it from a generic timeout, which a silent hang would
        # produce instead. (Observed on mcp 2.3.0: "... no back-channel for server-initiated
        # requests".) The question text itself never reaches the caller.
        message = str(info.value).lower()
        assert "back-channel" in message
        assert "timed out" not in message and "name" not in message


def _catalog_from(tools: list[RawTool], server: McpServer) -> McpCatalog:
    """Pin every tool the real server offered. (``pin_servers`` is Task 11; built by hand here.)"""
    defs = [
        McpToolDef(
            name=t.name,
            description=t.description,
            input_schema=t.input_schema,
            annotations=t.annotations,
            digest=tool_digest(t.name, t.description, t.input_schema),
        )
        for t in tools
    ]
    return McpCatalog(servers={"s": McpServerPin(transport=transport_digest(server), tools=defs)})


@_sync
async def test_hub_end_to_end_against_the_real_server(tmp_path: Path) -> None:
    config = WorkflowConfig.model_validate(
        {"goal": "g", "mcp": {"s": {"command": SERVER.command, "timeout": 10}}}
    )
    server = config.mcp["s"]
    async with connect(server, {}) as conn:
        catalog = _catalog_from(await conn.list_tools(), server)

    hub = McpHub(catalog, {"s": server}, connect, root=tmp_path, environ={})
    try:
        ok: Any = await hub.call("s", "echo", {"text": "hi"})
        assert ok == {"text": "hi", "structured": {"result": "hi"}}

        with pytest.raises(McpToolError):
            await hub.call("s", "fail", {"text": "x"})

        with pytest.raises(McpCallError) as info:
            await hub.call("s", "crash", {})
        assert isinstance(info.value, McpOutcomeUnknown)

        # The crash dropped the session; the next call must reconnect on a fresh one and succeed.
        again: Any = await hub.call("s", "echo", {"text": "again"})
        assert again == {"text": "again", "structured": {"result": "again"}}
    finally:
        await hub.close()
