"""Fixtures for the framework adapter tests. No real framework is ever imported here."""

from __future__ import annotations

from pathlib import Path

import pytest

from autobot_flow.store.runs import RunStore


@pytest.fixture
def store(tmp_path: Path) -> RunStore:
    return RunStore(tmp_path / "r.db")
