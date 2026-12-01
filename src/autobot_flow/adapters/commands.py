"""Model connections that run a local coding-agent command as a text-only model."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from autobot_flow.adapters.base import Completion, Message, ModelError

__all__ = ["COMMANDS", "CommandModel", "CommandSpec", "build_prompt"]

# Model names go into the argument list, so keep them to plain characters. This also keeps
# `.cmd` launchers on Windows safe: none of the characters here mean anything to cmd.exe.
_SAFE_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$")


@dataclass(frozen=True)
class _Reply:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None
    model: str | None = None


@dataclass(frozen=True)
class CommandSpec:
    """How to run one command: its program name, options, and how to read its output."""

    name: str
    exe: str
    args: Callable[[str | None], list[str]]  # the model, or None for the command's own default
    parse: Callable[[str], _Reply]
    note: str


def build_prompt(messages: Sequence[Message]) -> str:
    """Turn a conversation into one labeled text prompt."""
    parts = [f"[{m.role.upper()}]\n{m.content}" for m in messages]
    parts.append(
        "[INSTRUCTIONS]\nWrite the next ASSISTANT reply to the conversation above. Reply with "
        "text only. Do not use tools, read or edit files, or run commands."
    )
    return "\n\n".join(parts)


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _json(out: str, who: str) -> Any:
    try:
        return json.loads(out)
    except ValueError:
        raise ModelError(f"{who} printed output that is not JSON: {out.strip()[:200]!r}") from None


def _need_text(text: object, who: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ModelError(f"{who} returned an empty reply")
    return text


def _parse_claude(out: str) -> _Reply:
    data = _json(out, "claude-code")
    if not isinstance(data, dict):
        raise ModelError("claude-code printed JSON that is not an object")
    if data.get("is_error"):
        raise ModelError(f"claude-code failed: {str(data.get('result'))[:300]}")
    stop = data.get("stop_reason")
    if stop == "refusal":
        raise ModelError("claude-code refused to answer this request")
    if stop == "max_tokens":
        raise ModelError("claude-code reply was cut off (stop_reason=max_tokens)")
    text = _need_text(data.get("result"), "claude-code")
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    tokens_in = _int(usage.get("input_tokens"))
    if tokens_in is not None:
        for key in ("cache_creation_input_tokens", "cache_read_input_tokens"):
            tokens_in += _int(usage.get(key)) or 0
    cost = data.get("total_cost_usd")
    used = data.get("modelUsage")
    return _Reply(
        text,
        tokens_in,
        _int(usage.get("output_tokens")),
        Decimal(str(cost))
        if isinstance(cost, (int, float)) and not isinstance(cost, bool)
        else None,
        next(iter(used)) if isinstance(used, dict) and len(used) == 1 else None,
    )


def _parse_codex(out: str) -> _Reply:
    text: str | None = None
    usage: dict[str, Any] = {}
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind in ("turn.failed", "error"):
            err = event.get("error", event.get("message"))
            msg = err.get("message") if isinstance(err, dict) else err
            raise ModelError(f"codex failed: {str(msg)[:300]}")
        item = event.get("item")
        if (
            kind == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "agent_message"
        ):
            text = item.get("text") if isinstance(item.get("text"), str) else text
        if kind == "turn.completed" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
    return _Reply(
        _need_text(text, "codex"), _int(usage.get("input_tokens")), _int(usage.get("output_tokens"))
    )


def _parse_gemini(out: str) -> _Reply:
    data = _json(out, "gemini-cli")
    if not isinstance(data, dict):
        raise ModelError("gemini-cli printed JSON that is not an object")
    if data.get("error"):
        err = data["error"]
        raise ModelError(
            f"gemini-cli failed: {str(err.get('message') if isinstance(err, dict) else err)[:300]}"
        )
    return _Reply(_need_text(data.get("response"), "gemini-cli"))


def _parse_qwen(out: str) -> _Reply:
    data = _json(out, "qwen-code")
    last = data[-1] if isinstance(data, list) and data else None
    if not isinstance(last, dict) or last.get("type") != "result":
        raise ModelError("qwen-code printed no result message")
    if last.get("is_error"):
        raise ModelError(f"qwen-code failed: {str(last.get('result'))[:300]}")
    return _Reply(_need_text(last.get("result"), "qwen-code"))


_CREATE_NEW_PROCESS_GROUP = 0x00000200  # the Windows flag value
_STDIN_HINT = "Follow the instructions in the input."

COMMANDS: dict[str, CommandSpec] = {
    "claude-code": CommandSpec(
        "claude-code",
        "claude",
        lambda m: [
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--safe-mode",
            "--no-session-persistence",
            *(["--model", m] if m else []),
        ],
        _parse_claude,
        "tools off with --tools '', MCP/hooks/plugins/CLAUDE.md off with --safe-mode",
    ),
    "codex": CommandSpec(
        "codex",
        "codex",
        lambda m: [
            "exec",
            "--json",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            *(["-m", m] if m else []),
            "-",
        ],
        _parse_codex,
        "tools cannot be turned off; the read-only sandbox blocks edits",
    ),
    "gemini-cli": CommandSpec(
        "gemini-cli",
        "gemini",
        lambda m: [
            "--approval-mode",
            "plan",
            "--output-format",
            "json",
            "-p",
            _STDIN_HINT,
            *(["-m", m] if m else []),
        ],
        _parse_gemini,
        "plan mode: read-only, no shell commands",
    ),
    "qwen-code": CommandSpec(
        "qwen-code",
        "qwen",
        lambda m: [
            "--approval-mode",
            "plan",
            "--safe-mode",
            "--output-format",
            "json",
            "-p",
            _STDIN_HINT,
            *(["-m", m] if m else []),
        ],
        _parse_qwen,
        "plan mode: read-only; --safe-mode turns off MCP, hooks and extensions",
    ),
}


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill the process and everything it started."""
    if proc.returncode is not None:
        return
    if sys.platform == "win32":  # pragma: no cover
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False
        )
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)


