from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from autobot_flow.actions.context import ToolContext
from autobot_flow.actions.tools import Tool, collect, tool
from autobot_flow.store.runs import RunStore


class Args(BaseModel):
    word: str


def make_tool(function: Any, **kw: Any) -> Tool:
    return Tool("t", "d", "read", "low", Args, function, **kw)


def ctx(tmp_path: Path) -> ToolContext:
    store = RunStore(tmp_path / ".autobot-flow" / "runs.db")
    return ToolContext("r1", "s1", store.workspace("r1"), store)


def test_contextual_function_gets_the_context_first(tmp_path: Path) -> None:
    async def fn(context: ToolContext, word: str) -> dict[str, str]:
        return {"run": context.run, "word": word}

    t = make_tool(fn, contextual=True)
    assert asyncio.run(t.call({"word": "a"}, ctx(tmp_path))) == {"run": "r1", "word": "a"}


def test_contextual_sync_function_runs_in_a_thread(tmp_path: Path) -> None:
    def fn(context: ToolContext, word: str) -> str:
        return context.step + word

    t = make_tool(fn, contextual=True)
    assert asyncio.run(t.call({"word": "a"}, ctx(tmp_path))) == "s1a"


def test_contextual_without_context_is_an_error() -> None:
    async def fn(context: ToolContext, word: str) -> int:
        return 1

    with pytest.raises(RuntimeError):
        asyncio.run(make_tool(fn, contextual=True).call({"word": "a"}))


def test_plain_tools_are_unchanged(tmp_path: Path) -> None:
    @tool(effect="read")
    def echo(word: str) -> str:
        """Echo."""
        return word

    t = collect([echo])["echo"]
    assert (t.contextual, t.simulated) == (False, None)
    assert asyncio.run(t.call({"word": "x"}, ctx(tmp_path))) == "x"
    assert asyncio.run(t.call({"word": "y"})) == "y"
