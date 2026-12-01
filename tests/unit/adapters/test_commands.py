from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, TypeVar

import pytest

from autobot_flow.adapters.base import Message, ModelError
from autobot_flow.adapters.commands import COMMANDS, CommandModel, build_prompt

T = TypeVar("T")

# A stand-in for a real command. It records how it was started, then does what FAKE_MODE says.
FAKE = textwrap.dedent(
    """
    import json, os, subprocess, sys, time
    data = sys.stdin.buffer.read()
    record = {"argv": sys.argv[1:], "cwd": os.getcwd(), "stdin": data.decode(),
              "listing": os.listdir("."),
              "env": {k: v for k, v in os.environ.items() if k.startswith("OPENCODE_")}}
    mode = os.environ["FAKE_MODE"]
    if mode == "hang":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        record["child"] = child.pid
    with open(os.environ["FAKE_RECORD"], "w") as f:
        json.dump(record, f)
    if mode == "hang":
        time.sleep(60)
    if mode == "fail":
        sys.stderr.write("boom happened")
        sys.exit(3)
    sys.stdout.write(os.environ.get("FAKE_STDOUT", ""))
    """
)

MSGS = [Message("system", "be brief"), Message("user", "hi")]


def run(coro: Awaitable[T]) -> T:
    async def _wrap() -> T:
        return await coro

    return asyncio.run(_wrap())


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., CommandModel]:
    script = tmp_path / "fake_command.py"
    script.write_text(FAKE, encoding="utf-8")
    record = tmp_path / "record.json"
    monkeypatch.setenv("FAKE_RECORD", str(record))

    def make(name: str, stdout: str = "", mode: str = "ok", model: str = "default") -> CommandModel:
        monkeypatch.setenv("FAKE_MODE", mode)
        monkeypatch.setenv("FAKE_STDOUT", stdout)
        real = COMMANDS[name]
        spec = replace(real, args=lambda m: [str(script), *real.args(m)])
        return CommandModel(f"{name}:{model}", spec, model, sys.executable)

    make.record = lambda: json.loads(record.read_text(encoding="utf-8"))  # type: ignore[attr-defined]
    return make


CLAUDE_OUT = json.dumps(
    {
        "type": "result", "is_error": False, "result": "hello", "stop_reason": "end_turn",
        "total_cost_usd": 0.0138616,
        "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1693,
                  "cache_read_input_tokens": 648, "output_tokens": 9},
        "modelUsage": {"claude-x": {}},
    }
)  # fmt: skip
CODEX_OUT = "\n".join(
    [
        "not json",
        json.dumps({"type": "thread.started"}),
        json.dumps({"type": "item.completed", "item": {"type": "reasoning", "text": "hmm"}}),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "hello"}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 8, "output_tokens": 3}}),
        "[1]",
    ]
)


def test_exact_options() -> None:
    assert COMMANDS["claude-code"].args(None) == [
        "-p", "--output-format", "json", "--tools", "", "--safe-mode", "--no-session-persistence",
    ]  # fmt: skip
    assert COMMANDS["claude-code"].args("m1")[-2:] == ["--model", "m1"]
    assert COMMANDS["codex"].args("m1") == [
        "exec", "--json", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral",
        "--ignore-user-config", "--ignore-rules", "-m", "m1", "-",
    ]  # fmt: skip
    assert COMMANDS["codex"].args(None)[-1] == "-" and "-m" not in COMMANDS["codex"].args(None)
    assert COMMANDS["gemini-cli"].args("m1")[:4] == [
        "--approval-mode",
        "plan",
        "--output-format",
        "json",
    ]
    assert COMMANDS["gemini-cli"].args("m1")[-2:] == ["-m", "m1"]
    assert COMMANDS["qwen-code"].args(None)[:3] == ["--approval-mode", "plan", "--safe-mode"]
    assert "-m" not in COMMANDS["qwen-code"].args(None)


def opencode_events(*events: dict[str, Any]) -> str:
    return "\n".join(["warning: not json", *(json.dumps(e) for e in events)])


def oc_text(text: str) -> dict[str, Any]:
    return {"type": "text", "part": {"type": "text", "text": text, "time": {"end": 1}}}


