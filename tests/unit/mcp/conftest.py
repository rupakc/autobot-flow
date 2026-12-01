"""Fakes and fixtures for the MCP hub tests. Only made-up names and tokens appear here."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from autobot_flow.actions.mcp import McpHub
from autobot_flow.adapters.mcp_base import RawResult, RawTool
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.mcp import (
    McpCatalog,
    McpServer,
    McpServerPin,
    McpToolDef,
    tool_digest,
    transport_digest,
)

# The one tool the hub_for catalog pins. Everything is made up.
_RAW = RawTool("make", "make a thing", {"type": "object"}, {})


class _FakeConnection:
    """Records its calls and replays a queue of outcomes; empty outcomes mean a plain success.

    Each outcome is either a :class:`RawResult` to return or a ``BaseException`` to raise from
    ``call_tool``. ``hold``, when set to an ``asyncio.Event``, makes ``call_tool`` wait on it so a
    test can cancel a caller mid-call. ``active``/``max_active`` prove calls never overlap.
    """

    def __init__(
        self,
        tools: Sequence[RawTool],
        outcomes: Sequence[RawResult | BaseException] = (),
        on_call: Callable[[str, dict[str, JsonValue]], None] = lambda name, args: None,
        list_error: BaseException | None = None,
    ) -> None:
        self.tools = list(tools)
        self.outcomes: list[RawResult | BaseException] = list(outcomes)
        self.on_call = on_call
        self.list_error = list_error
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []
        self.listed = 0
        self.active = 0
        self.max_active = 0
        self.hold: asyncio.Event | None = None

    async def list_tools(self) -> list[RawTool]:
        self.listed += 1
        if self.list_error is not None:
            raise self.list_error
        return list(self.tools)

    async def call_tool(
        self, name: str, arguments: dict[str, JsonValue], timeout: float
    ) -> RawResult:
        self.calls.append((name, arguments))
        self.on_call(name, arguments)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0)
            if self.hold is not None:
                await self.hold.wait()
            if not self.outcomes:
                return RawResult(False, "ok")
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        finally:
            self.active -= 1


class _FakeConnector:
    """A Connector that hands out queued connections and counts opens and closes."""

    def __init__(
        self,
        *connections: _FakeConnection,
        fail_with: BaseException | None = None,
        connect_gate: asyncio.Event | None = None,
    ) -> None:
        self._connections = list(connections)
        self._fail_with = fail_with
        self._connect_gate = connect_gate
        self.opened = 0
        self.closed = 0
        self.servers: list[McpServer] = []
        self.environs: list[Mapping[str, str]] = []

    def __call__(self, server: McpServer, environ: Mapping[str, str]) -> Any:
        self.servers.append(server)
        self.environs.append(environ)
        return self._open()

    @asynccontextmanager
    async def _open(self) -> Any:
        if self._connect_gate is not None:
            await self._connect_gate.wait()  # stay mid-connect until the test releases us
        if self._fail_with is not None:
            raise self._fail_with
        conn = self._connections.pop(0)
        self.opened += 1
        try:
            yield conn
        finally:
            self.closed += 1


@pytest.fixture
def FakeConnection() -> type[_FakeConnection]:
    return _FakeConnection


@pytest.fixture
def FakeConnector() -> type[_FakeConnector]:
    return _FakeConnector


@pytest.fixture
def RAW() -> RawTool:
    return _RAW


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    """One event loop per test, kept open through fixture teardown so hub_for can close hubs."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    loop.close()
    asyncio.set_event_loop(None)


@pytest.fixture
def hub_for(loop: asyncio.AbstractEventLoop, tmp_path: Path) -> Iterator[Callable[..., McpHub]]:
    """Build a hub whose catalog pins the tool ``make`` for server ``s`` rooted at ``tmp_path``.

    Pass either a single connection (wrapped in a counting connector) or an explicit connector.
    ``env_from``/``environ``/``cwd`` tune the one server. Every hub is closed at teardown.
    """
    created: list[McpHub] = []

    def make(
        conn: _FakeConnection | None = None,
        *,
        connector: _FakeConnector | None = None,
        env_from: Sequence[str] = (),
        environ: Mapping[str, str] | None = None,
        cwd: str | None = None,
        pin: bool = True,
    ) -> McpHub:
        if connector is None:
            assert conn is not None, "pass a connection or a connector"
            connector = _FakeConnector(conn)
        server_cfg: dict[str, JsonValue] = {"command": ["run"], "env_from": list(env_from)}
        if cwd is not None:
            server_cfg["cwd"] = cwd
        config = WorkflowConfig.model_validate({"goal": "g", "mcp": {"s": server_cfg}})
        server = config.mcp["s"]
        pin_def = McpServerPin(
            transport=transport_digest(server),
            tools=[
                McpToolDef(
                    name=_RAW.name,
                    description=_RAW.description,
                    input_schema=_RAW.input_schema,
                    annotations=_RAW.annotations,
                    digest=tool_digest(_RAW.name, _RAW.description, _RAW.input_schema),
                )
            ],
        )
        catalog = McpCatalog(servers={"s": pin_def}) if pin else McpCatalog()
        hub = McpHub(catalog, {"s": server}, connector, root=tmp_path, environ=environ)
        created.append(hub)
        return hub

    yield make
    for hub in created:
        loop.run_until_complete(hub.close())
