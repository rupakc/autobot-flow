from __future__ import annotations

import asyncio
from pathlib import Path

from flow_helpers import Script, final, make_plan

from autobot_flow import Workflow, tool
from autobot_flow.app.simulate import fake_tools
from autobot_flow.spec.config import WorkflowConfig


@tool(effect="read", risk="low")
def lookup(q: str) -> dict[str, str]:
    """Look something up."""
    return {"found": q}


def build(tmp_path: Path, **models: Script) -> tuple[Workflow, str]:
    config = WorkflowConfig.model_validate({"goal": "Test"})
    default = Script([final("ok")])
    workflow = Workflow(
        config, root=tmp_path, tools=[lookup], models={"default": default, **models}
    )
    return workflow, workflow.store.create(
        "{}", make_plan(config, ["lookup"]).model_dump_json(), {}, ["one"]
    )


def test_make_runner_uses_the_reviewer_key_when_present(tmp_path: Path) -> None:
    workflow, run = build(tmp_path, reviewer=Script([]))
    plan = make_plan(workflow.config, ["lookup"])
    runner = workflow.make_runner(run, workflow.store, plan=plan)
    assert runner.reviewer == "reviewer" and runner.review is True


def test_make_runner_falls_back_to_default_and_can_skip_review(tmp_path: Path) -> None:
    workflow, run = build(tmp_path)
    plan = make_plan(workflow.config, ["lookup"])
    runner = workflow.make_runner(run, workflow.store, plan=plan, review=False)
    assert runner.reviewer == "default" and runner.review is False


def test_make_runner_defaults_come_from_the_workflow(tmp_path: Path) -> None:
    workflow, run = build(tmp_path)
    plan = make_plan(workflow.config, ["lookup"])
    runner = workflow.make_runner(run, workflow.store, plan=plan)
    assert runner.config is workflow.config and runner.tools is workflow.tools
    other = workflow.config.model_copy(update={"goal": "Other"})
    fakes = fake_tools(workflow.tools)
    custom = workflow.make_runner(run, workflow.store, plan=plan, config=other, tools=fakes)
    assert custom.config is other and custom.tools is fakes


def test_fake_tools_replaces_functions_and_keeps_schemas(tmp_path: Path) -> None:
    workflow, _ = build(tmp_path)
    real = workflow.tools["lookup"]
    fakes = fake_tools(workflow.tools)
    assert fakes["lookup"].arguments is real.arguments and fakes["lookup"].effect == "read"
    assert asyncio.run(fakes["lookup"].call({"q": "x"})) == {"simulated": True}
    assert asyncio.run(real.call({"q": "x"})) == {"found": "x"}