def oc_finish(reason: str = "stop", cost: float = 0.0125, **tokens: Any) -> dict[str, Any]:
    tok = {"total": 99, "input": 10, "output": 4, "reasoning": 2,
           "cache": {"read": 30, "write": 5}, **tokens}  # fmt: skip
    return {"type": "step_finish", "part": {"type": "step-finish", "reason": reason,
                                            "tokens": tok, "cost": cost}}  # fmt: skip


OPENCODE_OUT = opencode_events(
    {"type": "step_start", "part": {}}, oc_text("hel"), oc_text("lo"), oc_finish()
)


def test_prompt_is_labeled() -> None:
    prompt = build_prompt([*MSGS, Message("assistant", "yo")])
    assert (
        prompt.index("[SYSTEM]\nbe brief")
        < prompt.index("[USER]\nhi")
        < prompt.index("[ASSISTANT]\nyo")
    )
    assert "Do not use tools" in prompt


def test_claude_success_and_what_was_run(fake: Any) -> None:
    result = run(fake("claude-code", CLAUDE_OUT, model="claude-x").complete(MSGS))
    assert result.text == "hello" and result.model == "claude-x"
    assert (result.input_tokens, result.output_tokens) == (2 + 1693 + 648, 9)
    assert result.cost_usd == Decimal("0.0138616")
    rec = fake.record()
    assert rec["argv"] == COMMANDS["claude-code"].args("claude-x")
    assert rec["stdin"] == build_prompt(MSGS)
    assert "[SYSTEM]\nbe brief" in rec["stdin"]


def test_runs_in_empty_temp_dir_that_is_removed(fake: Any, tmp_path: Path) -> None:
    run(fake("claude-code", CLAUDE_OUT).complete(MSGS))
    rec = fake.record()
    assert rec["listing"] == []
    assert not Path(rec["cwd"]).exists()
    assert Path(rec["cwd"]).resolve() != Path.cwd().resolve()


def test_long_prompt_goes_through_stdin(fake: Any) -> None:
    big = "x" * 3_000_000
    run(fake("claude-code", CLAUDE_OUT).complete([Message("user", big)]))
    assert big in fake.record()["stdin"]


def test_default_model_uses_commands_own(fake: Any) -> None:
    result = run(fake("codex", CODEX_OUT).complete(MSGS))
    assert "-m" not in fake.record()["argv"] and result.model == "default"


def test_codex_success(fake: Any) -> None:
    result = run(fake("codex", CODEX_OUT, model="gpt:x:1").complete(MSGS))
    assert (result.text, result.input_tokens, result.output_tokens) == ("hello", 8, 3)
    assert result.cost_usd is None and result.model == "gpt:x:1"
    assert fake.record()["argv"] == COMMANDS["codex"].args("gpt:x:1")


def test_gemini_and_qwen_success(fake: Any) -> None:
    out = run(fake("gemini-cli", json.dumps({"response": "hi", "stats": {}})).complete(MSGS))
    assert (out.text, out.input_tokens, out.cost_usd) == ("hi", None, None)
    qwen = json.dumps([{"type": "system"}, {"type": "result", "is_error": False, "result": "yo"}])
    assert run(fake("qwen-code", qwen).complete(MSGS)).text == "yo"


@pytest.mark.parametrize(
    ("name", "out", "words"),
    [
        ("claude-code", "plain text", "not JSON"),
        ("claude-code", "[1]", "not an object"),
        ("claude-code", json.dumps({"is_error": True, "result": "login needed"}), "login needed"),
        ("claude-code", json.dumps({"result": "", "stop_reason": "end_turn"}), "empty"),
        ("claude-code", json.dumps({"result": "par", "stop_reason": "max_tokens"}), "cut off"),
        ("claude-code", json.dumps({"result": "", "stop_reason": "refusal"}), "refused"),
        (
            "codex",
            json.dumps({"type": "turn.failed", "error": {"message": "no quota"}}),
            "no quota",
        ),
        ("codex", json.dumps({"type": "error", "message": "bad"}), "bad"),
        ("codex", json.dumps({"type": "turn.completed"}), "empty"),
        ("gemini-cli", json.dumps({"error": {"message": "denied"}}), "denied"),
        ("gemini-cli", json.dumps({"error": "plain"}), "plain"),
        ("gemini-cli", "[]", "not an object"),
        ("gemini-cli", json.dumps({"response": " "}), "empty"),
        ("qwen-code", json.dumps([]), "no result"),
        ("qwen-code", json.dumps([{"type": "result", "is_error": True, "result": "bad"}]), "bad"),
    ],
)
def test_bad_output(fake: Any, name: str, out: str, words: str) -> None:
    with pytest.raises(ModelError, match=words):
        run(fake(name, out).complete(MSGS))


