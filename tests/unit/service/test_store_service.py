"""Store additions for the service: idempotent submits, a journal and queries."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import pytest

from autobot_flow.spec.values import digest
from autobot_flow.store.runs import RunStore

ORIGINAL_SCHEMA = """
CREATE TABLE runs (
  id TEXT PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, status TEXT NOT NULL,
  config TEXT NOT NULL, plan TEXT NOT NULL, inputs TEXT NOT NULL,
  usage TEXT NOT NULL DEFAULT '{}', review TEXT);
CREATE TABLE steps (
  run TEXT, id TEXT, status TEXT NOT NULL, output TEXT, error TEXT,
  messages TEXT NOT NULL DEFAULT '[]', PRIMARY KEY (run, id));
CREATE TABLE calls (
  run TEXT, step TEXT, idx INTEGER, tool TEXT, arguments TEXT, result TEXT,
  PRIMARY KEY (run, step, idx));
CREATE TABLE items (
  id TEXT PRIMARY KEY, run TEXT, step TEXT, idx INTEGER, kind TEXT, prompt TEXT,
  details TEXT, answer TEXT, UNIQUE (run, step, idx, kind));
"""


def test_create_once_is_idempotent_and_atomic(tmp_path: Path) -> None:
    store = RunStore(tmp_path / ".autobot-flow" / "runs.db")
    first, made = store.create_once("{}", "{}", {"a": 1}, ["s"], key="k1", actor="submit")
    again, made_again = store.create_once("{}", "{}", {"a": 1}, ["s"], key="k1", actor="submit")
    assert (made, made_again, again) == (True, False, first)
    assert len(store.runs()) == 1
    assert [e.kind for e in store.journal(first)] == ["submitted"]
    assert store.journal(first)[0].actor == "submit"
    assert store.submission_digest("k1") == digest({"a": 1})
    assert store.submission_digest("nope") is None
    assert set(store.steps(first)) == {"s"}


def test_create_once_same_key_race_makes_one_run(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    results: list[tuple[str, bool]] = []
    barrier = threading.Barrier(4)

    def go() -> None:
        barrier.wait()
        results.append(store.create_once("{}", "{}", {}, ["s"], key="k", actor="x"))

    threads = [threading.Thread(target=go) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(store.runs()) == 1
    assert len({run for run, _ in results}) == 1
    assert sorted(made for _, made in results) == [False, False, False, True]


def test_resumable_covers_running_and_answered_waiting(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    queued = store.create("{}", "{}", {}, ["s"])
    held = store.create("{}", "{}", {}, ["s"])
    done = store.create("{}", "{}", {}, ["s"])
    failed = store.create("{}", "{}", {}, ["s"])
    store.finish(held, "waiting")
    store.finish(done, "completed")
    store.finish(failed, "failed")
    item = store.item(held, "s", 0, "approval", "Allow x?")
    assert store.resumable() == [queued]
    store.answer(item.id, "approve", actor="operate")
    assert sorted(store.resumable()) == sorted([queued, held])


def test_answer_journals_choice_but_not_free_text(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run = store.create("{}", "{}", {}, ["s"])
    a = store.item(run, "s", 0, "approval", "Allow x?")
    q = store.item(run, "s", 1, "question", "Which?")
    c = store.item(run, "s", 2, "approval", "Allow y?")
    store.answer(a.id, "deny", actor="operate")
    store.answer(q.id, "secret text", actor="operate")
    store.answer(c.id, "approve")  # no actor: not journaled
    detail = [e.detail for e in store.journal(run) if e.kind == "answered"]
    assert detail == [
        {"item": a.id, "kind": "approval", "choice": "deny"},
        {"item": q.id, "kind": "question", "length": 11},
    ]
    assert "secret text" not in json.dumps(detail)


def test_failed_answer_is_not_journaled(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run = store.create("{}", "{}", {}, ["s"])
    a = store.item(run, "s", 0, "approval", "Allow x?")
    with pytest.raises(ValueError, match="approve, deny"):
        store.answer(a.id, "maybe", actor="operate")
    assert store.journal(run) == []


def test_claims_since_progress_resets_on_finished_and_resumed(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    run = store.create("{}", "{}", {}, ["s"])
    for kind in ("claimed", "claimed", "finished", "claimed", "claimed", "claimed"):
        store.log(run, kind)
    assert store.claims_since_progress(run) == 3
    store.log(run, "resumed")
    assert store.claims_since_progress(run) == 0
    store.log(run, "claimed", "x", {"n": 1})
    assert store.claims_since_progress(run) == 1
    assert store.journal(run)[-1].detail == {"n": 1}


def test_summaries_are_newest_first_and_limited(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.db")
    ids = [store.create("{}", "{}", {}, ["s"]) for _ in range(3)]
    assert [s.id for s in store.summaries(2)] == ids[::-1][:2]


def test_existing_database_without_new_tables_upgrades(tmp_path: Path) -> None:
    path = tmp_path / "runs.db"
    with sqlite3.connect(path) as db:
        db.executescript(ORIGINAL_SCHEMA)
    store = RunStore(path)
    assert store.journal("none") == []
