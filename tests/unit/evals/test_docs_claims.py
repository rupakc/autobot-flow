"""The Evals page says only what the code does."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from autobot_flow.app.cli import _parser
from autobot_flow.spec.evals import TARGET_KINDS, load_evals

ROOT = Path(__file__).resolve().parents[3]
DOC = (ROOT / "docs/wiki/Evals.md").read_text(encoding="utf-8")


def test_evals_page_states_the_limits() -> None:
    lower = DOC.lower()
    for phrase in ("local search", "local optimum", "tunable", "validation", "not proven"):
        assert phrase in lower
    assert "It can miss better settings." in DOC


@pytest.mark.parametrize(
    "word", ["optimal", "guarantee", "proven better", "always improves", "safe to apply"]
)
def test_no_overclaiming_words(word: str) -> None:
    assert word not in DOC.lower()


def test_every_documented_command_exists() -> None:
    commands = _parser()._subparsers._group_actions[0].choices  # type: ignore[union-attr,attr-defined]
    for cmd in ("eval", "improve", "adopt"):
        assert cmd in commands and f"autobot-flow {cmd}" in DOC


def test_every_documented_check_type_and_target_exists() -> None:
    checks = {
        "contains", "not_contains", "equals", "field_equals", "matches_schema",
        "tool_called", "tool_not_called", "max_tool_calls", "review",
    }  # fmt: skip
    for name in checks | TARGET_KINDS:
        assert f"`{name}`" in DOC


def test_the_documented_example_loads(tmp_path: Path) -> None:
    block = re.search(r"```yaml\n(.*?)```", DOC, re.S)
    assert block is not None
    path = tmp_path / "autobot.evals.yaml"
    path.write_text(block.group(1), encoding="utf-8")
    suite = load_evals(path)
    assert suite.climb is not None and len(suite.cases) == 2


def test_no_home_paths_in_the_page() -> None:
    assert "/Users/" not in DOC and "/home/" not in DOC and "C:\\" not in DOC
