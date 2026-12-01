"""Document search end to end: rules, recording, simulation and resume."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest
from flow_helpers import Script, call, final, make_plan

from autobot_flow import FlowError, Workflow, tool
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan

REFUNDS = "# Refunds\n\nCustomers may request a refund within 30 days of purchase.\n"
SHIPPING = "# Shipping\n\nStandard shipping takes 5 business days.\n"


@pytest.fixture
def kb(tmp_path: Path) -> Path:
    folder = tmp_path / "kb"
    folder.mkdir()
    (folder / "refunds.md").write_text(REFUNDS, encoding="utf-8")
    (folder / "shipping.md").write_text(SHIPPING, encoding="utf-8")
    return folder


def workflow(tmp_path: Path, model: Script, **extra: Any) -> tuple[Workflow, FlowPlan]:
    settings = WorkflowConfig.model_validate(
        {"goal": "Answer questions", "knowledge": [{"name": "handbook", "path": "kb"}], **extra}
    )
    wf = Workflow(settings, root=tmp_path, models={"default": model})
    return wf, make_plan(settings, ["retrieve"])


def test_agent_retrieves_and_the_call_index_and_files_are_recorded(
    tmp_path: Path, kb: Path
) -> None:
    model = Script(
        [
            call("retrieve", source="handbook", query="refund window"),
            final("30 days, see refunds.md"),
        ]
    )
    wf, plan = workflow(tmp_path, model, autonomy="supervised")
    result = wf.run(plan=plan)
    assert result.status == "completed"
    stored = wf.store.tool_results(result.run_id)
    assert stored[0]["tool"] == "retrieve" and "refunds.md" in str(stored[0]["result"])
    (rec,) = wf.indexes(result.run_id)
    assert rec.status == "ready" and rec.chunks and rec.source == "handbook"
    folder = tmp_path / ".autobot-flow" / "runs" / result.run_id / "knowledge" / "handbook"
    assert (folder / "index.json").is_file()
    assert not list(tmp_path.glob("kb/**/*.json"))  # nothing written beside the documents
    assert "passages" in model.calls[1][-1].content  # the agent was shown the passages


def test_deny_rule_blocks_before_anything_is_read_or_written(tmp_path: Path, kb: Path) -> None:
    model = Script([call("retrieve", source="handbook", query="refund"), final("none")])
    wf, plan = workflow(tmp_path, model, rules=[{"action": "retrieve", "effect": "deny"}])
    result = wf.run(plan=plan)
    assert wf.indexes(result.run_id) == []
    assert not (tmp_path / ".autobot-flow" / "runs" / result.run_id).exists()
    assert "Blocked" in model.calls[1][-1].content


def test_access_ask_waits_for_approval(tmp_path: Path, kb: Path) -> None:
    model = Script([call("retrieve", source="handbook", query="refund"), final("ok")])
    settings = WorkflowConfig.model_validate(
        {
            "goal": "g",
            "autonomy": "fully-autonomous",
            "knowledge": [{"name": "handbook", "path": "kb", "access": "ask"}],
        }
    )
    wf = Workflow(settings, root=tmp_path, models={"default": model})
    result = wf.run(plan=make_plan(settings, ["retrieve"]))
    assert result.status == "waiting" and wf.indexes(result.run_id) == []
    wf.answer(result.waiting[0].id, "approve")
    assert wf.resume(result.run_id).status == "completed"
    assert len(wf.indexes(result.run_id)) == 1


def test_resume_reuses_the_run_index_even_if_documents_change(tmp_path: Path, kb: Path) -> None:
    @tool
    def notify() -> str:
        """Tell someone."""
        return "sent"

    settings = WorkflowConfig.model_validate(
        {"goal": "g", "knowledge": [{"name": "handbook", "path": "kb"}]}
    )
    model = Script(
        [
            call("retrieve", source="handbook", query="refund"),
            call("notify"),
            call("retrieve", source="handbook", query="refund"),
            final("done"),
        ]
    )
    wf = Workflow(settings, root=tmp_path, tools=[notify], models={"default": model})
    plan = make_plan(settings, ["retrieve", "notify"])
    waiting = wf.run(plan=plan)
    assert waiting.status == "waiting"
    (before,) = wf.indexes(waiting.run_id)
    (kb / "refunds.md").write_text("# Refunds\n\nNow 60 days, no exceptions.\n", encoding="utf-8")
    wf.answer(waiting.waiting[0].id, "approve")
    # A fresh Workflow object resumes from the saved config and the saved index.
    again = Workflow(settings, root=tmp_path, tools=[notify], models={"default": model})
    result = again.resume(waiting.run_id)
    assert result.status == "completed"
    (after,) = again.indexes(waiting.run_id)
    assert after.sha256 == before.sha256 and after.status == "ready"
    shown = model.calls[-1][-1].content
    assert "30 days" in shown and "60 days" not in shown


def test_resume_uses_the_saved_sources_not_the_current_ones(tmp_path: Path, kb: Path) -> None:
    model = Script([call("retrieve", source="handbook", query="refund"), final("ok")])
    settings = WorkflowConfig.model_validate(
        {
            "goal": "g",
            "autonomy": "fully-autonomous",
            "knowledge": [{"name": "handbook", "path": "kb", "access": "ask"}],
        }
    )
    wf = Workflow(settings, root=tmp_path, models={"default": model})
    waiting = wf.run(plan=make_plan(settings, ["retrieve"]))
    wf.answer(waiting.waiting[0].id, "approve")
    changed = WorkflowConfig.model_validate({"goal": "g", "knowledge": []})
    other = Workflow(changed, root=tmp_path, models={"default": model})
    assert "retrieve" not in other.tools
    assert other.resume(waiting.run_id).status == "completed"
    assert len(other.indexes(waiting.run_id)) == 1


def test_missing_folder_fails_before_any_model_call(tmp_path: Path) -> None:
    model = Script([])
    wf, plan = workflow(tmp_path, model)
    with pytest.raises(FlowError) as e:
        wf.run(plan=plan)
    assert e.value.problems[0].code == "E_KNOWLEDGE" and model.calls == []
    assert "handbook" in e.value.problems[0].message
    assert wf.runs() == []


def test_user_tool_named_retrieve_collides(tmp_path: Path) -> None:
    @tool(effect="read")
    def retrieve(q: str) -> str:
        """Mine."""
        return q

    settings = WorkflowConfig.model_validate(
        {"goal": "g", "knowledge": [{"name": "h", "path": "kb"}]}
    )
    with pytest.raises(FlowError) as e:
        Workflow(settings, root=tmp_path, tools=[retrieve])
    assert e.value.problems[0].code == "E_TOOL"
    plain = WorkflowConfig.model_validate({"goal": "g"})
    assert "retrieve" in Workflow(plain, root=tmp_path, tools=[retrieve]).tools


def test_simulation_uses_the_fake_and_reports_problems(tmp_path: Path, kb: Path) -> None:
    wf, plan = workflow(tmp_path, Script([]))
    report = wf.simulate(plan)
    assert report.status == "completed" and any("retrieve" in t for t in report.tools)
    assert not (tmp_path / ".autobot-flow" / "runs").exists() and not report.warnings
    assert not list(tmp_path.glob("kb/**/*.json"))
    kb.rename(tmp_path / "kb2")
    assert any("handbook" in w for w in wf.simulate(plan).warnings)


def test_simulation_respects_a_deny_rule(tmp_path: Path, kb: Path) -> None:
    wf, plan = workflow(tmp_path, Script([]), rules=[{"action": "retrieve", "effect": "deny"}])
    assert wf.simulate(plan).blocked == ["one: retrieve"]


def test_simulation_shows_an_ask_source_under_approvals(tmp_path: Path, kb: Path) -> None:
    settings = WorkflowConfig.model_validate(
        {"goal": "g", "knowledge": [{"name": "handbook", "path": "kb", "access": "ask"}]}
    )
    wf = Workflow(settings, root=tmp_path, models={"default": Script([])})
    assert wf.simulate(make_plan(settings, ["retrieve"])).approvals == ["one: retrieve"]


def test_a_run_makes_no_network_connection(
    tmp_path: Path, kb: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_connect = socket.socket.connect

    def refuse(self: socket.socket, address: object, *a: object, **kw: object) -> None:
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("net")
        real_connect(self, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", refuse)
    model = Script([call("retrieve", source="handbook", query="shipping"), final("5 days")])
    wf, plan = workflow(tmp_path, model)
    assert wf.run(plan=plan).status == "completed"


def test_an_unavailable_embedder_fails_the_search_not_the_run(tmp_path: Path, kb: Path) -> None:
    model = Script([call("retrieve", source="handbook", query="refund"), final("none")])
    dense = WorkflowConfig.model_validate(
        {
            "goal": "g",
            "knowledge": [
                {
                    "name": "handbook",
                    "path": "kb",
                    "retriever": "dense",
                    "embedder": {"provider": "fastembed"},
                }
            ],
        }
    )
    wf = Workflow(dense, root=tmp_path, models={"default": model})
    result = wf.run(plan=make_plan(dense, ["retrieve"]))
    assert "Error:" in model.calls[1][-1].content and result.status == "completed"
