from __future__ import annotations

from pathlib import Path

import pytest

from autobot_flow.store.evals import EvalStore


def make(tmp_path: Path) -> tuple[EvalStore, str]:
    store = EvalStore(tmp_path / "evals.db")
    sid = store.create_session({"seed": 7, "dev_only": False}, {"suite": "sha256:a"}, "{}")
    return store, sid


def test_session_round_trip_keeps_settings_and_digests(tmp_path: Path) -> None:
    store, sid = make(tmp_path)
    record = store.session(sid)
    assert record.settings == {"seed": 7, "dev_only": False}
    assert record.digests == {"suite": "sha256:a"}
    assert (record.status, record.stop_reason, record.best_plan) == ("running", "", "")
    store.finish_session(sid, "finished", "patience", '{"best": 1}')
    done = store.session(sid)
    assert (done.status, done.stop_reason, done.best_plan) == (
        "finished",
        "patience",
        '{"best": 1}',
    )
    assert [s.id for s in store.sessions()] == [sid]
    with pytest.raises(KeyError):
        store.session("nope")


def test_sessions_are_listed_newest_first(tmp_path: Path) -> None:
    store, first = make(tmp_path)
    second = store.create_session({}, {}, "{}")
    assert [s.id for s in store.sessions()] == [second, first]


def test_steps_are_ordered_and_update_changes_only_named_fields(tmp_path: Path) -> None:
    store, sid = make(tmp_path)
    store.add_step(sid, 2, "proposing", "step_task:s", None)
    store.add_step(
        sid, 1, "proposing", "agent_instructions:w", [{"role": "system", "content": "s"}]
    )
    store.update_step(sid, 1, state="proposed", reply='{"value":"x"}')
    rows = store.eval_steps(sid)
    assert [r.idx for r in rows] == [1, 2]
    row = rows[0]
    assert (row.state, row.reply, row.tunable) == (
        "proposed",
        '{"value":"x"}',
        "agent_instructions:w",
    )
    assert row.messages == [{"role": "system", "content": "s"}] and row.code is None
    store.update_step(sid, 1, dev={"score": "1/2"}, decision={"accepted": False}, reason="r")
    store.update_step(sid, 1)
    updated = store.eval_steps(sid)[0]
    assert updated.dev == {"score": "1/2"} and updated.decision == {"accepted": False}
    assert updated.reply == '{"value":"x"}' and updated.reason == "r"


def test_add_step_twice_keeps_the_first_row(tmp_path: Path) -> None:
    store, sid = make(tmp_path)
    store.add_step(sid, 1, "proposing", "a:b", ["first"])
    store.update_step(sid, 1, state="proposed")
    store.add_step(sid, 1, "proposing", "c:d", ["second"])
    row = store.eval_steps(sid)[0]
    assert (row.state, row.tunable, row.messages) == ("proposed", "a:b", ["first"])


def test_unknown_update_field_is_refused(tmp_path: Path) -> None:
    store, sid = make(tmp_path)
    store.add_step(sid, 1, "proposing", "a:b", None)
    with pytest.raises(ValueError, match="tunable"):
        store.update_step(sid, 1, tunable="other")


def test_case_run_states(tmp_path: Path) -> None:
    store, sid = make(tmp_path)
    store.start_case_run(sid, 0, "c1", 0, "run1")
    assert [(r.state, r.outcome) for r in store.case_runs(sid, 0)] == [("started", None)]
    store.finish_case_run(sid, 0, "c1", 0, {"score": "1"})
    store.start_case_run(sid, 0, "c1", 0, "run-other")
    rows = store.case_runs(sid, 0)
    assert [(r.case, r.trial, r.run_id, r.state, r.outcome) for r in rows] == [
        ("c1", 0, "run1", "finished", {"score": "1"})
    ]
    assert store.case_runs(sid, 1) == []


def test_eval_tables_live_beside_run_tables_and_runs_still_work(tmp_path: Path) -> None:
    store, _ = make(tmp_path)
    run = store.create("{}", "{}", {}, ["one"])
    assert store.run(run).status == "running"


def test_state_survives_reopening_the_file(tmp_path: Path) -> None:
    store, sid = make(tmp_path)
    store.add_step(sid, 1, "proposing", "a:b", None)
    store.start_case_run(sid, 1, "c", 0, "r")
    again = EvalStore(tmp_path / "evals.db")
    assert again.session(sid).id == sid
    assert again.eval_steps(sid)[0].state == "proposing"
    assert again.case_runs(sid, 1)[0].state == "started"