def test_nonzero_exit_reports_code_and_stderr(fake: Any) -> None:
    with pytest.raises(ModelError, match=r"code 3: boom happened"):
        run(fake("claude-code", mode="fail").complete(MSGS))


def test_missing_program(tmp_path: Path) -> None:
    model = CommandModel(
        "claude-code:default", COMMANDS["claude-code"], "default", str(tmp_path / "nope")
    )
    with pytest.raises(ModelError, match="could not start claude-code"):
        run(model.complete(MSGS))


@pytest.mark.parametrize("bad", ["a b", "-x", "a;b", "a&b", "a%PATH%", 'a"b', "a\nb", ""])
def test_unsafe_model_names_are_refused(bad: str) -> None:
    with pytest.raises(ModelError, match="characters"):
        CommandModel("x", COMMANDS["codex"], bad, "exe")


def test_timeout_kills_the_process_tree(fake: Any) -> None:
    started = time.monotonic()
    with pytest.raises(ModelError, match="timed out") as info:
        run(fake("claude-code", mode="hang").complete(MSGS, timeout=2.0))
    assert info.value.retryable and time.monotonic() - started < 20
    assert_dead(fake.record().get("child"))


def test_cancel_kills_the_process_tree(fake: Any, tmp_path: Path) -> None:
    model = fake("claude-code", mode="hang")

    async def scenario() -> None:
        task = asyncio.ensure_future(model.complete(MSGS, timeout=60))
        for _ in range(200):
            await asyncio.sleep(0.1)
            if (tmp_path / "record.json").exists():
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert_dead(fake.record().get("child"))


def assert_dead(pid: int | None) -> None:
    assert pid is not None
    for _ in range(50):
        if sys.platform == "win32":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, check=False
            ).stdout
            alive = str(pid) in out
        else:
            try:
                os.kill(pid, 0)
                alive = True
            except ProcessLookupError:
                alive = False
        if not alive:
            return
        time.sleep(0.1)
    raise AssertionError(f"child process {pid} is still running")


def test_opencode_exact_options() -> None:
    cmd = COMMANDS["opencode"]
    assert cmd.args(None) == ["run", "--agent", "autobot-flow-text", "--format", "json"]
    assert cmd.args("anthropic/m1")[-2:] == ["--model", "anthropic/m1"]
    # The prompt goes on stdin, never on the command line.
    assert not any("[USER]" in a for a in cmd.args("a/b"))
    config = json.loads(cmd.env["OPENCODE_CONFIG_CONTENT"])
    assert config["default_agent"] == "autobot-flow-text"
    assert config["agent"]["autobot-flow-text"]["permission"] == {"*": "deny"}
    assert cmd.env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert "OPENCODE_PERMISSION" not in cmd.env


@pytest.mark.parametrize("model", ["nomodel", "x/"])
def test_opencode_model_needs_provider_and_name(fake: Any, model: str) -> None:
    with pytest.raises(ModelError, match="provider/model"):
        run(fake("opencode", OPENCODE_OUT, model=model).complete(MSGS))