class CommandModel:
    """A local coding-agent command used as a text-only model."""

    def __init__(self, name: str, spec: CommandSpec, model: str, exe_path: str) -> None:
        if model != "default" and not _SAFE_MODEL.match(model):
            raise ModelError(
                f"model name {model!r} has characters a command line can't take safely; "
                "use letters, digits and . _ : / @ + - only"
            )
        self.name = name
        self._spec = spec
        self._model = None if model == "default" else model
        self._exe = exe_path

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300.0
    ) -> Completion:
        who = self._spec.name
        args = self._spec.args(self._model)
        popen: dict[str, Any] = (
            {"creationflags": _CREATE_NEW_PROCESS_GROUP}  # pragma: no cover
            if sys.platform == "win32"
            else {"start_new_session": True}
        )
        with tempfile.TemporaryDirectory(prefix="autobot-flow-") as workdir:
            try:
                proc = await asyncio.create_subprocess_exec(
                    self._exe,
                    *args,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=workdir,
                    **popen,
                )
            except OSError as exc:
                raise ModelError(f"could not start {who}: {exc.strerror or exc}") from None
            try:
                out, err = await asyncio.wait_for(
                    proc.communicate(build_prompt(messages).encode("utf-8")), timeout
                )
            except TimeoutError:
                raise ModelError(f"{who} timed out after {timeout:g}s", retryable=True) from None
            finally:
                # Also runs on cancellation: stop the whole process tree, then reap it.
                _kill_tree(proc)
                await proc.wait()
        if proc.returncode != 0:
            detail = (err or out).decode("utf-8", "replace").strip()[:300]
            raise ModelError(f"{who} exited with code {proc.returncode}: {detail}")
        reply = self._spec.parse(out.decode("utf-8", "replace"))
        return Completion(
            text=reply.text,
            model=reply.model or self._model or "default",
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cost_usd=reply.cost_usd,
        )
