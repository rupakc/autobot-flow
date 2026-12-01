from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

import pytest
from sbhelpers import sync

from autobot_flow.sandbox import container
from autobot_flow.sandbox.backend import BackendRequest
from autobot_flow.sandbox.capabilities import LIMITS
from autobot_flow.sandbox.container import (
    ClientResult,
    ContainerBackend,
    SubprocessRunner,
    build_argv,
    find_runtime,
)
from autobot_flow.sandbox.runtime import Sandbox
from autobot_flow.spec.sandbox import SandboxConfig, SandboxProfile

IMAGE = SandboxProfile(isolation="container", container_image="img:1")


def _boom(*_a: Any, **_k: Any) -> NoReturn:
    raise AssertionError("must not start anything")


def test_argv_has_the_hardening_flags_and_never_the_dangerous_ones() -> None:
    profile = SandboxProfile(
        isolation="container", container_image="img:1", memory_mb=256, network="block"
    )
    argv = build_argv("docker", "abf-1", profile, ["python", "main.py"], [], None)
    assert argv[:3] == ["docker", "run", "--rm"] and argv[argv.index("--network") + 1] == "none"
    assert "--read-only" in argv and argv[argv.index("--memory") + 1] == "256m"
    assert argv[argv.index("--cap-drop") + 1] == "ALL" and "no-new-privileges" in argv
    assert argv[argv.index("--user") + 1] == "65534:65534"
    assert argv[argv.index("--pids-limit") + 1] == "256"
    assert argv[-3:] == ["img:1", "python", "main.py"]
    for bad in ("--privileged", "--pull", "docker.sock", "--env", "-e"):
        assert not any(bad in a for a in argv)


def test_limits_become_runtime_flags_and_null_limits_are_left_out() -> None:
    profile = SandboxProfile(
        isolation="container",
        container_image="i",
        cpu_seconds=5,
        max_file_mb=2,
        open_files=64,
        max_processes=10,
        memory_mb=None,
    )
    argv = build_argv("podman", "n", profile, ["x"], [], None)
    assert "cpu=5:5" in argv and f"fsize={2 * 1024 * 1024}:{2 * 1024 * 1024}" in argv
    assert "nofile=64:64" in argv and argv[argv.index("--pids-limit") + 1] == "10"
    assert "--memory" not in argv
    bare = SandboxProfile(
        isolation="container", container_image="i", cpu_seconds=None, max_file_mb=None,
        open_files=None,
    )  # fmt: skip
    assert "--ulimit" not in build_argv("podman", "n", bare, ["x"], [], None)


def test_network_allow_omits_the_network_flag() -> None:
    assert "--network" not in build_argv("docker", "n", IMAGE, ["x"], [], None)


def test_read_roots_are_mounted_read_only_and_write_roots_read_write() -> None:
    argv = build_argv("podman", "n", IMAGE, ["x"], [("/h/src", "ro"), ("/h/out", "rw")], None)
    assert "/h/src:/mnt/ro0:ro" in argv and "/h/out:/mnt/rw0:rw" in argv
    two = build_argv("podman", "n", IMAGE, ["x"], [("/a", "ro"), ("/b", "ro")], None)
    assert "/b:/mnt/ro1:ro" in two


def test_files_are_mounted_read_only_and_become_the_working_directory() -> None:
    argv = build_argv("docker", "n", IMAGE, ["python", "main.py"], [], "/tmp/f")
    assert "/tmp/f:/code:ro" in argv and argv[argv.index("--workdir") + 1] == "/code"


def test_find_runtime_uses_which_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda n, **k: "/x/podman" if n == "podman" else None)
    assert find_runtime() == "/x/podman"
    monkeypatch.setattr(subprocess, "Popen", _boom)
    assert find_runtime(("nothing",)) is None


