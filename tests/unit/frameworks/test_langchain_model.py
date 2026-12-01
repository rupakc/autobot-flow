"""LangChainModel: messages in, text out, with the base-layer Model protocol."""

from __future__ import annotations

import pytest

from autobot_flow.adapters.base import Completion, Message, ModelError
from autobot_flow.adapters.frameworks import _lazy
from autobot_flow.adapters.frameworks._lazy import FrameworkMissing
from autobot_flow.adapters.frameworks.langchain_model import LangChainModel


async def test_messages_are_mapped_and_text_returned(fake_langchain) -> None:
    chat = fake_langchain.FakeChat([fake_langchain.FakeReply("hi")], model_name="fake-1")
    model = LangChainModel(chat)
    done = await model.complete(
        [Message("system", "s"), Message("user", "h"), Message("assistant", "a")]
    )
    assert chat.received == [[("system", "s"), ("human", "h"), ("ai", "a")]]
    assert done == Completion(text="hi", model="langchain:fake-1")
    assert model.name == "langchain:fake-1"


def test_default_name_falls_back_to_the_class_name(fake_langchain) -> None:
    assert LangChainModel(fake_langchain.FakeChat([])).name == "langchain:FakeChat"


def test_custom_name_must_look_like_provider_model(fake_langchain) -> None:
    custom = LangChainModel(fake_langchain.FakeChat([]), name="acme-internal:m1")
    assert custom.name == "acme-internal:m1"
    with pytest.raises(ModelError):
        LangChainModel(fake_langchain.FakeChat([]), name="no-colon")


async def test_list_content_keeps_only_text_blocks(fake_langchain) -> None:
    blocks = [{"type": "text", "text": "a"}, {"type": "thinking", "thinking": "x"}, "b"]
    model = LangChainModel(fake_langchain.FakeChat([fake_langchain.FakeReply(blocks)]))
    assert (await model.complete([Message("user", "q")])).text == "ab"


@pytest.mark.parametrize(
    "content", ["", "   ", [], [{"type": "thinking", "thinking": "x"}], 5, None]
)
async def test_a_reply_without_text_is_an_error(fake_langchain, content) -> None:
    model = LangChainModel(fake_langchain.FakeChat([fake_langchain.FakeReply(content)]))
    with pytest.raises(ModelError, match="empty"):
        await model.complete([Message("user", "q")])


@pytest.mark.parametrize("field", ["tool_calls", "invalid_tool_calls"])
async def test_tool_calls_in_a_reply_are_refused(fake_langchain, field) -> None:
    reply = fake_langchain.FakeReply("x", **{field: [{"name": "t", "args": {}, "id": "1"}]})
    with pytest.raises(ModelError) as caught:
        await LangChainModel(fake_langchain.FakeChat([reply])).complete([Message("user", "q")])
    assert caught.value.retryable is False and "tool" in str(caught.value)


def test_only_chat_models_are_accepted(fake_langchain) -> None:
    for bad in (object(), fake_langchain.BaseTool(), lambda: None):
        with pytest.raises(ModelError, match="chat model"):
            LangChainModel(bad)


def test_missing_extra_is_a_clear_error(monkeypatch) -> None:
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: None)
    with pytest.raises(FrameworkMissing):
        LangChainModel(object())


async def test_json_output_flag_changes_nothing(fake_langchain) -> None:
    chat = fake_langchain.FakeChat([fake_langchain.FakeReply("{}"), fake_langchain.FakeReply("{}")])
    model = LangChainModel(chat)
    await model.complete([Message("user", "q")], json_output=True)
    await model.complete([Message("user", "q")], json_output=False)
    assert chat.received[0] == chat.received[1]
