from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest
from climb_support import SIM, make_suite
from evals_support import ResponsiveAgent, ScriptedProposer, build

from autobot_flow import Workflow
from autobot_flow.app.evalrun import EvalOptions
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.values import FlowError, load_model


def agent() -> ResponsiveAgent:
    return ResponsiveAgent([({"cite"}, "refund issued")])


def kept(tmp_path: Path) -> EvalOptions:
    return EvalOptions(simulate=True, store_path=tmp_path / ".autobot-flow" / "evals.db")


def setup(tmp_path: Path, proposer: ScriptedProposer | None = None):  # type: ignore[no-untyped-def]
    extra = {"proposer": proposer} if proposer else None
    wf, plan = build(tmp_path, agent=agent(), extra_models=extra)  # type: ignore[arg-type]
    wf.save_plan(plan)
    return wf, plan


def test_sync_evaluate_and_improve_work_outside_an_event_loop(tmp_path: Path) -> None:
    wf, plan = setup(tmp_path)
    report = wf.evaluate(make_suite(), options=SIM)
    assert report.splits["dev"].score == Fraction(0)
    result = wf.improve(
        make_suite(), options=SIM, proposer=ScriptedProposer(["Always cite."]), plan=plan
    )
    assert result.best.dev.score == Fraction(1)


async def test_async_methods_work_inside_a_loop(tmp_path: Path) -> None:
    wf, plan = setup(tmp_path)
    report = await wf.aevaluate(make_suite(), plan=plan, options=SIM)
    assert report.simulated
    result = await wf.aimprove(
        make_suite(), options=SIM, proposer=ScriptedProposer(["Always cite."])
    )
    assert result.steps[1].code == "improved"


async def test_sync_wrapper_inside_a_running_loop_gives_the_existing_error(tmp_path: Path) -> None:
    wf, _ = setup(tmp_path)
    with pytest.raises(RuntimeError, match="event loop"):
        wf.evaluate(make_suite(), options=SIM)
    with pytest.raises(RuntimeError, match="event loop"):
        wf.improve(make_suite(), options=SIM)


def test_improve_uses_the_proposer_model_named_in_the_suite(tmp_path: Path) -> None:
    proposer = ScriptedProposer(["Always cite."])
    wf, _ = setup(tmp_path, proposer)
    result = wf.improve(make_suite(proposer="proposer"), options=SIM)
    assert proposer.calls == 1 and result.steps[1].code == "improved"


def test_improve_without_a_proposer_model_or_climb_section_is_refused(tmp_path: Path) -> None:
    wf, _ = setup(tmp_path)
    with pytest.raises(FlowError) as err:
        wf.improve(make_suite(proposer="missing"), options=SIM)
    assert err.value.problems[0].code == "E_MODEL"
    with pytest.raises(FlowError) as err:
        wf.improve(make_suite().model_copy(update={"climb": None}), options=SIM)
    assert err.value.problems[0].code == "E_EVAL_CLIMB"


def improved(tmp_path: Path):  # type: ignore[no-untyped-def]
    wf, plan = setup(tmp_path)
    report = wf.improve(
        make_suite(), options=kept(tmp_path), proposer=ScriptedProposer(["Always cite."])
    )
    return wf, plan, report


def test_adopt_writes_the_plan_and_keeps_the_previous_one(tmp_path: Path) -> None:
    wf, plan, report = improved(tmp_path)
    before = wf.plan_path.read_bytes()
    path = wf.adopt(report.session)
    assert path == wf.plan_path
    assert load_model(FlowPlan, path.read_bytes()).agents[0].instructions == "Always cite."
    previous = tmp_path / "autobot.plan.previous.json"
    assert previous.read_bytes() == before and load_model(FlowPlan, previous.read_bytes()) == plan


def test_adopted_plan_passes_the_normal_plan_checks_and_runs(tmp_path: Path) -> None:
    wf, _, report = improved(tmp_path)
    wf.adopt(report.session)
    loaded = wf.load_plan()
    result = wf.run({"x": "support"}, plan=loaded)
    assert result.status == "completed" and "refund" in str(result.output)


def test_adopt_refuses_when_the_saved_plan_changed_since_the_session(tmp_path: Path) -> None:
    wf, plan, report = improved(tmp_path)
    other = json.loads(plan.model_dump_json())
    other["summary"] = "Changed by hand"
    wf.plan_path.write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(FlowError) as err:
        wf.adopt(report.session)
    assert err.value.problems[0].code == "E_EVAL_CHANGED"
    wf.plan_path.unlink()
    with pytest.raises(FlowError) as err:
        wf.adopt(report.session)
    assert err.value.problems[0].code == "E_EVAL_CHANGED"


def test_adopt_with_nothing_to_adopt_writes_nothing(tmp_path: Path) -> None:
    wf, _ = setup(tmp_path)
    report = wf.improve(
        make_suite(), options=kept(tmp_path), proposer=ScriptedProposer(["Be nice."])
    )
    saved = wf.plan_path.read_bytes()
    with pytest.raises(FlowError) as err:
        wf.adopt(report.session)
    assert err.value.problems[0].code == "E_EVAL_NOTHING"
    assert wf.plan_path.read_bytes() == saved
    assert not (tmp_path / "autobot.plan.previous.json").exists()


def test_adopt_refuses_unknown_sessions_missing_stores_and_unfinished_sessions(
    tmp_path: Path,
) -> None:
    wf, _ = setup(tmp_path)
    with pytest.raises(FlowError) as err:
        wf.adopt("nope")
    assert err.value.problems[0].code == "E_EVAL_SESSION"
    second = tmp_path / "second"
    second.mkdir()
    wf2, _, report = improved(second)
    with pytest.raises(FlowError) as err:
        wf2.adopt("nope")
    assert err.value.problems[0].code == "E_EVAL_SESSION"
    from autobot_flow.store.evals import EvalStore

    store = EvalStore(second / ".autobot-flow" / "evals.db")
    sid = store.create_session({}, {}, wf2.load_plan().model_dump_json())
    with pytest.raises(FlowError) as err:
        wf2.adopt(sid)
    assert err.value.problems[0].code == "E_EVAL_NOTHING"
    assert report.session != sid


def test_adopt_refuses_a_best_plan_that_changed_something_not_tunable(tmp_path: Path) -> None:
    wf, plan, report = improved(tmp_path)
    from autobot_flow.store.evals import EvalStore

    store = EvalStore(tmp_path / ".autobot-flow" / "evals.db")
    best = json.loads(store.session(report.session).best_plan)
    best["summary"] = "sneaky"
    store.finish_session(report.session, "finished", "x", json.dumps(best))
    with pytest.raises(FlowError) as err:
        wf.adopt(report.session)
    assert err.value.problems[0].code == "E_EVAL_FROZEN"
    assert wf.plan_path.read_bytes() == (plan.model_dump_json(indent=2) + "\n").encode()


def test_workflow_type_is_importable() -> None:
    assert Workflow is not None