class FakeRunner:
    """Records every command. ``hang`` makes the main command time out."""

    def __init__(
        self,
        *,
        hang: bool = False,
        kill_fails: bool = False,
        result: ClientResult | None = None,
    ) -> None:
        self.hang, self.kill_fails, self.result = hang, kill_fails, result
        self.commands: list[list[str]] = []
        self.stdins: list[bytes | None] = []

    @property
    def names(self) -> list[str]:
        return [c[c.index("--name") + 1] for c in self.commands if "--name" in c]

    async def run(
        self, argv: Sequence[str], *, stdin: bytes | None, timeout: float, cap: int
    ) -> ClientResult:
        self.commands.append(list(argv))
        self.stdins.append(stdin)
        if "run" in argv[:2]:
            if self.hang:
                return ClientResult(None, "", "", False, True)
            return self.result or ClientResult(0, "out", "", False, False)
        if argv[1] == "inspect":
            return ClientResult(0 if self.kill_fails else 1, "", "", False, False)
        return ClientResult(0, "", "", False, False)


def req(**kw: Any) -> BackendRequest:
    files = kw.pop("files", {})
    mounts = kw.pop("mounts", ())
    stdin = kw.pop("stdin", None)
    profile = SandboxProfile(isolation="container", container_image="img:1", **kw)
    return BackendRequest(("python", "main.py"), files, stdin, profile, mounts)


@sync
async def test_a_clean_run_returns_the_output_and_removes_nothing_extra() -> None:
    runner = FakeRunner()
    r = await ContainerBackend("docker", runner).run(req())
    assert (r.status, r.exit_code, r.stdout, r.cleanup) == ("exited", 0, "out", "confirmed")
    assert len(runner.commands) == 1


@sync
async def test_a_timeout_kills_the_container_by_name_and_not_only_the_client() -> None:
    runner = FakeRunner(hang=True)
    r = await ContainerBackend("docker", runner).run(req(timeout_seconds=1))
    assert r.status == "timeout" and ["docker", "kill", runner.names[0]] in runner.commands
    assert ["docker", "rm", "-f", runner.names[0]] in runner.commands
    assert r.cleanup == "confirmed"


@sync
async def test_a_failed_kill_is_reported_as_unconfirmed() -> None:
    runner = FakeRunner(hang=True, kill_fails=True)
    r = await ContainerBackend("docker", runner).run(req(timeout_seconds=1))
    assert r.cleanup == "unconfirmed"


@sync
async def test_an_output_flood_also_removes_the_container() -> None:
    runner = FakeRunner(result=ClientResult(None, "x", "", True, False))
    r = await ContainerBackend("docker", runner).run(req())
    assert (
        r.status == "output_limit"
        and r.truncated
        and ["docker", "kill", runner.names[0]] in runner.commands
    )


@sync
async def test_exit_codes_are_mapped() -> None:
    async def run(code: int | None, stderr: str = "") -> Any:
        runner = FakeRunner(result=ClientResult(code, "", stderr, False, False))
        return await ContainerBackend("docker", runner).run(req())

    assert (await run(3)).exit_code == 3
    killed = await run(137)
    assert (killed.status, killed.signal, killed.exit_code) == ("signaled", 9, None)
    assert (await run(None)).status == "signaled"
    refused = await run(125, "docker: daemon says no")
    assert refused.status == "not_started" and "daemon says no" in refused.detail


@sync
async def test_files_mounts_and_stdin_reach_the_runtime(tmp_path: Path) -> None:
    runner = FakeRunner()
    host = str(tmp_path / "data")
    request = BackendRequest(
        ("cat", host),
        {"main.py": "print(1)"},
        b"in",
        SandboxProfile(isolation="container", container_image="img:1"),
        ((host, "ro"),),
    )
    await ContainerBackend("docker", runner).run(request)
    command = runner.commands[0]
    assert command[3] == "-i" and runner.stdins[0] == b"in"
    assert command[-2:] == ["cat", "/mnt/ro0"] and f"{host}:/mnt/ro0:ro" in command
    assert any(a.endswith(":/code:ro") for a in command)


@sync
async def test_without_a_runtime_nothing_starts() -> None:
    r = await ContainerBackend(runtime=None).run(req())
    assert r.status == "not_started" and "docker or podman" in r.detail


