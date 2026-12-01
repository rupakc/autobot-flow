from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from decimal import Decimal
from typing import Any, TypeVar

import pytest

from autobot_flow.adapters import http as http_adapter
from autobot_flow.adapters.base import Message, ModelError
from autobot_flow.adapters.http import AnthropicModel, OpenAICompatModel, PerplexityModel

T = TypeVar("T")
FAKE_KEY = "sk-" + "test" + "-" + "abc123" + "XYZ789"  # built in pieces on purpose
FakeServer = Any  # the fixture class lives in conftest.py


def run(coro: Awaitable[T]) -> T:
    async def _wrap() -> T:
        return await coro

    return asyncio.run(_wrap())


MSGS = [Message("system", "be brief"), Message("user", "hi"), Message("assistant", "yo")]


def chat_reply(text: str | None = "hello", finish: str | None = "stop", **message: object) -> dict:
    return {
        "model": "m-1",
        "choices": [
            {"message": {"content": text, **message}, "finish_reason": finish},
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 5},
    }


def compat(server: FakeServer, key: str | None = FAKE_KEY, json_mode: bool = True):
    return OpenAICompatModel(
        "openai:x", "x", provider="openai", base_url=server.url + "/v1/", api_key=key,
        json_mode=json_mode,
    )  # fmt: skip


