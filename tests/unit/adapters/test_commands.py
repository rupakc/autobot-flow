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
              "listing": os.listdir(".")}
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
