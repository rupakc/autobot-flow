"""The dispatcher claims, runs, holds, recovers and quarantines."""

from __future__ import annotations

import contextlib
import logging
import threading
from pathlib import Path

import pytest
from service_support import ALLOW, Script, call, final, make, wait_until

from autobot_flow import tool
from autobot_flow.service.dispatcher import Dispatcher


def test_queued_run_is_claimed_once_and_finishes(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([final("ok")]))
    run, _ = workflow.create_run(plan=plan)
    d = Dispatcher(workflow)
    assert d.claim_next() == run
    assert d.claim_next() is None
    assert d.active == frozenset({run})
    assert d.run_one(run) == "completed"
    assert d.active == frozenset()
    kinds = [e.kind for e in workflow.store.journal(run)]
    assert kinds == ["claimed", "finished"]


def test_ask_is_held_not_answered(tmp_path: Path) -> None:
    @tool
    def send(text: str) -> None:
        raise AssertionError("must not run")

    workflow, plan = make(tmp_path, Script([call("send", text="x"), final("ok")]), send)
    run, _ = workflow.create_run(plan=plan)
    d = Dispatcher(workflow)
    d.claim_next()
    assert d.run_one(run) == "waiting"
    assert [i.kind for i in workflow.waiting(run)] == ["approval"]
    assert workflow.waiting(run)[0].answer is None
    assert d.claim_next() is None
    assert d.held_items() == 1


def test_answer_makes_the_run_claimable_again_and_it_completes(tmp_path: Path) -> None:
    sent: list[str] = []

    @tool
    def send(text: str) -> None:
        sent.append(text)

    workflow, plan = make(tmp_path, Script([call("send", text="x"), final("ok")]), send)
    run, _ = workflow.create_run(plan=plan)
    d = Dispatcher(workflow)
    d.claim_next()
    d.run_one(run)
    workflow.answer(workflow.waiting(run)[0].id, "approve")
    assert d.claim_next() == run
    assert d.run_one(run) == "completed"
    assert sent == ["x"]


def test_denied_answer_resumes_without_running_the_tool(tmp_path: Path) -> None:
    @tool
    def send(text: str) -> None:
        raise AssertionError("must not run")

    workflow, plan = make(tmp_path, Script([call("send", text="x"), final("ok")]), send)
    run, _ = workflow.create_run(plan=plan)
    d = Dispatcher(workflow)
    d.claim_next()
    d.run_one(run)
    workflow.answer(workflow.waiting(run)[0].id, "deny")
    assert d.claim_next() == run and d.run_one(run) == "completed"


def test_crash_loop_is_quarantined_after_max_claims(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([]))
    run, _ = workflow.create_run(plan=plan)
    for _ in range(3):
        d = Dispatcher(workflow, max_claims=3)
        assert d.claim_next() == run  # a crash: run_one is never called
    d = Dispatcher(workflow, max_claims=3)
    assert d.claim_next() is None
    assert workflow.runs()[0].status == "failed"
    assert workflow.store.journal(run)[-1].kind == "quarantined"
    assert Dispatcher(workflow).claim_next() is None
    assert d.requeue(run) is True
    assert workflow.runs()[0].status == "running"
    assert workflow.store.claims_since_progress(run) == 0
    assert workflow.store.journal(run)[-1].kind == "resumed"
    assert workflow.store.journal(run)[-1].actor == "operate"


def test_requeue_refuses_completed_claimed_or_running_runs(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([final("ok")]))
    run, _ = workflow.create_run(plan=plan)
    d = Dispatcher(workflow)
    assert d.requeue(run) is False  # still running
    d.claim_next()
    workflow.store.finish(run, "failed")
    assert d.requeue(run) is False  # claimed here
    d.run_one(run)
    assert workflow.runs()[0].status == "completed"
    assert d.requeue(run) is False