def test_opencode_success_tokens_and_cost(fake: Any) -> None:
    full = [*MSGS, Message("assistant", "yo"), Message("user", "more")]
    result = run(fake("opencode", OPENCODE_OUT, model="p/vendor/m:free").complete(full))
    assert result.text == "hello" and result.model == "p/vendor/m:free"
    assert (result.input_tokens, result.output_tokens) == (10 + 30 + 5, 4 + 2)
    assert result.cost_usd == Decimal("0.0125")
    rec = fake.record()
    assert rec["argv"] == COMMANDS["opencode"].args("p/vendor/m:free")
    assert rec["argv"][-2:] == ["--model", "p/vendor/m:free"]
    assert rec["stdin"] == build_prompt(full) and "[ASSISTANT]\nyo" in rec["stdin"]


def test_opencode_tools_stay_off_whatever_the_users_settings_say(
    fake: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The user's own settings reach OpenCode through these variables. Ours replaces the inline
    # config and the rest cannot outrank the agent's own deny rule (see docs/models.md).
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps({"permission": "allow"}))
    monkeypatch.setenv("OPENCODE_PERMISSION", json.dumps({"bash": "allow"}))
    monkeypatch.setenv("OPENCODE_DISABLE_PROJECT_CONFIG", "0")
    run(fake("opencode", OPENCODE_OUT).complete(MSGS))
    env = fake.record()["env"]
    assert env["OPENCODE_CONFIG_CONTENT"] == COMMANDS["opencode"].env["OPENCODE_CONFIG_CONTENT"]
    assert env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert json.loads(env["OPENCODE_PERMISSION"]) == {"bash": "allow"}  # left alone on purpose


def test_other_commands_get_no_extra_environment(fake: Any) -> None:
    run(fake("codex", CODEX_OUT).complete(MSGS))
    assert fake.record()["env"] == {}


def test_opencode_long_prompt_goes_through_stdin(fake: Any) -> None:
    big = "line\n" * 600_000
    run(fake("opencode", OPENCODE_OUT).complete([Message("user", big)]))
    rec = fake.record()
    assert big in rec["stdin"].replace("\r\n", "\n")
    assert all(len(a) < 100 for a in rec["argv"])


def test_opencode_usage_is_optional(fake: Any) -> None:
    out = opencode_events(oc_text("hi"), {"type": "step_finish", "part": {"reason": "stop"}})
    result = run(fake("opencode", out).complete(MSGS))
    assert (result.text, result.input_tokens, result.output_tokens) == ("hi", None, None)
    assert result.cost_usd is None
    assert run(fake("opencode", opencode_events(oc_text("hi"))).complete(MSGS)).text == "hi"


def test_opencode_adds_up_steps(fake: Any) -> None:
    out = opencode_events(oc_text("a"), oc_finish(cost=0.5), oc_text("b"), oc_finish(cost=0.25))
    result = run(fake("opencode", out).complete(MSGS))
    assert (result.text, result.cost_usd, result.input_tokens) == ("ab", Decimal("0.75"), 90)


@pytest.mark.parametrize(
    ("out", "words"),
    [
        ("", "empty"),
        (opencode_events(oc_finish()), "empty"),
        (opencode_events(oc_text(" "), oc_finish()), "empty"),
        (opencode_events(oc_text("par"), oc_finish("length")), "cut off"),
        (opencode_events(oc_text("x"), oc_finish("content-filter")), "refused"),
        (opencode_events(oc_text("x"), oc_finish("tool-calls")), "stopped early"),
        (opencode_events(oc_text("x"), oc_finish("error")), "stopped early"),
        (
            opencode_events({"type": "tool_use", "part": {"tool": "bash"}}, oc_text("x")),
            "tried to use a tool",
        ),
        (
            opencode_events(
                {"type": "error", "error": {"name": "E", "data": {"message": "no auth"}}}
            ),
            "no auth",
        ),
        (opencode_events({"type": "error", "error": {"name": "UnknownError"}}), "UnknownError"),
        (opencode_events({"type": "error", "error": "plain"}), "plain"),
    ],
)
def test_opencode_bad_output(fake: Any, out: str, words: str) -> None:
    with pytest.raises(ModelError, match=words):
        run(fake("opencode", out).complete(MSGS))


def test_opencode_nonzero_exit(fake: Any) -> None:
    with pytest.raises(ModelError, match=r"opencode exited with code 3: boom happened"):
        run(fake("opencode", mode="fail", model="a/b").complete(MSGS))
