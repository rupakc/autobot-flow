"""The runner gives contextual tools their context; simulation uses a tool's own fake."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from flow_helpers import Script, call, final, make_plan
from pydantic import BaseModel

from autobot_flow.actions.context import ToolContext
from autobot_flow.actions.tools import Tool
from autobot_flow.app.runner import Runner
from autobot_flow.app.simulate import simulate
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.store.runs import RunStore


class Args(BaseModel):
    word: str


def setup(tmp_path: Path, tool: Tool) -> tuple[WorkflowConfig, RunStore, Any]:
    config = WorkflowConfig.model_validate(
        {"goal": "g", "rules": [{"action": "t", "effect": "allow"}]}
    )
    plan = make_plan(config, ["t"])
    return config, RunStore(tmp_path / ".autobot-flow" / "runs.db"), plan


def test_runner_passes_the_step_and_workspace(tmp_path: Path) -> None:
    seen: list[ToolContext] = []

    async def fn(context: ToolContext, word: str) -> str:
        seen.append(context)
        return word

    tool = Tool("t", "d", "read", "low", Args, fn, contextual=True)
    config, store, plan = setup(tmp_path, tool)
    run = store.create(config.model_dump_json(), plan.model_dump_json(), {}, ["one"])
    model = Script([call("t", word="a"), final("ok")])
    runner = Runner(
        run_id=run,
        store=store,
        config=config,
        plan=plan,
        tools={"t": tool},
        model_for=lambda key: model,
        review=False,
    )
    assert asyncio.run(runner.drive()).status == "completed"
    assert [(c.run, c.step, c.workspace) for c in seen] == [(run, "one", store.workspace(run))]


def test_simulation_uses_the_tools_own_fake(tmp_path: Path) -> None:
    fakes: list[dict[str, Any]] = []

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the real function must not run")

    def fake(**kwargs: Any) -> dict[str, Any]:
        fakes.append(kwargs)
        return {"fake": kwargs["word"]}

    tool = Tool("t", "d", "read", "low", Args, boom, contextual=True, simulated=fake)
    config, _, plan = setup(tmp_path, tool)
    report = asyncio.run(simulate(config, plan, {"t": tool}, {}))
    assert report.status == "completed" and report.tools == ["one: t"]
    assert fakes == [{"word": "example"}]
