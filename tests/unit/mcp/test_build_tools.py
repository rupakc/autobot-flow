import asyncio

import pytest
from pydantic import BaseModel, JsonValue

from autobot_flow.actions.mcp import build_tools
from autobot_flow.actions.tools import Tool, collect, tool
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.mcp import (
    McpCatalog,
    McpServerPin,
    McpToolDef,
    tool_digest,
    transport_digest,
)
from autobot_flow.spec.values import FlowError


class FakeHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, JsonValue]]] = []

    async def call(self, server: str, tool: str, arguments: dict[str, JsonValue]) -> JsonValue:
        self.calls.append((server, tool, arguments))
        return {"ok": True}


def pinned(
    name: str,
    description: str = "d",
    schema: dict[str, JsonValue] | None = None,
    annotations: dict[str, JsonValue] | None = None,
) -> McpToolDef:
    schema = schema if schema is not None else {"type": "object"}
    return McpToolDef(
        name=name,
        description=description,
        input_schema=schema,
        annotations=annotations or {},
        digest=tool_digest(name, description, schema),
    )


def make(tools: list[McpToolDef], **server: object) -> tuple[WorkflowConfig, McpCatalog]:
    config = WorkflowConfig.model_validate(
        {"goal": "g", "mcp": {"s": {"command": ["a"], **server}}}
    )
    pin = McpServerPin(transport=transport_digest(config.mcp["s"]), tools=tools)
    return config, McpCatalog(servers={"s": pin})


def test_names_origin_and_defaults_are_conservative() -> None:
    config, catalog = make([pinned("search", annotations={"readOnlyHint": True})])
    [t] = build_tools(config, catalog, FakeHub())
    assert (t.name, t.origin, t.effect, t.risk) == ("mcp.s.search", "mcp:s", "change", "high")


def test_server_annotations_never_lower_risk_or_effect() -> None:
    annotations: dict[str, JsonValue] = {
        "readOnlyHint": True,
        "idempotentHint": True,
        "destructiveHint": False,
    }
    config, catalog = make([pinned("a", annotations=annotations)])
    [t] = build_tools(config, catalog, FakeHub())
    assert (t.effect, t.risk) == ("change", "high")


def test_expose_filters_by_pattern_and_order_is_sorted() -> None:
    config, catalog = make([pinned("get_b"), pinned("get_a"), pinned("delete_a")], expose=["get_*"])
    assert [t.name for t in build_tools(config, catalog, FakeHub())] == [
        "mcp.s.get_a",
        "mcp.s.get_b",
    ]


def test_unpinned_server_gives_no_tools() -> None:
    config, _ = make([])
    assert build_tools(config, McpCatalog(), FakeHub()) == []


def test_facts_apply_and_conflicts_resolve_to_the_safer_value() -> None:
    config, catalog = make(
        [pinned("get_x"), pinned("get_secret"), pinned("put_x")],
        facts={
            "get_*": {"effect": "read", "risk": "low"},
            "*secret": {"effect": "change"},
            "put_x": {"risk": "low"},
        },
    )
    by = {t.name: (t.effect, t.risk) for t in build_tools(config, catalog, FakeHub())}
    assert by["mcp.s.get_x"] == ("read", "low")
    assert by["mcp.s.get_secret"] == ("change", "low")
    assert by["mcp.s.put_x"] == ("change", "low")


def test_conflicting_risk_facts_resolve_to_high_and_effect_only_keeps_high_risk() -> None:
    config, catalog = make(
        [pinned("audit_x"), pinned("look")],
        facts={
            "audit_*": {"risk": "high"},
            "*_x": {"risk": "low"},
            "look": {"effect": "read"},
        },
    )
    by = {t.name: (t.effect, t.risk) for t in build_tools(config, catalog, FakeHub())}
    assert by["mcp.s.audit_x"] == ("change", "high")
    assert by["mcp.s.look"] == ("read", "high")


def test_description_is_labelled_cleaned_and_cut() -> None:
    config, catalog = make([pinned("t", description="hi\x00\x1b[31m\ta\nb" + "x" * 5000)])
    [t] = build_tools(config, catalog, FakeHub())
    assert t.description.startswith("[MCP server s] hi[31m\ta\nb")
    assert "\x00" not in t.description and "\x1b" not in t.description
    assert len(t.description) <= 1000 + len("[MCP server s] ")


def test_bad_schema_is_skipped() -> None:
    config, catalog = make([pinned("good"), pinned("bad", schema={"type": 7})])
    assert [t.name for t in build_tools(config, catalog, FakeHub())] == ["mcp.s.good"]


def test_function_forwards_to_the_hub_with_the_server_tool_name() -> None:
    hub = FakeHub()
    config, catalog = make([pinned("search")])
    [t] = build_tools(config, catalog, hub)
    assert asyncio.run(t.call({"q": "x"})) == {"ok": True}
    assert hub.calls == [("s", "search", {"q": "x"})]


def test_name_collision_with_a_python_tool_uses_the_existing_error() -> None:
    config, catalog = make([pinned("search")])
    [mcp_tool] = build_tools(config, catalog, FakeHub())

    @tool(name="mcp.s.search")
    def clash() -> str:
        return "x"

    class _M(BaseModel):
        pass

    holder = Tool(mcp_tool.name, "d", "change", "high", _M, mcp_tool.function, mcp_tool.json_schema)
    holder_fn = mcp_tool.function
    holder_fn.__autobot_tool__ = holder  # type: ignore[attr-defined]
    with pytest.raises(FlowError, match="two tools are named"):
        collect([clash, holder_fn])
