"""pin_servers: lists tools, never calls one, and keeps old pins when something goes wrong."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from autobot_flow.actions.mcp import pin_servers
from autobot_flow.adapters.mcp_base import McpConnectError, RawTool
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.mcp import (
    McpCatalog,
    McpServerPin,
    McpToolDef,
    tool_digest,
    transport_digest,
)
from autobot_flow.spec.values import FlowError

SCHEMA: dict[str, Any] = {"type": "object"}
CONFIG = WorkflowConfig.model_validate(
    {"goal": "g", "mcp": {"s": {"command": ["run"]}, "t": {"command": ["other"]}}}
)


def pin(
    config: WorkflowConfig, catalog: McpCatalog, connector: Any, **kw: Any
) -> tuple[McpCatalog, list[str]]:
    return asyncio.run(pin_servers(config, catalog, connector, root=Path("."), environ={}, **kw))


def test_pin_lists_sorts_digests_and_never_calls_a_tool(FakeConnection: Any, FakeConnector: Any):
    conn = FakeConnection([RawTool("b", "d", SCHEMA, {}), RawTool("a", "d", SCHEMA, {})])
    conn2 = FakeConnection([])
    catalog, problems = pin(CONFIG, McpCatalog(), FakeConnector(conn, conn2))
    assert problems == []
    assert [t.name for t in catalog.servers["s"].tools] == ["a", "b"]
    assert catalog.servers["s"].transport == transport_digest(CONFIG.mcp["s"])
    assert catalog.servers["s"].tools[0].digest == tool_digest("a", "d", SCHEMA)
    assert conn.calls == [] and conn2.calls == []


def test_bad_schema_and_duplicates_are_reported_and_left_out(
    FakeConnection: Any, FakeConnector: Any
):
    bad: dict[str, Any] = {"type": "object", "properties": {"x": {"$ref": "#/nope"}}}
    conn = FakeConnection(
        [
            RawTool("ok", "d", SCHEMA, {}),
            RawTool("bad", "d", bad, {}),
            RawTool("dup", "d", SCHEMA, {}),
            RawTool("dup", "e", SCHEMA, {}),
        ]
    )
    catalog, problems = pin(CONFIG, McpCatalog(), FakeConnector(conn), names=["s"])
    assert [t.name for t in catalog.servers["s"].tools] == ["ok"]
    assert any("'bad'" in p for p in problems)
    assert any("'dup'" in p for p in problems)
    assert len(problems) == 2


def test_failed_server_keeps_its_old_pin_and_is_reported(FakeConnector: Any):
    old = McpServerPin(
        transport="old",
        tools=[McpToolDef(name="x", description="", input_schema={}, digest="d")],
    )
    existing = McpCatalog(servers={"s": old})
    catalog, problems = pin(
        CONFIG, existing, FakeConnector(fail_with=McpConnectError("boom")), names=["s"]
    )
    assert catalog.servers["s"] is old
    assert len(problems) == 1 and "boom" in problems[0] and problems[0].startswith("s:")


def test_unselected_servers_keep_their_pin(FakeConnection: Any, FakeConnector: Any):
    kept = McpServerPin(transport="keep", tools=[])
    existing = McpCatalog(servers={"t": kept})
    conn = FakeConnection([RawTool("a", "d", SCHEMA, {})])
    catalog, _ = pin(CONFIG, existing, FakeConnector(conn), names=["s"])
    assert catalog.servers["t"] is kept
    assert [t.name for t in catalog.servers["s"].tools] == ["a"]


def test_unknown_server_name_is_an_error(FakeConnector: Any):
    with pytest.raises(FlowError):
        pin(CONFIG, McpCatalog(), FakeConnector(), names=["nope"])


def test_annotations_are_stored_but_do_not_change_the_digest(
    FakeConnection: Any, FakeConnector: Any
):
    conn = FakeConnection([RawTool("a", "d", SCHEMA, {"readOnlyHint": True})])
    catalog, _ = pin(CONFIG, McpCatalog(), FakeConnector(conn), names=["s"])
    tool = catalog.servers["s"].tools[0]
    assert tool.annotations == {"readOnlyHint": True}
    assert tool.digest == tool_digest("a", "d", SCHEMA)


def test_missing_secret_variable_and_cwd_are_handled(FakeConnection: Any, FakeConnector: Any):
    config = WorkflowConfig.model_validate(
        {"goal": "g", "mcp": {"s": {"command": ["run"], "env_from": ["TOKEN"], "cwd": "sub"}}}
    )
    connector = FakeConnector(FakeConnection([]))
    catalog, problems = asyncio.run(
        pin_servers(config, McpCatalog(), connector, root=Path("/r"), environ={})
    )
    assert catalog.servers == {} and "TOKEN" in problems[0]
    catalog, problems = asyncio.run(
        pin_servers(config, McpCatalog(), connector, root=Path("/r"), environ={"TOKEN": "v"})
    )
    assert problems == [] and connector.servers[0].cwd == str(Path("/r") / "sub")
