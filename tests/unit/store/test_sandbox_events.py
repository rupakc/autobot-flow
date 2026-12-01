from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from autobot_flow.store.runs import RunStore


@pytest.fixture
def store(tmp_path: Path) -> RunStore:
    return RunStore(tmp_path / "runs.db")


def test_events_are_saved_in_order_and_read_back(store: RunStore) -> None:
    store.record_sandbox("r", "s", 0, "planned", {"backend": "local"})
    store.record_sandbox("r", "s", 0, "outcome", {"status": "exited"})
    store.record_sandbox("r", "s", 1, "planned", {})
    rows = store.sandbox_events("r")
    assert [(e["idx"], e["seq"], e["phase"]) for e in rows] == [
        (0, 1, "planned"),
        (0, 2, "outcome"),
        (1, 1, "planned"),
    ]
    assert rows[0]["data"] == {"backend": "local"} and rows[0]["step"] == "s"


def test_events_can_be_filtered_by_step_and_run(store: RunStore) -> None:
    store.record_sandbox("r", "a", 0, "planned", {})
    store.record_sandbox("r", "b", 0, "planned", {})
    store.record_sandbox("other", "a", 0, "planned", {})
    assert [e["step"] for e in store.sandbox_events("r", "b")] == ["b"]
    assert len(store.sandbox_events("r")) == 2


def test_an_unknown_phase_is_rejected(store: RunStore) -> None:
    with pytest.raises(ValueError, match="phase"):
        store.record_sandbox("r", "s", 0, "started", {})


def test_an_old_database_without_the_table_gains_it(tmp_path: Path) -> None:
    path = tmp_path / "runs.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE runs (id TEXT PRIMARY KEY, created TEXT, status TEXT NOT NULL, "
        "config TEXT NOT NULL, plan TEXT NOT NULL, inputs TEXT NOT NULL, "
        "usage TEXT NOT NULL DEFAULT '{}', review TEXT);"
    )
    connection.close()
    assert RunStore(path).sandbox_events("r") == []


def test_forgetting_a_call_keeps_its_sandbox_history(store: RunStore) -> None:
    store.start_call("r", "s", 0, "t", {})
    store.record_sandbox("r", "s", 0, "planned", {})
    store.forget_call("r", "s", 0)
    assert len(store.sandbox_events("r")) == 1
