from __future__ import annotations

import random
from typing import Any

import pytest
from plan_support import MODEL_CHOICE, PLAN, STEP_TASK, TEXT

from autobot_flow.evals.tunables import (
    GuardError,
    apply_value,
    assert_only_tunables_changed,
    frozen_digest,
    read_value,
    tunable_id,
    validate_value,
)
from autobot_flow.spec.evals import AgentInstructions, AgentModel, StepTask
from autobot_flow.spec.flow import AgentSpec, FlowPlan, StepSpec


def test_tunable_ids_and_reads() -> None:
    assert tunable_id(TEXT) == "agent_instructions:worker"
    assert tunable_id(STEP_TASK) == "step_task:draft"
    assert tunable_id(MODEL_CHOICE) == "agent_model:worker"
    assert read_value(PLAN, TEXT) == "Reply politely."
    assert read_value(PLAN, STEP_TASK) == "Write a draft."
    assert read_value(PLAN, MODEL_CHOICE) == "default"


def test_apply_replaces_only_the_target_and_keeps_everything_else() -> None:
    new = apply_value(PLAN, TEXT, "Cite sources.")
    assert read_value(new, TEXT) == "Cite sources."
    assert new.agents[1] == PLAN.agents[1] and new.steps == PLAN.steps
    assert new.agents[0].tools == PLAN.agents[0].tools and new.source == PLAN.source
    assert frozen_digest(new, [TEXT]) == frozen_digest(PLAN, [TEXT])
    assert_only_tunables_changed(PLAN, new, [TEXT])


def test_apply_step_task_and_model() -> None:
    task = apply_value(PLAN, STEP_TASK, "Write it twice.")
    assert read_value(task, STEP_TASK) == "Write it twice." and task.agents == PLAN.agents
    model = apply_value(PLAN, MODEL_CHOICE, "cheap")
    assert model.agents[0].model == "cheap" and model.steps == PLAN.steps


def test_a_changed_tool_list_is_caught() -> None:
    sneaky = PLAN.model_copy(
        update={
            "agents": [
                PLAN.agents[0].model_copy(
                    update={"tools": ["lookup", "send"], "instructions": "x"}
                ),
                PLAN.agents[1],
            ]
        }
    )
    with pytest.raises(GuardError) as err:
        assert_only_tunables_changed(PLAN, sneaky, [TEXT])
    assert err.value.code == "E_EVAL_FROZEN"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("after", ["draft"]),
        ("task", "other"),
        ("agent", "checker"),
        ("id", "z"),
        ("result_step", "draft"),
        ("source", "abc"),
        ("summary", "s"),
        ("clarifications", {"q": "b"}),
    ],
)
def test_any_untuned_plan_field_change_is_caught(field: str, value: Any) -> None:
    if field in FlowPlan.model_fields:
        changed = PLAN.model_copy(update={field: value})
    else:
        step = PLAN.steps[0].model_copy(update={field: value})
        changed = PLAN.model_copy(update={"steps": [step, *PLAN.steps[1:]]})
    with pytest.raises(GuardError) as err:
        assert_only_tunables_changed(PLAN, changed, [TEXT])
    assert err.value.code == "E_EVAL_FROZEN"


def test_an_agent_name_or_model_change_is_caught_when_not_tunable() -> None:
    renamed = PLAN.model_copy(
        update={"agents": [PLAN.agents[0].model_copy(update={"name": "w2"}), PLAN.agents[1]]}
    )
    with pytest.raises(GuardError):
        assert_only_tunables_changed(PLAN, renamed, [TEXT])
    other_model = apply_value(PLAN, MODEL_CHOICE, "cheap")
    with pytest.raises(GuardError):
        assert_only_tunables_changed(PLAN, other_model, [TEXT])
    assert_only_tunables_changed(PLAN, other_model, [MODEL_CHOICE])


