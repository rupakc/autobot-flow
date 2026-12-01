from __future__ import annotations

import asyncio
from typing import Any

import pytest

from autobot_flow.adapters import registry
from autobot_flow.adapters.base import Message, ModelError
from autobot_flow.adapters.commands import CommandModel
from autobot_flow.adapters.http import AnthropicModel, OpenAICompatModel, PerplexityModel
from autobot_flow.adapters.registry import available, create_model

FAKE_KEY = "sk-" + "test" + "-" + "abc123" + "XYZ789"  # built in pieces on purpose


def status(name: str) -> Any:
    return next(s for s in available() if s.name == name)


def test_each_api_provider_is_created_from_its_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    assert isinstance(create_model("anthropic:claude-x"), AnthropicModel)
    for name, var in [
        ("openai", "OPENAI_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
        ("deepseek", "DEEPSEEK_API_KEY"),
    ]:
        monkeypatch.setenv(var, FAKE_KEY)
        model = create_model(f"{name}:m")
        assert isinstance(model, OpenAICompatModel) and model.name == f"{name}:m"


def test_model_name_keeps_extra_colons(monkeypatch: pytest.MonkeyPatch, server: Any) -> None:
    monkeypatch.setenv("AUTOBOT_FLOW_BASE_URL", server.url)
    model = create_model("openai-compatible:ft:org:name:7")
    assert model.name == "openai-compatible:ft:org:name:7"
    server.reply({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    asyncio.run(model.complete([Message("user", "hi")]))
    assert server.requests[0]["json"]["model"] == "ft:org:name:7"
    assert "authorization" not in server.requests[0]["headers"]  # the key is optional here


def test_openai_compatible_sends_key_when_set(monkeypatch: pytest.MonkeyPatch, server: Any) -> None:
    monkeypatch.setenv("AUTOBOT_FLOW_BASE_URL", server.url)
    monkeypatch.setenv("AUTOBOT_FLOW_API_KEY", FAKE_KEY)
    server.reply({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    asyncio.run(create_model("openai-compatible:m").complete([Message("user", "hi")]))
    assert server.requests[0]["headers"]["authorization"] == "Bearer " + FAKE_KEY


def test_qwen_needs_its_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    with pytest.raises(ModelError, match="AUTOBOT_FLOW_BASE_URL"):
        create_model("qwen:m")
    monkeypatch.setenv("AUTOBOT_FLOW_BASE_URL", "http://127.0.0.1:1/compatible-mode/v1")
    assert create_model("qwen:m").name == "qwen:m"


@pytest.mark.parametrize(
    ("spec", "words"),
    [
        ("nonsense", "provider:model"),
        (":model", "provider:model"),
        ("openai:", "provider:model"),
        ("nope:model", "unknown provider 'nope'"),
        ("anthropic:m", "ANTHROPIC_API_KEY"),
        ("openai:m", "OPENAI_API_KEY"),
        ("gemini:m", "GEMINI_API_KEY"),
        ("deepseek:m", "DEEPSEEK_API_KEY"),
        ("openai-compatible:m", "AUTOBOT_FLOW_BASE_URL"),
        ("perplexity:m", "PERPLEXITY_API_KEY"),
    ],
)
def test_clear_errors(spec: str, words: str) -> None:
    with pytest.raises(ModelError, match=words):
        create_model(spec)


def test_base_url_must_be_http(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOBOT_FLOW_BASE_URL", "file:///etc/passwd")
    with pytest.raises(ModelError, match="http"):
        create_model("openai-compatible:m")


def test_commands_need_to_be_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry.shutil, "which", lambda exe: None)
    with pytest.raises(ModelError, match="'codex' command on your PATH"):
        create_model("codex:default")
    assert not status("codex").ready and "codex" in status("codex").hint


def test_installed_command_is_created(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry.shutil, "which", lambda exe: "/fake/" + exe)
    for name in ("claude-code", "codex", "gemini-cli", "qwen-code", "opencode"):
        model = create_model(f"{name}:default")
        assert isinstance(model, CommandModel) and model.name == f"{name}:default"
        assert status(name).ready and status(name).kind == "command"


def test_perplexity_is_created_from_its_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PERPLEXITY_API_KEY", FAKE_KEY)
    model = create_model("perplexity:openai/some-model")
    assert isinstance(model, PerplexityModel) and model.name == "perplexity:openai/some-model"
    assert status("perplexity").ready and status("perplexity").kind == "api"


def test_opencode_needs_its_command_and_accepts_odd_model_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(registry.shutil, "which", lambda exe: None)
    with pytest.raises(ModelError, match="'opencode' command on your PATH"):
        create_model("opencode:default")
    assert not status("opencode").ready and status("opencode").hint == "install 'opencode'"
    monkeypatch.setattr(registry.shutil, "which", lambda exe: "/fake/" + exe)
    for spec in ("opencode:default", "opencode:openrouter/vendor/model:free", "opencode:a/b:c"):
        model = create_model(spec)
        assert isinstance(model, CommandModel) and model.name == spec


def test_available_reports_without_leaking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry.shutil, "which", lambda exe: None)
    before = {s.name: s for s in available()}
    assert not any(s.ready for s in before.values())
    assert before["openai"].hint == "set OPENAI_API_KEY"
    assert before["qwen"].hint == "set AUTOBOT_FLOW_BASE_URL and DASHSCOPE_API_KEY"
    assert before["openai-compatible"].hint == "set AUTOBOT_FLOW_BASE_URL"
    assert before["perplexity"].kind == "api"
    assert before["perplexity"].hint == "set PERPLEXITY_API_KEY"

    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setenv("PERPLEXITY_API_KEY", FAKE_KEY)
    monkeypatch.setenv("AUTOBOT_FLOW_BASE_URL", "http://127.0.0.1:1")
    after = available()
    assert {s.name for s in after if s.ready} == {
        "openai",
        "anthropic",
        "perplexity",
        "openai-compatible",
    }
    assert all(FAKE_KEY not in f"{s}" for s in after)
