from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from autobot_flow.sandbox import _launcher

LAUNCHER = Path(_launcher.__file__)
posix = pytest.mark.posix_only(reason="the launcher uses the resource module and pass_fds")


def launch(
    limits: dict[str, int], strict: int, *argv: str
) -> tuple[int, dict[str, Any] | None, str]:
    """Run the launcher; return (exit code, first status line, stdout)."""
    read, write = os.pipe()
    command = [sys.executable, "-I", str(LAUNCHER), str(write), str(strict), json.dumps(limits)]
    command += ["--", *[a.replace("{fd}", str(write)) for a in argv]]
    done = subprocess.run(command, pass_fds=(write,), capture_output=True, text=True, check=False)
    os.close(write)
    with os.fdopen(read) as pipe:
        lines = [json.loads(line) for line in pipe.read().splitlines()]
    status: dict[str, Any] | None = None
    if lines:
        status = {**lines[0], **lines[1]} if len(lines) > 1 else lines[0]
    return done.returncode, status, done.stdout


@posix
def test_it_applies_limits_reports_them_and_runs_the_program() -> None:
    code, status, out = launch({"open_files": 64}, 0, sys.executable, "-c", "print('hi')")
    assert code == 0 and out == "hi\n" and status is not None
    assert "open_files" in status["applied"] and status["not_applied"] == {}


@posix
def test_the_program_really_sees_the_limit() -> None:
    probe = "import resource; print(resource.getrlimit(resource.RLIMIT_NOFILE)[0])"
    assert launch({"open_files": 64}, 0, sys.executable, "-c", probe)[2] == "64\n"


@posix
def test_core_files_are_off_and_umask_is_private() -> None:
    probe = (
        "import os,resource; m=os.umask(0); print(resource.getrlimit(resource.RLIMIT_CORE)[0],"
        " oct(m))"
    )
    assert launch({}, 0, sys.executable, "-c", probe)[2] == "0 0o77\n"


@posix
def test_a_limit_the_os_refuses_is_reported_not_hidden() -> None:
    code, status, out = launch({"open_files": 2**70}, 0, sys.executable, "-c", "print(1)")
    assert status is not None and "open_files" in status["not_applied"]
    assert code == 0 and out == "1\n" and status["applied"] == []


@posix
def test_strict_mode_aborts_before_the_program_starts() -> None:
    code, status, out = launch({"open_files": 2**70}, 1, sys.executable, "-c", "print('ran')")
    assert code == 70 and status is not None and "abort" in status and out == ""


@posix
def test_a_missing_program_is_reported_as_an_exec_error_with_exit_71() -> None:
    code, status, _ = launch({}, 0, "/no/such/program")
    assert code == 71 and status is not None and "exec_error" in status


@posix
def test_the_status_pipe_is_not_open_in_the_program() -> None:
    probe = (
        "import os, sys\n"
        "try:\n    os.fstat(int(sys.argv[1])); print('open')\n"
        "except OSError:\n    print('closed')\n"
    )
    assert launch({}, 0, sys.executable, "-c", probe, "{fd}")[2] == "closed\n"


@posix
def test_an_unknown_limit_name_is_not_applied() -> None:
    _, status, _ = launch({"bogus": 1}, 0, sys.executable, "-c", "pass")
    assert status is not None and "bogus" in status["not_applied"]


def test_without_the_resource_module_every_limit_is_not_applied() -> None:
    applied, refused = _launcher._apply({"cpu": 1}, None)
    assert applied == [] and refused == {"cpu": "the resource module is missing"}


# The launcher ends in exec, which skips coverage's exit hook, so the in-process tests below
# drive main() with a fake resource module and a fake exec. The tests above check the real thing.


class FakeResource:
    RLIMIT_CORE = 4
    RLIMIT_CPU = 0
    RLIMIT_NOFILE = 7

    def __init__(self) -> None:
        self.calls: list[tuple[int, tuple[int, int]]] = []

    def setrlimit(self, which: int, pair: tuple[int, int]) -> None:
        if which == self.RLIMIT_NOFILE and pair[0] > 100:
            raise ValueError("too large")
        self.calls.append((which, pair))


def _run_main(
    limits: dict[str, int], strict: str, loader: Any
) -> tuple[int, list[dict[str, Any]], list[tuple[str, list[str]]]]:
    read, write = os.pipe()
    execs: list[tuple[str, list[str]]] = []
    old = os.umask(0o022)
    try:
        code = _launcher.main(
            ["x", str(write), strict, json.dumps(limits), "--", "/bin/prog", "a"],
            execv=lambda path, args: execs.append((path, args)),
            loader=loader,
        )
    finally:
        os.umask(old)
    os.close(write)
    with os.fdopen(read) as pipe:
        lines = [json.loads(line) for line in pipe.read().splitlines()]
    return code, lines, execs


def test_main_applies_reports_and_execs_the_program() -> None:
    fake = FakeResource()
    code, lines, execs = _run_main({"cpu": 5, "open_files": 50}, "0", lambda: fake)
    assert execs == [("/bin/prog", ["/bin/prog", "a"])] and code == 71
    assert lines == [{"applied": ["cpu", "open_files"], "not_applied": {}}]
    assert (4, (0, 0)) in fake.calls and (0, (5, 5)) in fake.calls


def test_main_reports_a_limit_the_os_refuses_and_a_name_it_does_not_know() -> None:
    fake = FakeResource()
    _, lines, _ = _run_main({"open_files": 500, "bogus": 1}, "0", lambda: fake)
    assert lines[0]["applied"] == [] and set(lines[0]["not_applied"]) == {"open_files", "bogus"}


def test_main_in_strict_mode_aborts_without_exec() -> None:
    code, lines, execs = _run_main({"open_files": 500}, "1", lambda: FakeResource())
    assert code == 70 and execs == [] and "abort" in lines[0]


def test_main_reports_a_failed_exec() -> None:
    def failing(path: str, args: list[str]) -> None:
        raise FileNotFoundError("nope")

    read, write = os.pipe()
    code = _launcher.main(
        ["x", str(write), "0", "{}", "--", "/p"], execv=failing, loader=lambda: None
    )
    os.close(write)
    with os.fdopen(read) as pipe:
        lines = [json.loads(line) for line in pipe.read().splitlines()]
    assert code == 71 and "exec_error" in lines[1]


def test_the_default_loader_finds_resource_where_it_exists() -> None:
    assert (_launcher._load() is None) == (os.name != "posix")


def test_the_default_loader_reports_a_missing_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "resource", None)
    assert _launcher._load() is None
