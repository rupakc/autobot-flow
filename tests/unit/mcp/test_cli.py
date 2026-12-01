"""``mcp pin``, ``mcp list`` and ``doctor``. Servers are fakes; every name and token is made up."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from autobot_flow.actions.mcp import LOCK_NAME
from autobot_flow.adapters.mcp_base import McpConnectError, RawTool
from autobot_flow.app import cli

SCHEMA: dict[str, Any] = {"type": "object"}
YAML = (
    "goal: g\nmcp:\n  s:\n    command: [run]\n    expose: ['m*']\n"
    "    facts:\n      'make': {effect: read, risk: low}\n"
)


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "autobot.yaml"
    path.write_text(YAML, encoding="utf-8")
    return path


def use(monkeypatch: pytest.MonkeyPatch, connector: Any) -> None:
    monkeypatch.setattr(cli, "_connector", lambda: connector)


def two_tools(FakeConnection: Any) -> Any:
    return FakeConnection(
        [RawTool("make", "Make a\nthing", SCHEMA, {}), RawTool("zap", "d" * 300, SCHEMA, {})]
    )


def test_cli_pin_writes_the_lock_and_prints_what_it_found(
    config: Path,
    tmp_path: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    FakeConnection: Any,
    FakeConnector: Any,
):
    conn = two_tools(FakeConnection)
    use(monkeypatch, FakeConnector(conn))
    assert cli.main(["mcp", "pin", "-c", str(config)]) == 0
    assert (tmp_path / LOCK_NAME).is_file()
    out = capsys.readouterr().out
    assert "mcp.s.make  read/low  Make a thing" in out
    assert "mcp.s.zap  change/high  " + "d" * 200 + "\n" in out
    assert "added: make, zap" in out
    assert conn.calls == []


def test_cli_pin_reports_removed_and_changed(
    config: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    FakeConnection: Any,
    FakeConnector: Any,
):
    use(monkeypatch, FakeConnector(two_tools(FakeConnection)))
    cli.main(["mcp", "pin", "-c", str(config)])
    capsys.readouterr()
    again = FakeConnection([RawTool("make", "different", SCHEMA, {})])
    use(monkeypatch, FakeConnector(again))
    assert cli.main(["mcp", "pin", "--server", "s", "-c", str(config)]) == 0
    out = capsys.readouterr().out
    assert "removed: zap" in out and "changed: make" in out


def test_cli_list_never_connects_and_shows_expose(
    config: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    FakeConnection: Any,
    FakeConnector: Any,
):
    use(monkeypatch, FakeConnector(two_tools(FakeConnection)))
    cli.main(["mcp", "pin", "-c", str(config)])
    capsys.readouterr()
    use(monkeypatch, boom)
    assert cli.main(["mcp", "list", "-c", str(config)]) == 0
    out = capsys.readouterr().out
    assert "s: pinned" in out and "exposed  make" in out and "hidden   zap" in out
    assert cli.main(["mcp", "list", "--json", "-c", str(config)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["s"]["tools"] == [
        {"name": "make", "exposed": True},
        {"name": "zap", "exposed": False},
    ]


def test_cli_list_shows_unpinned_and_changed(
    config: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    FakeConnection: Any,
    FakeConnector: Any,
):
    assert cli.main(["mcp", "list", "-c", str(config)]) == 0
    assert "s: not pinned" in capsys.readouterr().out
    use(monkeypatch, FakeConnector(two_tools(FakeConnection)))
    cli.main(["mcp", "pin", "-c", str(config)])
    config.write_text(YAML.replace("[run]", "[other]"), encoding="utf-8")
    capsys.readouterr()
    cli.main(["mcp", "list", "-c", str(config)])
    assert "changed since pinned" in capsys.readouterr().out


def boom(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("must not connect")


def test_cli_pin_without_the_extra_prints_the_hint_and_fails(
    config: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setitem(sys.modules, "mcp", None)
    assert cli.main(["mcp", "pin", "-c", str(config)]) == 1
    assert "autobot-flow[mcp]" in capsys.readouterr().err


def test_cli_other_commands_do_not_connect(
    config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
):
    use(monkeypatch, boom)
    monkeypatch.chdir(tmp_path)
    for command in ("show", "simulate", "status", "plan"):
        cli.main([command, "-c", str(config)])  # may fail for other reasons; must not connect
    assert cli.main(["doctor"]) == 0


def test_doctor_reports_the_extra(capsys: Any, monkeypatch: pytest.MonkeyPatch):
    assert cli.main(["doctor"]) == 0
    assert "mcp: " in capsys.readouterr().out
    monkeypatch.setattr(
        cli, "_mcp_ready", lambda: (False, "install the extra: pip install 'autobot-flow[mcp]'")
    )
    assert cli.main(["doctor"]) == 0
    assert "mcp: install the extra: pip install 'autobot-flow[mcp]'" in capsys.readouterr().out
    assert cli.main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[-1] == {
        "name": "mcp",
        "kind": "extra",
        "ready": False,
        "hint": "install the extra: pip install 'autobot-flow[mcp]'",
    }
    assert {"name", "kind", "ready", "hint"} == set(data[0])


def test_cli_pin_json_output(
    config: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    FakeConnection: Any,
    FakeConnector: Any,
):
    use(monkeypatch, FakeConnector(two_tools(FakeConnection)))
    assert cli.main(["mcp", "pin", "--json", "-c", str(config)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["problems"] == []
    assert data["servers"]["s"]["added"] == ["make", "zap"]
    assert data["servers"]["s"]["tools"][0]["effect"] == "read"


def test_pin_exits_failed_on_problems_and_unknown_server_is_usage(
    config: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch, FakeConnector: Any
):
    use(monkeypatch, FakeConnector(fail_with=McpConnectError("no route")))
    assert cli.main(["mcp", "pin", "-c", str(config)]) == 1
    assert "no route" in capsys.readouterr().err
    assert cli.main(["mcp", "pin", "--server", "nope", "-c", str(config)]) == 2


def test_secret_values_never_reach_the_lock_or_output(
    tmp_path: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    FakeConnection: Any,
    FakeConnector: Any,
):
    secret = "tok-SECRET-123"
    path = tmp_path / "autobot.yaml"
    path.write_text("goal: g\nmcp:\n  s:\n    command: [run]\n    env_from: [MY_TOKEN]\n")
    monkeypatch.setenv("MY_TOKEN", secret)
    use(monkeypatch, FakeConnector(fail_with=McpConnectError(f"bad login {secret}")))
    assert cli.main(["mcp", "pin", "-c", str(path)]) == 1
    use(monkeypatch, FakeConnector(FakeConnection([RawTool("a", "d", SCHEMA, {})])))
    assert cli.main(["mcp", "pin", "--json", "-c", str(path)]) == 0
    assert cli.main(["mcp", "list", "-c", str(path)]) == 0
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    assert secret not in (tmp_path / LOCK_NAME).read_text()
