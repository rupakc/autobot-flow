"""The command line, using fake models."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import autobot_flow
from autobot_flow.adapters.base import Completion, ModelError
from autobot_flow.app import cli, workflow


class Fake:
    name = "fake"

    def __init__(self) -> None:
        self.replies: list[str] = []

    async def complete(self, messages: Any, **options: Any) -> Completion:
        if not self.replies:
            raise ModelError("no more replies")
        return Completion(self.replies.pop(0), self.name)


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Fake:
    model = Fake()
    monkeypatch.setattr(workflow, "create_model", lambda spec: model)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    return model


def final(text: Any) -> str:
    return json.dumps({"type": "final", "output": text})


def small_project(extra: str = "") -> None:
    Path("autobot.yaml").write_text(
        "goal: Say hello\ninputs: {who: A name}\nmodels: {default: fake:x}\n" + extra,
        encoding="utf-8",
    )


PLAN = {
    "summary": "Says hello.",
    "agents": [{"name": "greeter", "instructions": "Be kind."}],
    "steps": [{"id": "hello", "agent": "greeter", "task": "Say hello."}],
    "result_step": "hello",
}


def test_example_runs_from_start_to_finish(fake: Fake, capsys: Any) -> None:
    assert cli.main(["init", "--model", "fake:x"]) == 0
    assert "tools.py" in capsys.readouterr().out
    assert cli.main(["init", "--model", "fake:x"]) == 2
    assert cli.main(["show"]) == 0
    assert "after decisions, actions" in capsys.readouterr().out
    assert cli.main(["show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["result_step"] == "brief"
    assert cli.main(["simulate"]) == 0
    assert "Simulation: completed" in capsys.readouterr().out
    assert cli.main(["simulate", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "completed"
    save = {"type": "tool", "tool": "save_brief", "arguments": {"markdown": "# Brief"}}
    results = [{"passed": True, "reason": "r"}, {"passed": False, "reason": "r"}]
    fake.replies = [
        final("x"),
        final("y"),
        json.dumps(save),
        final("# Brief"),
        json.dumps({"results": results}),
    ]
    assert cli.main(["run"]) == 0
    shown = capsys.readouterr()
    assert "# Brief" in shown.out and "pass:" in shown.err and "FAIL:" in shown.err
    assert Path("brief.md").read_text(encoding="utf-8") == "# Brief"
    assert cli.main(["status"]) == 0
    assert "completed" in capsys.readouterr().out


def test_plan_questions_inputs_and_waiting(
    fake: Fake, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    small_project()
    ask = '{"questions": ["Formal?"]}'
    fake.replies = [ask, ask]
    assert cli.main(["plan"]) == 3
    assert "Formal?" in capsys.readouterr().out
    assert cli.main(["plan", "--json"]) == 3
    assert json.loads(capsys.readouterr().out) == {"questions": ["Formal?"]}
    fake.replies = [json.dumps(PLAN)]
    assert cli.main(["plan", "--answer", "Formal?", "No", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["clarifications"] == {"Formal?": "No"}
    monkeypatch.setattr(sys, "stdin", Terminal("\nYes\n"))
    fake.replies = [ask, json.dumps(PLAN)]
    assert cli.main(["plan"]) == 0
    assert "greeter" in capsys.readouterr().out

    monkeypatch.setattr(sys, "stdin", io.StringIO())
    assert cli.main(["run"]) == 2
    assert cli.main(["run", "-i", "broken"]) == 2
    Path("list.json").write_text("[]", encoding="utf-8")
    assert cli.main(["run", "--inputs", "list.json"]) == 2
    Path("in.json").write_text('{"who": "Ada"}', encoding="utf-8")
    question = json.dumps({"type": "ask", "question": "Which language?"})
    fake.replies = [question]
    assert cli.main(["run", "--inputs", "in.json"]) == 3
    assert "Which language?" in capsys.readouterr().err
    assert cli.main(["status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    item, run = status["waiting"][0]["id"], status["runs"][0]["id"]
    assert cli.main(["approve", "nope"]) == 2
    assert cli.main(["answer", item, "French"]) == 0
    assert cli.main(["answer", item, "German"]) == 2
    fake.replies = [final({"text": "Bonjour"})]
    capsys.readouterr()
    assert cli.main(["resume", run, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["output"] == {"text": "Bonjour"}

    monkeypatch.setattr(sys, "stdin", Terminal("English\n"))
    fake.replies = [question, final("Hello")]
    assert cli.main(["run", "-i", "who=Ada"]) == 0
    monkeypatch.setattr(sys, "stdin", Terminal(""))
    fake.replies = [question]
    assert cli.main(["run", "-i", "who=Ada"]) == 3
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    assert cli.main(["status"]) == 0
    assert cli.main(["run", "-i", "who=Ada"]) == 1
    assert "no more replies" in capsys.readouterr().err


def test_approvals_errors_and_doctor(
    fake: Fake, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    Path("tools.py").write_text(
        "from autobot_flow import tool\n\n\n@tool\ndef send() -> str:\n    return 'sent'\n",
        encoding="utf-8",
    )
    small_project("tools: [tools.py]\n")
    with_tool = {**PLAN, "agents": [{**PLAN["agents"][0], "tools": ["send"]}]}  # type: ignore[dict-item]
    fake.replies = [json.dumps(with_tool)]
    assert cli.main(["plan"]) == 0
    use = json.dumps({"type": "tool", "tool": "send", "arguments": {}})
    fake.replies = [use, final("ok")]
    monkeypatch.setattr(sys, "stdin", Terminal("maybe\napprove\n"))
    assert cli.main(["run", "-i", "who=Ada"]) == 0
    assert "approve, deny" in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    fake.replies = [use]
    assert cli.main(["run", "-i", "who=Ada"]) == 3
    capsys.readouterr()
    assert cli.main(["status", "--json"]) == 0
    item = json.loads(capsys.readouterr().out)["waiting"][0]["id"]
    assert cli.main(["deny", item, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["answer"] == "deny"
    assert cli.main(["plan"]) == 1
    assert "Model error" in capsys.readouterr().err
    assert cli.main(["show", "-c", "missing.yaml"]) == 2

    def stop(args: Any) -> int:
        raise KeyboardInterrupt

    assert cli.main(["doctor"]) == 0
    assert "claude-code" in capsys.readouterr().out
    assert cli.main(["doctor", "--json"]) == 0
    monkeypatch.setattr(cli, "_run_command", stop)
    assert cli.main(["doctor"]) == 1


def test_version_and_public_names() -> None:
    shown = subprocess.run(
        [sys.executable, "-m", "autobot_flow", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert shown.stdout.strip() == autobot_flow.__version__ == "0.8.0"
    with pytest.raises(AttributeError):
        autobot_flow.nothing  # noqa: B018
