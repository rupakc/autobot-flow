from __future__ import annotations

from pathlib import Path

import pytest

from autobot_flow.spec.evals import TARGET_KINDS, load_evals
from autobot_flow.spec.values import FlowError

CASE = "  - {id: a, inputs: {x: '1'}, checks: [{type: contains, text: ok}]}\n"


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "autobot.evals.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_minimal_suite_has_documented_defaults(tmp_path: Path) -> None:
    suite = load_evals(write(tmp_path, "cases:\n" + CASE))
    assert [c.id for c in suite.cases] == ["a"]
    assert (suite.cases[0].split, suite.model_graded, suite.climb) == ("dev", "report", None)
    assert suite.cases[0].checks[0].weight == 1


@pytest.mark.parametrize(
    "bad",
    [
        "cases:\n" + CASE + "rules: []\n",
        "cases:\n  - {id: a, inputs: {}, checks: [{type: regex, text: x}]}\n",
        "cases:\n" + CASE + CASE,
        "cases:\n  - {id: 'a b', inputs: {}, checks: [{type: contains, text: x}]}\n",
        "cases:\n  - {id: a, inputs: {}, checks: []}\n",
        "cases:\n" + CASE + "tunable:\n  - {target: rules, agent: w}\n",
        "cases:\n" + CASE + "tunable:\n  - {target: agent_model, agent: w, options: []}\n",
        "cases:\n" + CASE + "tunable:\n  - {target: agent_model, agent: w, options: [a, a]}\n",
        "cases:\n"
        + CASE
        + "tunable:\n  - {target: step_task, step: s}\n  - {target: step_task, step: s}\n",
        "cases:\n" + CASE + "model_graded: maybe\n",
        "cases:\n" + CASE + "version: 2\n",
        "- just\n- a list\n",
    ],
)
def test_bad_suites_are_rejected(tmp_path: Path, bad: str) -> None:
    with pytest.raises(FlowError):
        load_evals(write(tmp_path, bad))


def test_duplicate_yaml_keys_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(FlowError):
        load_evals(write(tmp_path, "cases:\n" + CASE + "model_graded: off\nmodel_graded: off\n"))


CLIMB = "climb: {max_iterations: 3}\ntunable:\n  - {target: agent_instructions, agent: w}\n"
VAL = "  - {id: v, split: validation, inputs: {}, checks: [{type: contains, text: ok}]}\n"


def test_climb_needs_validation_unless_dev_only(tmp_path: Path) -> None:
    with pytest.raises(FlowError):
        load_evals(write(tmp_path, "cases:\n" + CASE + CLIMB))
    ok = load_evals(write(tmp_path, "cases:\n" + CASE + VAL + CLIMB))
    assert ok.climb and ok.climb.max_iterations == 3 and str(ok.climb.min_gain) == "0.05"
    dev_only = CLIMB.replace("max_iterations: 3", "max_iterations: 3, dev_only: true")
    loaded = load_evals(write(tmp_path, "cases:\n" + CASE + dev_only))
    assert loaded.climb is not None and loaded.climb.dev_only


def test_climb_needs_a_dev_case(tmp_path: Path) -> None:
    text = "cases:\n" + VAL + CLIMB
    with pytest.raises(FlowError):
        load_evals(write(tmp_path, text))


@pytest.mark.parametrize(
    "climb",
    [
        "climb: {}\n",
        "climb: {max_iterations: 0}\n",
        "climb: {max_iterations: 51}\n",
        "climb: {max_iterations: 3, min_gain: '0'}\n",
        "climb: {max_iterations: 3, min_gain: '2'}\n",
        "climb: {max_iterations: 3, min_gain: 'abc'}\n",
        "climb: {max_iterations: 3, trials: 21}\n",
        "climb: {max_iterations: 3, min_gain: 0.5}\n",
        "climb: {max_iterations: 3, target_score: '1.5'}\n",
    ],
)
def test_climb_settings_are_bounded(tmp_path: Path, climb: str) -> None:
    tun = "tunable:\n  - {target: agent_instructions, agent: w}\n"
    with pytest.raises(FlowError):
        load_evals(write(tmp_path, "cases:\n" + CASE + VAL + tun + climb))


def test_decimal_settings_accept_integers_and_quoted_text(tmp_path: Path) -> None:
    tun = "tunable:\n  - {target: agent_instructions, agent: w}\n"
    climb = "climb: {max_iterations: 2, max_usd: '2.50', target_score: 1, min_gain: '0.1'}\n"
    suite = load_evals(write(tmp_path, "cases:\n" + CASE + VAL + tun + climb))
    assert suite.climb is not None
    assert (str(suite.climb.max_usd), str(suite.climb.target_score)) == ("2.50", "1")


def test_climb_without_tunables_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(FlowError):
        load_evals(write(tmp_path, "cases:\n" + CASE + VAL + "climb: {max_iterations: 2}\n"))


def test_scoring_model_checks_while_climbing_needs_the_flag(tmp_path: Path) -> None:
    text = "model_graded: score\ncases:\n" + CASE + VAL + CLIMB
    with pytest.raises(FlowError):
        load_evals(write(tmp_path, text))
    flagged = text.replace(
        "max_iterations: 3", "max_iterations: 3, allow_exploratory_model_grader: true"
    )
    assert load_evals(write(tmp_path, flagged)).model_graded == "score"


def test_every_check_type_loads_and_targets_are_closed(tmp_path: Path) -> None:
    checks = (
        "[{type: contains, text: a, case_sensitive: true}, {type: not_contains, text: b},"
        " {type: equals, value: 1}, {type: field_equals, field: a.0, value: x},"
        " {type: matches_schema, schema: {type: object}, weight: 5},"
        " {type: tool_called, tool: t, min: 1, max: 2}, {type: tool_not_called, tool: t},"
        " {type: max_tool_calls, max: 3}, {type: review, criterion: C}]"
    )
    suite = load_evals(write(tmp_path, f"cases:\n  - {{id: a, inputs: {{}}, checks: {checks}}}\n"))
    assert len(suite.cases[0].checks) == 9
    assert {"agent_instructions", "step_task", "agent_model"} == TARGET_KINDS


def test_choice_tunables_and_step_tasks_load(tmp_path: Path) -> None:
    tun = (
        "tunable:\n  - {target: agent_model, agent: w, options: [default, cheap]}\n"
        "  - {target: step_task, step: s, max_chars: 100}\n"
    )
    suite = load_evals(write(tmp_path, "cases:\n" + CASE + tun))
    assert [t.target for t in suite.tunable] == ["agent_model", "step_task"]
