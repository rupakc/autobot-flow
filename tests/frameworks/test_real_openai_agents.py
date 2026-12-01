"""OpenAI Agents SDK adapter against the real SDK classes, offline."""

from __future__ import annotations

import json
from typing import Any

import pytest

pytest.importorskip("agents")
pytestmark = pytest.mark.framework

from agents import FunctionTool  # noqa: E402
from fw_helpers import make_config  # noqa: E402

from autobot_flow import tool  # noqa: E402
from autobot_flow.actions.tools import collect  # noqa: E402
from autobot_flow.adapters.frameworks.openai_agents_outbound import function_tools  # noqa: E402
from autobot_flow.app.toolbox import GovernedToolbox  # noqa: E402

LOG: list[tuple[str, str]] = []


@tool(effect="change")
def add_note(order: str, text: str) -> str:
    """Add a note."""
    LOG.append((order, text))
    return "noted"


@pytest.fixture(autouse=True)
def _clear() -> None:
    LOG.clear()


def _box(store: Any) -> GovernedToolbox:
    return GovernedToolbox(
        store=store, config=make_config(), tools=collect([add_note]), expose=["add_note"]
    )


def test_real_function_tools_have_the_expected_shape(store: Any) -> None:
    box = _box(store)
    (fn,) = function_tools(box)
    assert isinstance(fn, FunctionTool)
    assert fn.name == "add_note" and fn.strict_json_schema is False
    assert fn.params_json_schema == box.specs()[0].schema
    assert fn.needs_approval is False  # the SDK's own approval option is not used


async def test_the_handler_passes_through_the_gate(store: Any) -> None:
    box = _box(store)
    (fn,) = function_tools(box)
    args = json.dumps({"order": "1", "text": "hi"})
    # The handler ignores the SDK's run context, so any object can stand in for it here.
    assert "Approval needed" in await fn.on_invoke_tool(None, args)  # type: ignore[arg-type]
    assert LOG == []
    box.answer(box.pending()[0].id, "approve")
    assert await fn.on_invoke_tool(None, args) == '"noted"'  # type: ignore[arg-type]
    assert LOG == [("1", "hi")]
