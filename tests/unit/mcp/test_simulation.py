"""Simulation shows MCP tools through the real gate but never starts a server."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from autobot_flow import Workflow
from autobot_flow.actions.mcp import LOCK_NAME, save_catalog
from autobot_flow.adapters.mcp_base import RawTool
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.mcp import (
    McpCatalog,
    McpServerPin,
    McpToolDef,
    tool_digest,
    transport_digest,
)
from autobot_flow.store.runs import RunStore

WARNING = "mcp.s: simulated from the pinned list; no server was started"
_DROP = RawTool("drop", "drop a thing", {"type": "object"}, {})


class ExplodingConnector:
    """Fails the test if anything tries to open a server."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, server: Any, environ: Any) -> Any:
        self.calls += 1
        raise AssertionError("must not be called")


_RAW = RawTool("make", "make a thing", {"type": "object"}, {})


def _pin(raw: RawTool) -> McpToolDef:
    return McpToolDef(
        name=raw.name,
        description=raw.description,
        input_schema=raw.input_schema,
        annotations=raw.annotations,
        digest=tool_digest(raw.name, raw.description, raw.input_schema),
    )


def _wf(
    root: Path,
    connector: Any,
    rules: Any = (),
    pinned: tuple[RawTool, ...] = (_RAW,),
    tools: tuple[str, ...] = ("mcp.s.make",),
) -> tuple[Workflow, FlowPlan]:
    config = WorkflowConfig.model_validate(
        {"goal": "g", "rules": list(rules), "mcp": {"s": {"command": ["run"]}}}
    )
    catalog = McpCatalog(
        servers={
            "s": McpServerPin(
                transport=transport_digest(config.mcp["s"]), tools=[_pin(r) for r in pinned]
            )
        }
    )
    save_catalog(root / LOCK_NAME, catalog)
    wf = Workflow(config, root=root, models={"default": object()}, mcp_connector=connector)  # type: ignore[dict-item]
    plan = FlowPlan.model_validate(
        {
            "summary": "s",
            "agents": [{"name": "w", "instructions": "i", "tools": list(tools)}],
            "steps": [{"id": "one", "agent": "w", "task": "t"}],
            "result_step": "one",
            "source": wf.source,
        }
    )
    return wf, plan


def test_simulation_never_starts_a_server_and_shows_the_gate(tmp_path):
    connector = ExplodingConnector()
    wf, plan = _wf(
        tmp_path,
        connector,
        rules=[
            {"action": "mcp.s.make", "effect": "allow", "approval": "never"},
            {"action": "mcp.s.drop", "effect": "deny"},
        ],
        pinned=(_RAW, _DROP),
        tools=("mcp.s.make", "mcp.s.drop"),
    )
    report = wf.simulate(plan)
    assert report.status == "completed"
    assert connector.calls == 0
    assert any("mcp.s.make" in line for line in report.tools)
    assert report.blocked == ["one: mcp.s.drop"]
    assert WARNING in report.warnings


def test_simulation_lists_unruled_mcp_tools_as_asking(tmp_path):
    connector = ExplodingConnector()
    wf, plan = _wf(tmp_path, connector)
    report = wf.simulate(plan)
    assert connector.calls == 0
    assert "one: mcp.s.make" in report.approvals


def test_simulation_samples_arguments_from_the_pinned_schema(tmp_path, monkeypatch):
    schema = {
        "type": "object",
        "properties": {"title": {"type": "string"}, "count": {"type": "integer"}},
        "required": ["title", "count"],
    }
    made: list[RunStore] = []

    class Spy(RunStore):
        def __init__(self, path: Any) -> None:
            super().__init__(path)
            made.append(self)

    seen: list[dict[str, Any]] = []
    original = Spy.messages

    def spy_messages(self: RunStore, run: str, step: str) -> Any:
        found = original(self, run, step)
        seen.extend(json.loads(m.content) for m in found if m.role == "assistant")
        return found

    monkeypatch.setattr(Spy, "messages", spy_messages)
    monkeypatch.setattr("autobot_flow.app.simulate.RunStore", Spy)
    wf, plan = _wf(
        tmp_path,
        ExplodingConnector(),
        rules=[{"action": "mcp.s.make", "effect": "allow", "approval": "never"}],
        pinned=(RawTool("make", "make a thing", schema, {}),),
    )
    wf.simulate(plan)
    calls = [m for m in seen if m.get("type") == "tool"]
    assert calls
    arguments = calls[0]["arguments"]
    assert isinstance(arguments["title"], str)
    assert isinstance(arguments["count"], int) and not isinstance(arguments["count"], bool)
    assert set(arguments) == {"title", "count"}


def test_simulation_in_a_clean_process_never_imports_mcp(tmp_path):
    config = WorkflowConfig.model_validate(
        {
            "goal": "g",
            "rules": [{"action": "mcp.s.make", "effect": "allow", "approval": "never"}],
            "mcp": {"s": {"command": ["run"]}},
        }
    )
    catalog = McpCatalog(
        servers={
            "s": McpServerPin(
                transport=transport_digest(config.mcp["s"]),
                tools=[
                    McpToolDef(
                        name="make",
                        description="make a thing",
                        input_schema={"type": "object"},
                        annotations={},
                        digest=tool_digest("make", "make a thing", {"type": "object"}),
                    )
                ],
            )
        }
    )
    save_catalog(tmp_path / LOCK_NAME, catalog)
    (tmp_path / "config.json").write_text(config.model_dump_json())
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from autobot_flow import Workflow\n"
        "from autobot_flow.spec.config import WorkflowConfig\n"
        "from autobot_flow.spec.flow import FlowPlan\n"
        "root = Path(sys.argv[1])\n"
        "config = WorkflowConfig.model_validate_json((root / 'config.json').read_text())\n"
        "class M:\n"
        "    name = 'm'\n"
        "wf = Workflow(config, root=root, models={'default': M()})\n"
        "plan = FlowPlan.model_validate({'summary': 's', 'agents': [{'name': 'w',"
        " 'instructions': 'i', 'tools': ['mcp.s.make']}], 'steps': [{'id': 'one',"
        " 'agent': 'w', 'task': 't'}], 'result_step': 'one', 'source': wf.source})\n"
        "report = wf.simulate(plan)\n"
        "assert report.status == 'completed', report\n"
        "assert 'mcp.s: simulated from the pinned list; no server was started' in report.warnings\n"
        "assert 'mcp' not in sys.modules, sorted(m for m in sys.modules if m.startswith('mcp'))\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(tmp_path)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_simulation_leaves_the_real_store_and_lock_untouched(tmp_path):
    wf, plan = _wf(tmp_path, ExplodingConnector())
    lock = tmp_path / LOCK_NAME
    before_files = sorted(p.name for p in tmp_path.rglob("*"))
    before_lock = lock.read_bytes()
    dbs = {p: p.read_bytes() for p in tmp_path.rglob("runs.db")}
    wf.simulate(plan)
    assert lock.read_bytes() == before_lock
    assert {p: p.read_bytes() for p in tmp_path.rglob("runs.db")} == dbs
    assert sorted(p.name for p in tmp_path.rglob("*")) == before_files


def test_workflow_without_mcp_has_no_new_warning(tmp_path):
    from flow_helpers import make_plan

    config = WorkflowConfig.model_validate({"goal": "g"})
    wf = Workflow(config, root=tmp_path, models={"default": object()})  # type: ignore[dict-item]
    report = wf.simulate(make_plan(config, []))
    assert not any(w.startswith("mcp.") for w in report.warnings)
