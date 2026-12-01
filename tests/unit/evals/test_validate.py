from __future__ import annotations

from typing import Any

import pytest
from plan_support import PLAN

from autobot_flow.evals.validate import check_suite
from autobot_flow.spec.evals import EvalSuite
from autobot_flow.spec.values import FlowError


def suite(
    checks: list[dict[str, Any]], inputs: dict[str, Any] | None = None, **extra: Any
) -> EvalSuite:
    case = {"id": "a", "inputs": {"x": "1"} if inputs is None else inputs, "checks": checks}
    return EvalSuite.model_validate({"cases": [case], **extra})


def run(s: EvalSuite) -> None:
    check_suite(s, inputs={"x"}, criteria=["C1"], plan=PLAN, model_keys={"default", "cheap"})


OK = [{"type": "contains", "text": "ok"}]


def codes(s: EvalSuite) -> set[str]:
    with pytest.raises(FlowError) as err:
        run(s)
    return {p.code for p in err.value.problems}


def test_a_fitting_suite_passes() -> None:
    run(
        suite(
            [
                *OK,
                {"type": "review", "criterion": "C1"},
                {"type": "tool_called", "tool": "lookup"},
                {"type": "max_tool_calls", "max": 3},
            ],
            tunable=[
                {"target": "agent_instructions", "agent": "worker"},
                {"target": "step_task", "step": "final"},
                {"target": "agent_model", "agent": "worker", "options": ["cheap"]},
            ],
        )
    )


def test_inputs_must_match_the_config_exactly() -> None:
    assert codes(suite(OK, inputs={})) == {"E_EVAL_INPUT"}
    assert codes(suite(OK, inputs={"x": "1", "y": "2"})) == {"E_EVAL_INPUT"}


def test_review_criteria_must_exist() -> None:
    assert codes(suite([{"type": "review", "criterion": "Other"}])) == {"E_EVAL_CRITERION"}


def test_tool_checks_must_name_a_known_tool() -> None:
    assert codes(suite([{"type": "tool_called", "tool": "nope"}])) == {"E_EVAL_CHECK_TOOL"}
    assert codes(suite([{"type": "tool_not_called", "tool": "nope"}])) == {"E_EVAL_CHECK_TOOL"}


@pytest.mark.parametrize(
    "tunable",
    [
        {"target": "agent_instructions", "agent": "nobody"},
        {"target": "step_task", "step": "nowhere"},
        {"target": "agent_model", "agent": "nobody", "options": ["cheap"]},
        {"target": "agent_model", "agent": "worker", "options": ["gold"]},
    ],
)
def test_tunables_must_exist_in_the_plan(tunable: dict[str, Any]) -> None:
    assert codes(suite(OK, tunable=[tunable])) == {"E_EVAL_TUNABLE"}
