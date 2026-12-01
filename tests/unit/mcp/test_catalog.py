from pathlib import Path

import pytest

from autobot_flow.actions.mcp import (
    LOCK_NAME,
    check_pinned,
    exposed_digest,
    load_catalog,
    save_catalog,
)
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import plan_source
from autobot_flow.spec.mcp import (
    McpCatalog,
    McpFacts,
    McpServer,
    McpServerPin,
    McpToolDef,
    tool_digest,
    transport_digest,
)
from autobot_flow.spec.values import FlowError

PIN_TOOL = McpToolDef(
    name="t",
    description="d",
    input_schema={"type": "object"},
    annotations={},
    digest=tool_digest("t", "d", {"type": "object"}),
)


def test_tool_digest_depends_on_name_description_and_schema_only() -> None:
    a = tool_digest("t", "d", {"type": "object"})
    assert a == tool_digest("t", "d", {"type": "object"})
    assert (
        len(
            {
                a,
                tool_digest("u", "d", {"type": "object"}),
                tool_digest("t", "e", {"type": "object"}),
                tool_digest("t", "d", {"type": "object", "required": []}),
            }
        )
        == 4
    )


def test_transport_digest_ignores_timeout_expose_and_facts() -> None:
    base = McpServer(command=["a"])
    assert transport_digest(base) == transport_digest(
        McpServer(command=["a"], timeout=5, expose=["x"], facts={"x": McpFacts(effect="read")})
    )
    assert transport_digest(base) != transport_digest(McpServer(command=["b"]))
    assert transport_digest(base) != transport_digest(McpServer(command=["a"], env_from=["T"]))
    assert transport_digest(McpServer(url="https://h.example/x")) != transport_digest(base)


def test_catalog_round_trips_and_missing_file_is_empty(tmp_path: Path) -> None:
    path = tmp_path / LOCK_NAME
    assert load_catalog(path) == McpCatalog()
    catalog = McpCatalog(servers={"s": McpServerPin(transport="x", tools=[PIN_TOOL])})
    save_catalog(path, catalog)
    assert load_catalog(path) == catalog
    assert path.read_text().endswith("\n")
    assert '  "schema_version"' in path.read_text()
    assert not list(tmp_path.glob("*.tmp"))


def test_save_cleans_up_when_replace_fails(tmp_path: Path) -> None:
    target = tmp_path / "dir"
    target.mkdir()
    with pytest.raises(OSError):
        save_catalog(target, McpCatalog())
    assert not list(tmp_path.glob("*.tmp"))


def test_corrupt_or_unknown_lock_is_a_clear_error(tmp_path: Path) -> None:
    path = tmp_path / LOCK_NAME
    path.write_text("{not json")
    with pytest.raises(FlowError, match="E_MCP_LOCK"):
        load_catalog(path)
    path.write_text('{"schema_version": 2, "servers": {}}')
    with pytest.raises(FlowError, match="E_MCP_LOCK"):
        load_catalog(path)


def test_unreadable_lock_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(FlowError, match="E_MCP_LOCK"):
        load_catalog(tmp_path)


def test_check_pinned_names_the_fix() -> None:
    config = WorkflowConfig.model_validate({"goal": "g", "mcp": {"s": {"command": ["a"]}}})
    with pytest.raises(FlowError, match="autobot-flow mcp pin") as info:
        check_pinned(config, McpCatalog())
    assert info.value.problems[0].code == "E_MCP_NOT_PINNED"
    stale = McpCatalog(servers={"s": McpServerPin(transport="old", tools=[])})
    with pytest.raises(FlowError, match="changed since"):
        check_pinned(config, stale)
    good = McpCatalog(
        servers={"s": McpServerPin(transport=transport_digest(config.mcp["s"]), tools=[])}
    )
    check_pinned(config, good)


def _config(**server: object) -> WorkflowConfig:
    return WorkflowConfig.model_validate({"goal": "g", "mcp": {"s": {"command": ["a"], **server}}})


def _catalog(*tools: McpToolDef) -> McpCatalog:
    return McpCatalog(servers={"s": McpServerPin(transport="x", tools=list(tools))})


def test_exposed_digest_tracks_exposure_and_tool_changes_only() -> None:
    other = McpToolDef(name="u", digest=tool_digest("u", "", {}))
    both = _catalog(PIN_TOOL, other)
    base = exposed_digest(_config(), both)
    assert base == exposed_digest(_config(), _catalog(other, PIN_TOOL))
    assert base != exposed_digest(_config(expose=["t"]), both)
    changed = PIN_TOOL.model_copy(update={"digest": "sha256:other"})
    assert base != exposed_digest(_config(), _catalog(changed, other))
    assert base == exposed_digest(_config(timeout=5, facts={"t": {"effect": "read"}}), both)
    assert exposed_digest(_config(), McpCatalog()) == exposed_digest(_config(), _catalog())


def test_plan_source_is_unchanged_without_mcp_and_changes_with_it() -> None:
    plain = WorkflowConfig.model_validate({"goal": "g"})
    assert plan_source(plain) == plan_source(plain, "")
    assert plan_source(plain) == plan_source(plain, "ignored-when-no-mcp")
    with_mcp = WorkflowConfig.model_validate({"goal": "g", "mcp": {"s": {"command": ["a"]}}})
    assert plan_source(with_mcp, "d1") != plan_source(with_mcp, "d2")
    assert plan_source(with_mcp, "d1") != plan_source(plain)


def test_plan_source_for_a_config_without_mcp_matches_the_pre_mcp_value() -> None:
    expected = "sha256:94dfc53a9b075152a5ff158ef786b72df9d469d8eb6e00f337e860545acfc3d2"
    assert plan_source(WorkflowConfig(goal="g")) == expected