def test_without_a_runtime_the_capabilities_name_the_gap_and_the_install_hint() -> None:
    caps = ContainerBackend(runtime=None).capabilities()
    assert "docker or podman" in caps.gaps["container"] and caps.enforced == frozenset()
    assert ContainerBackend("docker").capabilities().enforced == frozenset(LIMITS)


def test_the_sandbox_prepares_a_container_call_with_mounts_and_no_program_lookup(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    profile = SandboxProfile(
        isolation="container", container_image="img:1", read_roots=["src"], network="block"
    )
    sandbox = Sandbox(
        SandboxConfig(profiles={"c": profile}, default="c"),
        tmp_path,
        backends={"container": ContainerBackend("docker", FakeRunner())},
        environ={},
    )
    from autobot_flow.sandbox.template import CommandTemplate

    template = CommandTemplate(argv=("tool-in-image", "{p}"), paths={"p": "read"})
    prepared = sandbox.prepare("t", template, "read", {"p": "src"})
    assert prepared.backend == "container" and prepared.mounts[0][1] == "ro"


def test_from_config_registers_the_container_backend_only_when_a_profile_asks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(container, "find_runtime", lambda *_a: None)
    plain = Sandbox.from_config(SandboxConfig(), tmp_path)
    assert set(plain._backends) == {"local"}
    asked = Sandbox.from_config(SandboxConfig(profiles={"c": IMAGE}), tmp_path)
    assert set(asked._backends) == {"local", "container"}


@sync
async def test_the_real_runner_runs_a_client_with_output_exit_code_and_stdin() -> None:
    runner = SubprocessRunner()
    r = await runner.run(
        [sys.executable, "-c", "import sys;print(sys.stdin.read()+'!');sys.exit(4)"],
        stdin=b"hey", timeout=20, cap=1000,
    )  # fmt: skip
    assert (r.code, r.stdout.replace("\r\n", "\n"), r.timed_out, r.truncated) == (
        4,
        "hey!\n",
        False,
        False,
    )


@sync
async def test_the_real_runner_stops_a_slow_or_flooding_client() -> None:
    runner = SubprocessRunner()
    slow = await runner.run(
        [sys.executable, "-c", "import time;time.sleep(30)"], stdin=None, timeout=1, cap=100
    )
    assert slow.timed_out
    flood = "import sys\nwhile True: sys.stdout.write('x'*65536)"
    big = await runner.run([sys.executable, "-c", flood], stdin=None, timeout=20, cap=1000)
    assert big.truncated and not big.timed_out


@pytest.mark.skipif(
    find_runtime() is None
    or not os.environ.get("AUTOBOT_TEST_IMAGE")
    or not os.environ.get("AUTOBOT_TEST_DOCKER_HOME"),
    reason="needs Docker or Podman, AUTOBOT_TEST_IMAGE (an image already pulled) and "
    "AUTOBOT_TEST_DOCKER_HOME (the runtime client's real home folder)",
)
@sync
async def test_live_container_run_blocks_network_and_hides_the_host_home(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The suite points HOME at an empty folder; the runtime's client needs the real one.
    monkeypatch.setenv("HOME", os.environ["AUTOBOT_TEST_DOCKER_HOME"])
    profile = SandboxProfile(
        isolation="container",
        container_image=os.environ["AUTOBOT_TEST_IMAGE"],
        network="block",
        timeout_seconds=60,
    )
    script = (
        "echo routes=$(awk 'NR>1' /proc/net/route | wc -l);"
        " test ! -e /Users && test ! -e /private && echo no-host-home"
    )
    request = BackendRequest(("sh", "-c", script), {}, None, profile)
    r = await ContainerBackend(find_runtime()).run(request)
    assert r.status == "exited" and r.stdout.split() == ["routes=0", "no-host-home"], r


@sync
async def test_cancelling_the_real_runner_kills_the_client() -> None:
    import asyncio

    task = asyncio.create_task(
        SubprocessRunner().run(
            [sys.executable, "-c", "import time;time.sleep(30.77)"], stdin=None, timeout=60, cap=10
        )
    )
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
