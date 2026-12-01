"""LangChain adapters against the real langchain-core classes, offline."""

from __future__ import annotations

import sys
from typing import Any

import pytest

pytest.importorskip("langchain_core")
pytestmark = pytest.mark.framework

from fw_helpers import make_config  # noqa: E402
from langchain_core.language_models import GenericFakeChatModel  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.runnables import RunnableLambda  # noqa: E402
from langchain_core.tools import BaseTool  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from autobot_flow.actions.langchain_tools import from_langchain_tool  # noqa: E402
from autobot_flow.actions.tools import collect  # noqa: E402
from autobot_flow.adapters.base import Message, ModelError  # noqa: E402
from autobot_flow.adapters.frameworks.langchain_model import LangChainModel  # noqa: E402
from autobot_flow.adapters.frameworks.langchain_outbound import langchain_tools  # noqa: E402
from autobot_flow.app.toolbox import GovernedToolbox  # noqa: E402

CALLS: list[str] = []


class _Args(BaseModel):
    id: str


class _Lookup(BaseTool):
    name: str = "lookup"
    description: str = "Find one."
    args_schema: type[BaseModel] = _Args

    def _run(self, id: str) -> str:  # type: ignore[override]
        CALLS.append(id)
        return "found"

    async def _arun(self, id: str) -> str:  # type: ignore[override]
        CALLS.append(id)
        return "found"


@pytest.fixture(autouse=True)
def _clear() -> None:
    CALLS.clear()


async def test_a_real_fake_chat_model_returns_text_and_usage() -> None:
    reply = AIMessage(
        "hello", usage_metadata={"input_tokens": 2, "output_tokens": 3, "total_tokens": 5}
    )
    model = LangChainModel(GenericFakeChatModel(messages=iter([reply])))
    done = await model.complete([Message("system", "s"), Message("user", "q")])
    assert (done.text, done.input_tokens, done.output_tokens) == ("hello", 2, 3)
    assert model.name == "langchain:GenericFakeChatModel"


async def test_a_reply_without_usage_has_no_token_counts() -> None:
    model = LangChainModel(GenericFakeChatModel(messages=iter([AIMessage("hello")])))
    done = await model.complete([Message("user", "q")])
    assert (done.input_tokens, done.output_tokens, done.cost_usd) == (None, None, None)


def test_runnables_and_tools_are_not_chat_models() -> None:
    chat = GenericFakeChatModel(messages=iter([]))
    for bad in (RunnableLambda(lambda x: x), chat.bind(stop=["x"]), _Lookup()):
        with pytest.raises(ModelError, match="chat model"):
            LangChainModel(bad)


async def test_a_real_tool_waits_for_approval_then_runs_once(store: Any) -> None:
    wrapped = from_langchain_tool(_Lookup())
    box = GovernedToolbox(
        store=store, config=make_config(), tools=collect([wrapped]), expose=["lookup"]
    )
    assert "Approval needed" in await box.call("lookup", {"id": "7"})
    assert CALLS == []
    box.answer(box.pending()[0].id, "approve")
    assert await box.call("lookup", {"id": "7"}) == '"found"'
    assert CALLS == ["7"]


async def test_real_structured_tools_call_the_toolbox_and_never_run_sync(store: Any) -> None:
    wrapped = from_langchain_tool(_Lookup())
    box = GovernedToolbox(
        store=store, config=make_config(), tools=collect([wrapped]), expose=["lookup"]
    )
    (tool,) = langchain_tools(box)
    assert tool.name == "lookup"
    out = await tool.ainvoke({"id": "7"})
    assert "Approval needed" in out and CALLS == []
    with pytest.raises(NotImplementedError):
        tool.invoke({"id": "7"})
    assert CALLS == []


async def test_langgraph_is_not_required(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "langgraph", None)
    wrapped = from_langchain_tool(_Lookup())
    box = GovernedToolbox(
        store=store, config=make_config(), tools=collect([wrapped]), expose=["lookup"]
    )
    assert len(langchain_tools(box)) == 1
