"""The serve command, with fake models and loopback sockets only."""

from __future__ import annotations

import json
import os
import signal
import socket
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from plan_support import write_plan
from service_support import Script, final, wait_until

from autobot_flow.app import cli, workflow
from autobot_flow.app.workflow import Workflow
from autobot_flow.service import main as service_main
from autobot_flow.service.lock import StateLock
from autobot_flow.spec.config import load_config

TOKEN = "t" * 24
OPERATOR = "p" * 24
TOOLS = "from autobot_flow import tool\n\n\n@tool\ndef send() -> str:\n    return 'sent'\n"


class Models:
    """Replaces model creation so no provider is ever contacted."""

    def __init__(self) -> None:
        self.script = Script([])
        self.created = 0

    def __call__(self, spec: Any) -> Script:
        self.created += 1
        return self.script


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> Models:
    made = Models()
    monkeypatch.setattr(workflow, "create_model", made)
    for name in (
        "AUTOBOT_FLOW_SERVICE_TOKEN",
        "AUTOBOT_FLOW_OPERATOR_TOKEN",
        "AUTOBOT_FLOW_HOST",
        "AUTOBOT_FLOW_PORT",
        "AUTOBOT_FLOW_STATE_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    return made


def make_project(root: Path, extra: str = "", plan: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "tools.py").write_text(TOOLS, encoding="utf-8")
    path = root / "autobot.yaml"
    path.write_text(
        "goal: Say hello\nmodels: {default: fake:x}\ntools: [tools.py]\n" + extra,
        encoding="utf-8",
    )
    if plan:
        write_plan(load_config(path), root, ["send"])
    return path


@pytest.fixture
def project(tmp_path: Path, models: Models) -> Path:
    return make_project(tmp_path / "proj")


def args_for(project: Path, *more: str) -> Any:
    return cli._parser().parse_args(["serve", "-c", str(project), *more])


def test_check_prints_forecast_and_does_not_bind_or_lock(project: Path, capsys: Any) -> None:
    assert cli.main(["serve", "-c", str(project), "--check", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["forecast"] == {"send": "holds"} and out["autonomy"] == "semi-autonomous"
    assert out["answering_enabled"] is False and out["inputs"] == []
    assert not (project.parent / ".autobot-flow" / "service.lock").exists()


def test_check_text_goes_to_stderr_not_stdout(
    project: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTOBOT_FLOW_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("AUTOBOT_FLOW_OPERATOR_TOKEN", OPERATOR)
    assert cli.main(["serve", "-c", str(project), "--check"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and "send: holds" in captured.err and "on" in captured.err
    assert TOKEN not in captured.err and OPERATOR not in captured.err


def test_fully_autonomous_needs_the_flag(tmp_path: Path, models: Models, capsys: Any) -> None:
    path = make_project(tmp_path / "auto", "autonomy: fully-autonomous\n")
    assert cli.main(["serve", "-c", str(path), "--check"]) == 2
    assert "--allow-fully-autonomous" in capsys.readouterr().err
    assert cli.main(["serve", "-c", str(path), "--check", "--allow-fully-autonomous"]) == 0


def test_require_no_holds_refuses_when_a_tool_always_holds(project: Path, capsys: Any) -> None:
    assert cli.main(["serve", "-c", str(project), "--check", "--require-no-holds"]) == 2
    assert "send" in capsys.readouterr().err


def test_require_no_holds_passes_when_nothing_holds(
    tmp_path: Path, models: Models, capsys: Any
) -> None:
    rules = "rules: [{action: send, effect: allow, approval: never}]\n"
    path = make_project(tmp_path / "ok", rules)
    assert cli.main(["serve", "-c", str(path), "--check", "--require-no-holds"]) == 0


def test_non_loopback_without_token_is_exit_2(project: Path, capsys: Any) -> None:
    assert cli.main(["serve", "-c", str(project), "--check", "--host", "0.0.0.0"]) == 2
    assert "AUTOBOT_FLOW_SERVICE_TOKEN" in capsys.readouterr().err


def test_missing_plan_is_exit_2_and_never_plans(
    tmp_path: Path, models: Models, capsys: Any
) -> None:
    path = make_project(tmp_path / "noplan", plan=False)
    assert cli.main(["serve", "-c", str(path), "--check"]) == 2
    assert "no plan" in capsys.readouterr().err
    assert models.created == 0 and models.script.calls == []


def test_serving_without_any_token_is_refused(project: Path, capsys: Any) -> None:
    assert cli.main(["serve", "-c", str(project), "--port", "0"]) == 2
    assert "AUTOBOT_FLOW_SERVICE_TOKEN" in capsys.readouterr().err
    assert not (project.parent / ".autobot-flow" / "service.lock").exists()


@pytest.mark.parametrize(
    ("more", "env"),
    [
        ([], {"AUTOBOT_FLOW_PORT": "abc"}),
        ([], {"AUTOBOT_FLOW_PORT": "70000"}),
        (["--workers", "0"], {}),
        (["--drain-seconds", "-1"], {}),
    ],
)
def test_bad_numbers_are_exit_2(
    project: Path, monkeypatch: pytest.MonkeyPatch, more: list[str], env: dict[str, str]
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert cli.main(["serve", "-c", str(project), "--check", *more]) == 2


@pytest.fixture
def running(project: Path) -> Iterator[Any]:
    """Start the service on a loopback port in a thread; yield helpers."""
    started: list[Any] = []

    def go(*more: str, env: dict[str, str] | None = None) -> Any:
        stop = threading.Event()
        ready = threading.Event()
        ports: list[int] = []
        codes: list[int] = []
        args = args_for(project, "--port", "0", *more)
        flow = Workflow.from_file(project, state_dir=service_main.state_dir_option(args, {}))
        merged = {"AUTOBOT_FLOW_SERVICE_TOKEN": TOKEN, **(env or {})}

        def on_ready(host: str, port: int) -> None:
            ports.append(port)
            ready.set()

        def work() -> None:
            codes.append(service_main.serve_command(args, flow, merged, stop, on_ready))

        thread = threading.Thread(target=work)
        thread.start()
        started.append((stop, thread))
        assert ready.wait(10), "the service did not start"
        return f"http://127.0.0.1:{ports[0]}", flow, stop, thread, codes

    yield go
    for stop, thread in started:
        stop.set()
        thread.join(10)


def call(url: str, token: str | None, body: Any = None) -> tuple[int, Any]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_serve_runs_a_submitted_run_and_stops_cleanly(
    project: Path, running: Any, models: Models
) -> None:
    models.script.replies = [final("done")]
    base, flow, stop, thread, codes = running("--workers", "1")
    status, reply = call(base + "/v1/runs", TOKEN, {"inputs": {}})
    assert status == 202
    wait_until(lambda: flow.runs()[0].status == "completed")
    status, detail = call(f"{base}/v1/runs/{reply['run_id']}", TOKEN)
    assert detail["output"] == "done"
    assert StateLock.held_elsewhere(flow.state_dir) is True
    stop.set()
    thread.join(10)
    assert codes == [0]
    assert StateLock.held_elsewhere(flow.state_dir) is False
    started = [e for e in flow.store.journal("") if e.kind == "started"]
    assert started[0].detail == {
        "autonomy": "semi-autonomous",
        "fully_autonomous_acknowledged": False,
    }


def test_second_service_on_the_same_state_dir_exits_2(
    project: Path, running: Any, capsys: Any
) -> None:
    _, flow, *_ = running()
    args = args_for(project, "--port", "0")
    assert service_main.serve_command(args, flow, {"AUTOBOT_FLOW_SERVICE_TOKEN": TOKEN}) == 2
    assert "another autobot-flow service" in capsys.readouterr().err


def test_no_auth_serves_on_loopback_and_warns(
    running: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="autobot_flow.service")
    base, *_ = running("--no-auth", env={"AUTOBOT_FLOW_SERVICE_TOKEN": ""})
    assert call(base + "/v1/info", None)[0] == 200
    assert "--no-auth" in caplog.text


def test_operator_token_absence_is_logged(running: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="autobot_flow.service")
    running()
    assert "no operator token" in caplog.text


def test_port_in_use_is_exit_2_and_releases_the_lock(project: Path, capsys: Any) -> None:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        args = args_for(project, "--port", str(port))
        flow = Workflow.from_file(project)
        code = service_main.serve_command(args, flow, {"AUTOBOT_FLOW_SERVICE_TOKEN": TOKEN})
    assert code == 2 and "can't listen" in capsys.readouterr().err
    assert StateLock.held_elsewhere(flow.state_dir) is False


def test_cli_run_and_resume_refuse_while_the_service_lock_is_held(
    project: Path, capsys: Any
) -> None:
    with StateLock(project.parent / ".autobot-flow"):
        assert cli.main(["run", "-c", str(project)]) == 2
        assert "a service is running" in capsys.readouterr().err
        assert cli.main(["resume", "-c", str(project), "abc"]) == 2
        assert cli.main(["status", "-c", str(project)]) == 0


def test_cli_allows_approve_while_the_service_runs(project: Path, running: Any) -> None:
    _, flow, *_ = running()
    run, _ = flow.create_run()
    item = flow.store.item(run, "one", 0, "approval", "Allow x?")
    assert cli.main(["approve", item.id, "-c", str(project)]) == 0
    assert flow.store.open_items() == []


def test_env_supplies_host_port_and_state_dir(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv("AUTOBOT_FLOW_STATE_DIR", str(data))
    monkeypatch.setenv("AUTOBOT_FLOW_HOST", "0.0.0.0")
    assert cli.main(["serve", "-c", str(project), "--check"]) == 2  # host from env needs a token
    capsys.readouterr()
    args = args_for(project)
    assert service_main.state_dir_option(args, os.environ) == data
    flow = Workflow.from_file(project, state_dir=data)
    monkeypatch.setenv("AUTOBOT_FLOW_PORT", "9123")
    settings = service_main.resolve(args, flow, os.environ)
    assert (settings.host, settings.port, settings.state_dir) == ("0.0.0.0", 9123, data.resolve())
    flagged = service_main.resolve(
        args_for(project, "--host", "127.0.0.1", "--port", "1"), flow, os.environ
    )
    assert (flagged.host, flagged.port) == ("127.0.0.1", 1)


def test_probe_ok_and_down(running: Any, capsys: Any) -> None:
    base, *_ = running()
    assert cli.main(["serve", "--probe", base]) == 0
    assert capsys.readouterr().out == "ok\n"
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        closed = free.getsockname()[1]
    assert cli.main(["serve", "--probe", f"http://127.0.0.1:{closed}"]) == 1
    assert cli.main(["serve", "--probe", "file:///etc/passwd"]) == 2


def test_probe_rejects_a_service_that_is_not_ok(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    class Reply:
        def __enter__(self) -> Reply:
            return self

        def __exit__(self, *exc: Any) -> None: ...

        def read(self) -> bytes:
            return b'{"status": "nope"}'

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Reply())
    assert service_main.probe("http://127.0.0.1:1") == 1


def test_signal_handler_sets_the_stop_event() -> None:
    stop = threading.Event()
    service_main.stop_handler(stop)(signal.SIGTERM, None)
    assert stop.is_set()


@pytest.mark.posix_only(reason="sends a real SIGINT to this process to test signal handling")
def test_sigint_stops_the_service_with_the_installed_handlers(project: Path) -> None:
    saved = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGTERM)}
    args = args_for(project, "--port", "0")
    flow = Workflow.from_file(project)

    def on_ready(host: str, port: int) -> None:
        threading.Timer(0.1, os.kill, (os.getpid(), signal.SIGINT)).start()

    try:
        code = service_main.serve_command(
            args, flow, {"AUTOBOT_FLOW_SERVICE_TOKEN": TOKEN}, None, on_ready
        )
    finally:
        for number, handler in saved.items():
            signal.signal(number, handler)
    assert code == 0


def test_tokens_never_printed(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AUTOBOT_FLOW_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("AUTOBOT_FLOW_OPERATOR_TOKEN", TOKEN)  # equal: refused
    assert cli.main(["serve", "-c", str(project), "--check"]) == 2
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err + caplog.text