@pytest.mark.parametrize(
    "raw",
    [
        {"value": ""},
        {"value": "   "},
        {"value": 5},
        {"value": "x", "tool": "send"},
        {},
        "text",
        ["x"],
        {"value": "a" * 4001},
        {"value": "bad\x00char"},
        {"value": "same"},
        {"value": "  same  "},
    ],
)
def test_bad_text_proposals_are_rejected(raw: object) -> None:
    with pytest.raises(GuardError) as err:
        validate_value(raw, TEXT, current="same")
    assert err.value.code == "E_EVAL_VALUE"


def test_max_chars_is_per_tunable() -> None:
    short = AgentInstructions(target="agent_instructions", agent="worker", max_chars=5)
    assert validate_value({"value": "abcde"}, short, current="x") == "abcde"
    with pytest.raises(GuardError):
        validate_value({"value": "abcdef"}, short, current="x")


def test_choice_must_be_exactly_one_of_the_options() -> None:
    t = AgentModel(target="agent_model", agent="worker", options=["default", "cheap"])
    assert validate_value({"value": "cheap"}, t, current="default") == "cheap"
    for bad in ("Cheap", "expensive", "cheap ", "default"):
        with pytest.raises(GuardError):
            validate_value({"value": bad}, t, current="default")


def test_newlines_and_tabs_are_allowed_other_control_characters_are_not() -> None:
    assert validate_value({"value": "a\n\tb"}, TEXT, current="x") == "a\n\tb"
    for bad in ("a\x07b", "a\x1bb", "a\x7fb", "a‮b"):
        with pytest.raises(GuardError):
            validate_value({"value": bad}, TEXT, current="x")


def test_a_name_that_matches_nothing_or_twice_is_refused() -> None:
    ghost = AgentInstructions(target="agent_instructions", agent="nobody")
    with pytest.raises(GuardError) as err:
        read_value(PLAN, ghost)
    assert err.value.code == "E_EVAL_TUNABLE"
    ghost_step = StepTask(target="step_task", step="nowhere")
    with pytest.raises(GuardError):
        apply_value(PLAN, ghost_step, "x")
    twin = PLAN.model_copy(update={"agents": [PLAN.agents[0], PLAN.agents[0]]})
    with pytest.raises(GuardError):
        read_value(twin, TEXT)


def test_plan_field_inventory_is_explicit() -> None:
    """Adding a plan field must force a decision about whether it can be tuned."""
    tuned = {("AgentSpec", "instructions"), ("AgentSpec", "model"), ("StepSpec", "task")}
    frozen = {
        ("AgentSpec", "name"),
        ("AgentSpec", "tools"),
        ("StepSpec", "id"),
        ("StepSpec", "agent"),
        ("StepSpec", "after"),
    } | {
        ("FlowPlan", n)
        for n in (
            "schema_version",
            "summary",
            "agents",
            "steps",
            "result_step",
            "clarifications",
            "source",
        )
    }
    seen = {(c.__name__, n) for c in (FlowPlan, AgentSpec, StepSpec) for n in c.model_fields}
    assert seen == tuned | frozen


def test_random_edits_never_change_the_frozen_digest() -> None:
    rnd = random.Random(5)
    kinds: list[Any] = [TEXT, STEP_TASK, MODEL_CHOICE]
    for _ in range(200):
        t = rnd.choice(kinds)
        value = rnd.choice(t.options) if isinstance(t, AgentModel) else f"text {rnd.random()}"
        candidate = apply_value(PLAN, t, value)
        assert frozen_digest(candidate, kinds) == frozen_digest(PLAN, kinds)
        assert_only_tunables_changed(PLAN, candidate, kinds)


def test_the_proposer_has_no_way_to_name_a_field() -> None:
    import inspect

    assert "path" not in inspect.signature(validate_value).parameters
    assert set(inspect.signature(validate_value).parameters) == {"raw", "item", "current"}


def test_target_kinds_are_closed() -> None:
    from autobot_flow.evals.tunables import TARGET_KINDS

    assert {"agent_instructions", "step_task", "agent_model"} == TARGET_KINDS
    assert isinstance(STEP_TASK, StepTask)
