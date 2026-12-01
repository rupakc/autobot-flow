"""RunStore.external_index: a stable index for calls that arrive from outside the runner."""

from __future__ import annotations

import pytest

from autobot_flow.app import runner as runner_module
from autobot_flow.store.runs import RunStore

A = {"x": 1, "y": [1, 2]}


@pytest.fixture
def run(store: RunStore) -> str:
    return store.create("{}", "{}", {}, ["external"])


def test_first_call_gets_index_zero(store: RunStore, run: str) -> None:
    assert store.external_index(run, "external", "a", A) == 0


def test_unfinished_call_is_found_again(store: RunStore, run: str) -> None:
    store.start_call(run, "external", 0, "a", A)
    assert store.external_index(run, "external", "a", {"y": [1, 2], "x": 1}) == 0


def test_finished_call_is_a_new_invocation(store: RunStore, run: str) -> None:
    store.start_call(run, "external", 0, "a", A)
    store.finish_call(run, "external", 0, "ok")
    assert store.external_index(run, "external", "a", A) == 1


def test_pending_approval_is_reused_until_its_call_finishes(store: RunStore, run: str) -> None:
    details = {"tool": "a", "arguments": A}
    store.item(run, "external", 0, "approval", "Allow a?", details)
    assert store.external_index(run, "external", "a", A) == 0
    store.answer(store.open_items(run)[0].id, "approve")
    assert store.external_index(run, "external", "a", A) == 0
    store.start_call(run, "external", 0, "a", A)
    assert store.external_index(run, "external", "a", A) == 0
    store.finish_call(run, "external", 0, "ok")
    assert store.external_index(run, "external", "a", A) == 1


def test_different_tool_args_step_or_run_do_not_match(store: RunStore, run: str) -> None:
    store.start_call(run, "external", 0, "a", A)
    assert store.external_index(run, "external", "b", A) == 1
    assert store.external_index(run, "external", "a", {"x": 2}) == 1
    assert store.external_index(run, "other", "a", A) == 0
    other = store.create("{}", "{}", {}, ["external"])
    assert store.external_index(other, "external", "a", A) == 0


def test_approvals_for_other_tools_or_arguments_do_not_match(store: RunStore, run: str) -> None:
    store.item(run, "external", 0, "approval", "p", {"tool": "z", "arguments": A})
    store.item(run, "external", 1, "approval", "p", {"tool": "a", "arguments": {"x": 9}})
    store.item(run, "external", 2, "question", "p", {"tool": "a", "arguments": A})
    store.item(run, "external", 3, "approval", "p", "not a mapping")
    assert store.external_index(run, "external", "a", A) == 4


def test_new_indexes_skip_every_index_in_use(store: RunStore, run: str) -> None:
    store.item(run, "external", 3, "approval", "p", {"tool": "z", "arguments": {}})
    store.start_call(run, "external", 1, "q", {})
    assert store.external_index(run, "external", "a", A) == 4


def test_step_host_is_public() -> None:
    assert runner_module.StepHost.__name__ == "StepHost"
    assert hasattr(runner_module, "_StepHost") is False