def test_exceptions_release_the_claim_and_count_toward_quarantine(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    workflow, plan = make(tmp_path, Script([]))
    run, _ = workflow.create_run(plan=plan)
    secret = "SECRET-IN-MESSAGE"

    def boom(run_id: str) -> object:
        raise RuntimeError(secret)

    workflow.resume = boom  # type: ignore[method-assign,assignment]
    d = Dispatcher(workflow, max_claims=2)
    caplog.set_level(logging.INFO, logger="autobot_flow.service")
    for _ in range(2):
        assert d.claim_next() == run
        assert d.run_one(run) == "error"
    assert d.active == frozenset()
    assert d.claim_next() is None
    assert workflow.runs()[0].status == "failed"
    journal = workflow.store.journal(run)
    assert [e.kind for e in journal] == ["claimed", "error", "claimed", "error", "quarantined"]
    assert secret not in caplog.text and secret not in str(journal)
    assert "RuntimeError" in caplog.text


def test_no_two_workers_claim_one_run(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([final("ok")]))
    workflow.create_run(plan=plan)
    d = Dispatcher(workflow)
    got: list[str | None] = []
    barrier = threading.Barrier(8)

    def go() -> None:
        barrier.wait()
        got.append(d.claim_next())

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len([g for g in got if g]) == 1


def test_stuck_waiting_without_items_is_not_claimed_in_a_loop(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([]))
    run, _ = workflow.create_run(plan=plan)

    class Result:
        status = "waiting"

    def fake(run_id: str) -> Result:
        workflow.store.finish(run_id, "waiting")
        return Result()

    workflow.resume = fake  # type: ignore[method-assign,assignment]
    d = Dispatcher(workflow)
    assert d.claim_next() == run
    assert d.run_one(run) == "waiting"
    assert d.claim_next() is None
    workflow.store.finish(run, "failed")
    assert d.requeue(run) is True  # an operator can still bring it back
    assert d.claim_next() == run


def test_threaded_dispatch_finishes_a_run_and_drains(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([final("ok")]))
    workflow.create_run(plan=plan)
    d = Dispatcher(workflow, poll_seconds=0.01)
    d.start()
    wait_until(lambda: workflow.runs()[0].status == "completed")
    assert d.draining is False
    assert d.stop(5.0) is True
    assert d.draining is True
    assert d.stop(0.0) is True


def test_threaded_dispatch_picks_up_work_added_later_via_wake(tmp_path: Path) -> None:
    workflow, plan = make(tmp_path, Script([final("ok")]))
    d = Dispatcher(workflow, poll_seconds=30.0)
    d.start()
    workflow.create_run(plan=plan)
    d.wake()
    wait_until(lambda: workflow.runs()[0].status == "completed")
    assert d.stop(5.0)


def test_threaded_dispatch_survives_a_broken_queue_read(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    workflow, _ = make(tmp_path, Script([]))
    d = Dispatcher(workflow, poll_seconds=0.01, workers=1)

    def broken() -> str | None:
        raise OSError("disk path /secret")

    d.claim_next = broken  # type: ignore[method-assign]
    caplog.set_level(logging.ERROR, logger="autobot_flow.service")
    d.start()
    wait_until(lambda: "OSError" in caplog.text)
    assert d.stop(5.0)
    assert "/secret" not in caplog.text


def test_stop_reports_false_when_a_drive_outlives_the_deadline(tmp_path: Path) -> None:
    gate = threading.Event()
    entered = threading.Event()

    @tool(effect="read", risk="low")
    def slow() -> str:
        entered.set()
        gate.wait(10)
        return "x"

    workflow, plan = make(
        tmp_path,
        Script([call("slow"), final("ok")]),
        slow,
        rules=[{"action": "slow", "effect": "allow"}],
    )
    workflow.create_run(plan=plan)
    d = Dispatcher(workflow, poll_seconds=0.01)
    d.start()
    assert entered.wait(5)
    assert d.stop(0.05) is False
    gate.set()
    assert d.stop(5.0) is True
    assert workflow.runs()[0].status == "completed"


def test_workers_do_not_exceed_the_limit(tmp_path: Path) -> None:
    lock = threading.Lock()
    state = {"now": 0, "max": 0}
    barrier = threading.Barrier(2, timeout=30)

    @tool
    def send(text: str) -> None:
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait()  # both workers provably in send at once; resets for the next pair
        with lock:
            state["now"] -= 1

    workflow, plan = make(
        tmp_path,
        Script(
            lambda messages: (
                final("ok")
                if any(
                    "tool_result" in m.content or "sent" in m.content.lower() or "null" in m.content
                    for m in messages[2:]
                )
                else call("send", text="x")
            )
        ),
        send,
        rules=ALLOW,
    )
    for _ in range(4):
        workflow.create_run(plan=plan)
    d = Dispatcher(workflow, workers=2, poll_seconds=0.01)
    d.start()
    wait_until(lambda: all(r.status == "completed" for r in workflow.runs()), 20)
    assert d.stop(5.0)
    assert state["max"] == 2