def anthropic(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> AnthropicModel:
    monkeypatch.setattr(http_adapter, "ANTHROPIC_URL", server.url + "/v1/messages")
    return AnthropicModel("anthropic:claude-x", "claude-x", FAKE_KEY)


def test_chat_success_and_tokens(server: FakeServer) -> None:
    server.reply(chat_reply())
    result = run(compat(server).complete(MSGS))
    assert (result.text, result.model) == ("hello", "m-1")
    assert (result.input_tokens, result.output_tokens, result.cost_usd) == (11, 5, None)
    sent = server.requests[0]
    assert sent["path"] == "/v1/chat/completions"
    assert sent["headers"]["authorization"] == "Bearer " + FAKE_KEY
    assert sent["json"]["model"] == "x"
    assert sent["json"]["messages"][0] == {"role": "system", "content": "be brief"}
    assert "response_format" not in sent["json"]


def test_chat_missing_usage_and_no_key(server: FakeServer) -> None:
    server.reply({"choices": [{"message": {"content": "ok"}, "finish_reason": None}]})
    result = run(compat(server, key=None).complete(MSGS))
    assert (result.input_tokens, result.output_tokens, result.model) == (None, None, "x")
    assert "authorization" not in server.requests[0]["headers"]


def test_json_mode_only_when_asked_and_supported(server: FakeServer) -> None:
    for _ in range(3):
        server.reply(chat_reply("{}"))
    run(compat(server).complete(MSGS, json_output=True))
    run(compat(server, json_mode=False).complete(MSGS, json_output=True))
    run(compat(server).complete(MSGS, json_output=False))
    formats = [r["json"].get("response_format") for r in server.requests]
    assert formats == [{"type": "json_object"}, None, None]


@pytest.mark.parametrize(
    ("reply", "words"),
    [
        (chat_reply(""), "empty"),
        (chat_reply(None), "empty"),
        (chat_reply("   "), "empty"),
        (chat_reply("par", finish="length"), "cut off"),
        (chat_reply("x", finish="content_filter"), "content_filter"),
        (chat_reply(None, refusal="no"), "refused"),
        ({"choices": []}, "choices"),
        ([1], "JSON object"),
    ],
)
def test_chat_bad_replies(server: FakeServer, reply: object, words: str) -> None:
    server.reply(reply)
    with pytest.raises(ModelError, match=words):
        run(compat(server).complete(MSGS))


def test_anthropic_success(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    server.reply(
        {
            "model": "claude-x",
            "content": [
                {"type": "thinking"},
                {"type": "text", "text": "a"},
                {"type": "text", "text": "b"},
            ],
            "stop_reason": "end_turn",
            "usage": {
                "input_tokens": 3,
                "cache_creation_input_tokens": 4,
                "cache_read_input_tokens": 5,
                "output_tokens": 7,
            },
        }
    )
    msgs = [Message("system", "s1"), Message("user", "hi"), Message("system", "s2")]
    result = run(anthropic(server, monkeypatch).complete(msgs, json_output=True))
    assert (result.text, result.input_tokens, result.output_tokens) == ("ab", 12, 7)
    sent = server.requests[0]
    assert sent["headers"]["x-api-key"] == FAKE_KEY
    assert sent["headers"]["anthropic-version"] == http_adapter.ANTHROPIC_VERSION
    body = sent["json"]
    assert body["system"] == "s1\n\ns2"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["max_tokens"] == http_adapter.ANTHROPIC_MAX_TOKENS
    assert "output_config" not in body and "temperature" not in body


def test_anthropic_without_system_or_usage(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.reply({"content": [{"type": "text", "text": "a"}], "stop_reason": "stop_sequence"})
    result = run(anthropic(server, monkeypatch).complete([Message("user", "hi")]))
    assert (result.input_tokens, result.output_tokens, result.model) == (None, None, "claude-x")
    assert "system" not in server.requests[0]["json"]


@pytest.mark.parametrize(
    ("stop", "content", "words"),
    [
        ("max_tokens", [{"type": "text", "text": "par"}], "cut off"),
        ("refusal", [], "refused"),
        ("tool_use", [], "tool_use"),
        ("end_turn", [], "empty"),
        ("end_turn", "nope", "empty"),
    ],
)
def test_anthropic_bad_replies(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch, stop: str, content: object, words: str
) -> None:
    server.reply({"content": content, "stop_reason": stop})
    with pytest.raises(ModelError, match=words):
        run(anthropic(server, monkeypatch).complete(MSGS))


def test_error_has_status_and_message_but_not_key(server: FakeServer) -> None:
    server.reply({"error": {"message": f"bad key {FAKE_KEY} given"}}, status=401)
    with pytest.raises(ModelError) as info:
        run(compat(server).complete(MSGS))
    text = str(info.value)
    assert "HTTP 401" in text and "bad key" in text and FAKE_KEY not in text
    assert not info.value.retryable
    assert len(server.requests) == 1  # a 401 is not retried


def test_error_text_shapes(server: FakeServer) -> None:
    for body in ({"error": "plain"}, {"message": "top"}, b"<html>down</html>", {"x": 1}):
        server.reply(body, status=400)
    texts = []
    for _ in range(4):
        with pytest.raises(ModelError) as info:
            run(compat(server).complete(MSGS))
        texts.append(str(info.value))
    assert "plain" in texts[0] and "top" in texts[1] and "down" in texts[2] and "x" in texts[3]


def test_retry_once_then_success(server: FakeServer) -> None:
    server.reply({"error": {"message": "slow down"}}, status=429, Retry_After="0")
    server.reply(chat_reply("fine"))
    assert run(compat(server).complete(MSGS)).text == "fine"
    assert len(server.requests) == 2


@pytest.mark.parametrize("status", [408, 409, 500, 503])
def test_retried_statuses(server: FakeServer, status: int) -> None:
    server.reply({}, status=status)
    server.reply(chat_reply())
    assert run(compat(server).complete(MSGS)).text == "hello"


def test_retries_stop_after_two(server: FakeServer) -> None:
    for _ in range(3):
        server.reply({"error": {"message": "down"}}, status=503, Retry_After="soon")
    with pytest.raises(ModelError) as info:
        run(compat(server).complete(MSGS))
    assert info.value.retryable
    assert len(server.requests) == 3


def test_retry_after_is_capped() -> None:
    from email.message import Message as Headers

    def header(value: str) -> Headers:
        headers = Headers()
        headers["Retry-After"] = value
        return headers

    assert http_adapter._retry_after(header("999")) == 30.0
    assert http_adapter._retry_after(header("2")) == 2.0
    assert http_adapter._retry_after(header("Wed, 21 Oct 2026 07:28:00 GMT")) is None
    assert http_adapter._retry_after(Headers()) is None


def test_connection_error_is_retried_then_reported() -> None:
    model = OpenAICompatModel(
        "openai:x", "x", provider="openai", base_url="http://127.0.0.1:9", api_key=FAKE_KEY,
        json_mode=True,
    )  # fmt: skip
    with pytest.raises(ModelError, match=r"could not reach openai|connection") as info:
        run(model.complete(MSGS, timeout=30))  # Windows takes about 2 s per refused connection
    assert info.value.retryable and FAKE_KEY not in str(info.value)


def test_redirect_to_another_host_is_refused(server: FakeServer) -> None:
    other = server.url.replace("127.0.0.1", "localhost")
    server.reply({}, status=307, Location=other + "/steal")
    with pytest.raises(ModelError, match="redirect"):
        run(compat(server).complete(MSGS))
    assert len(server.requests) == 1  # the key was never sent a second time


@pytest.mark.parametrize("status", [301, 302])
def test_other_redirects_are_refused(server: FakeServer, status: int) -> None:
    server.reply({}, status=status, Location=server.url + "/v1/elsewhere")
    with pytest.raises(ModelError, match="redirect"):
        run(compat(server).complete(MSGS))


def test_redirect_on_same_host_is_followed(server: FakeServer) -> None:
    server.reply({}, status=308, Location=server.url + "/moved")
    server.reply(chat_reply("moved"))
    assert run(compat(server).complete(MSGS)).text == "moved"
    first, second = server.requests
    assert second["path"] == "/moved" and second["json"] == first["json"]
    assert second["headers"]["authorization"] == "Bearer " + FAKE_KEY


def test_timeout(server: FakeServer) -> None:
    server.delay = 1.0
    server.reply(chat_reply())
    with pytest.raises(ModelError, match="timed out") as info:
        run(compat(server).complete(MSGS, timeout=0.2))
    assert info.value.retryable


def test_deadline_already_passed() -> None:
    with pytest.raises(ModelError, match="timed out"):
        http_adapter._post_json("http://127.0.0.1:9", {}, {}, provider="p", secret=None, timeout=0)


def perplexity(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> PerplexityModel:
    monkeypatch.setattr(http_adapter, "PERPLEXITY_URL", server.url + "/v1/agent")
    return PerplexityModel("perplexity:openai/m-1", "openai/m-1", FAKE_KEY)


def agent_reply(
    text: str | None = "hello", status: str = "completed", **extra: object
) -> dict[str, Any]:
    content = [] if text is None else [{"type": "output_text", "text": text, "annotations": []}]
    return {
        "object": "response",
        "status": status,
        "model": "openai/m-1",
        "error": None,
        "output": [
            {"type": "search_results", "results": []},
            {"type": "message", "role": "assistant", "status": "completed", "content": content},
        ],
        "usage": {
            "input_tokens": 11,
            "output_tokens": 5,
            "total_tokens": 16,
            "cost": {"currency": "USD", "input_cost": 0.001, "total_cost": 0.003},
        },
        **extra,
    }


def test_perplexity_success_and_exact_request(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.reply(agent_reply())
    msgs = [Message("system", "s1"), Message("user", "hi"), Message("assistant", "yo"),
            Message("system", "s2"), Message("user", "again")]  # fmt: skip
    result = run(perplexity(server, monkeypatch).complete(msgs, json_output=True))
    assert (result.text, result.model) == ("hello", "openai/m-1")
    assert (result.input_tokens, result.output_tokens) == (11, 5)
    assert result.cost_usd == Decimal("0.003")
    sent = server.requests[0]
    assert sent["path"] == "/v1/agent"
    assert sent["headers"]["authorization"] == "Bearer " + FAKE_KEY
    assert sent["json"] == {
        "model": "openai/m-1",
        "instructions": "s1\n\ns2",
        "input": [
            {"type": "message", "role": "user", "content": "hi"},
            {"type": "message", "role": "assistant", "content": "yo"},
            {"type": "message", "role": "user", "content": "again"},
        ],
        "store": False,
    }  # no tools, no JSON mode, no token limit


def test_perplexity_without_system_usage_or_model(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = agent_reply("a")
    reply.pop("usage")
    reply.pop("model")
    server.reply(reply)
    result = run(perplexity(server, monkeypatch).complete([Message("user", "hi")]))
    assert (result.input_tokens, result.output_tokens, result.cost_usd) == (None, None, None)
    assert result.model == "openai/m-1"
    assert "instructions" not in server.requests[0]["json"]


def test_perplexity_joins_text_parts(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    reply = agent_reply()
    reply["output"][1]["content"] = [
        {"type": "output_text", "text": "a"},
        "junk",
        {"type": "output_text", "text": "b"},
    ]
    server.reply(reply)
    assert run(perplexity(server, monkeypatch).complete(MSGS)).text == "ab"


def _with_message(**fields: object) -> dict[str, Any]:
    reply = agent_reply()
    reply["output"][1].update(fields)
    return reply


@pytest.mark.parametrize(
    ("reply", "words"),
    [
        (agent_reply("par", status="incomplete"), "cut off"),
        (_with_message(status="incomplete"), "cut off"),
        (agent_reply(status="failed"), "status='failed'"),
        (agent_reply(status="queued"), "status='queued'"),
        (agent_reply(status="failed", error={"message": "quota used up"}), "quota used up"),
        (_with_message(content=[{"type": "refusal", "refusal": "no"}]), "refused"),
        (agent_reply(None), "empty"),
        (agent_reply("  "), "empty"),
        (_with_message(content="nope"), "empty"),
        ({"status": "completed", "output": "nope"}, "empty"),
        ({"status": "completed"}, "empty"),
    ],
)
def test_perplexity_bad_replies(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch, reply: object, words: str
) -> None:
    server.reply(reply)
    with pytest.raises(ModelError, match=words):
        run(perplexity(server, monkeypatch).complete(MSGS))


def test_perplexity_errors_do_not_show_the_key(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.reply({"error": {"message": f"bad key {FAKE_KEY} given"}}, status=401)
    with pytest.raises(ModelError) as info:
        run(perplexity(server, monkeypatch).complete(MSGS))
    assert "perplexity returned HTTP 401" in str(info.value) and FAKE_KEY not in str(info.value)
    server.reply(agent_reply(status="failed", error={"message": f"oops {FAKE_KEY}"}))
    with pytest.raises(ModelError) as again:
        run(perplexity(server, monkeypatch).complete(MSGS))
    assert "oops" in str(again.value) and FAKE_KEY not in str(again.value)


def test_perplexity_retries_a_rate_limit(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.reply({"error": {"message": "slow down"}}, status=429)
    server.reply(agent_reply())
    assert run(perplexity(server, monkeypatch).complete(MSGS)).text == "hello"
    assert len(server.requests) == 2
