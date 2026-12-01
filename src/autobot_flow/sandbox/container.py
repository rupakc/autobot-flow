"""The optional container backend: Docker or Podman, found with ``shutil.which``.

It is an external program you install. autobot-flow never pulls or chooses an image, never
installs a runtime and never depends on one. A container reduces risk and does not guarantee
isolation: the runtime, the image and its configuration all matter. Limits are passed to the
runtime as flags; this module cannot verify that the runtime applied them.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import shutil
import signal
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from autobot_flow.sandbox.backend import BackendRequest, BackendResult, BackendStatus
from autobot_flow.sandbox.capabilities import (
    LIMITS,
    RUNTIME_HINT,
    Capabilities,
    find_runtime,
)
from autobot_flow.sandbox.local import _Capture, _exited, _spawn_options
from autobot_flow.spec.sandbox import SandboxProfile

__all__ = [
    "ClientResult",
    "ContainerBackend",
    "ProcessRunner",
    "SubprocessRunner",
    "build_argv",
    "find_runtime",
]

_DEFAULT_PIDS = 256
_MB = 1024 * 1024
_CLIENT_ERROR = 125  # the runtime's own "could not run the container" exit code


@dataclass(frozen=True)
class ClientResult:
    """What the runtime's command-line client did."""

    code: int | None
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool


class ProcessRunner(Protocol):
    """A small seam around starting the runtime's client, so tests can fake it."""

    async def run(
        self, argv: Sequence[str], *, stdin: bytes | None, timeout: float, cap: int
    ) -> ClientResult: ...


class SubprocessRunner:
    """Runs the client with the parent's environment.

    The client needs its own settings (home folder, context, socket) to find the runtime. Nothing
    from this environment reaches the container: the container's environment is never set.
    """

    async def run(
        self, argv: Sequence[str], *, stdin: bytes | None, timeout: float, cap: int
    ) -> ClientResult:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **_spawn_options(),
        )
        assert proc.stdout is not None and proc.stderr is not None
        flood = asyncio.Event()
        out, err = _Capture(cap, flood), _Capture(cap, flood)
        tasks = [
            asyncio.create_task(out.pump(proc.stdout)),
            asyncio.create_task(err.pump(proc.stderr)),
        ]
        if stdin is not None and proc.stdin is not None:
            tasks.append(asyncio.create_task(_feed(proc.stdin, stdin)))
        timed_out = False
        try:
            async with asyncio.timeout(timeout):
                waiter = asyncio.create_task(_exited(proc))
                tripped = asyncio.create_task(flood.wait())
                try:
                    await asyncio.wait({waiter, tripped}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    tripped.cancel()
                    waiter.cancel()
                if proc.returncode is None:
                    _kill_client(proc)
                    await _exited(proc)
                await asyncio.wait(tasks, timeout=2)
        except TimeoutError:
            timed_out = True
            _kill_client(proc)
            await _exited(proc)
        except asyncio.CancelledError:
            _kill_client(proc)
            await _exited(proc)
            raise
        finally:
            for task in tasks:
                task.cancel()
        return ClientResult(
            proc.returncode,
            out.data.decode("utf-8", "replace"),
            err.data.decode("utf-8", "replace"),
            out.truncated or err.truncated,
            timed_out,
        )


async def _feed(stream: asyncio.StreamWriter, data: bytes) -> None:
    with contextlib.suppress(OSError):
        stream.write(data)
        await stream.drain()
    with contextlib.suppress(OSError):
        stream.close()


def _kill_client(proc: asyncio.subprocess.Process) -> None:
    if hasattr(os, "killpg"):  # pragma: no branch - every POSIX host has it
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


def build_argv(
    runtime: str,
    name: str,
    profile: SandboxProfile,
    argv: Sequence[str],
    mounts: Sequence[tuple[str, str]],
    files_dir: str | None,
) -> list[str]:
    """The runtime command line. Never adds a privileged mode, a host socket, a pull or any
    environment value."""
    command = [
        runtime, "run", "--rm", "--name", name,
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "--pids-limit", str(profile.max_processes or _DEFAULT_PIDS),
        "--workdir", "/code" if files_dir else "/work",
        "--tmpfs", "/work:rw,size=64m",
    ]  # fmt: skip
    if profile.memory_mb is not None:
        command += ["--memory", f"{profile.memory_mb}m"]
    if profile.cpu_seconds is not None:
        command += ["--ulimit", f"cpu={profile.cpu_seconds}:{profile.cpu_seconds}"]
    if profile.max_file_mb is not None:
        size = profile.max_file_mb * _MB
        command += ["--ulimit", f"fsize={size}:{size}"]
    if profile.open_files is not None:
        command += ["--ulimit", f"nofile={profile.open_files}:{profile.open_files}"]
    if profile.network == "block":
        command += ["--network", "none"]
    if files_dir:
        command += ["-v", f"{files_dir}:/code:ro"]
    for index, (path, mode) in enumerate(mounts):
        command += ["-v", f"{path}:{container_path(mounts, index)}:{mode}"]
    return [*command, str(profile.container_image), *argv]


def container_path(mounts: Sequence[tuple[str, str]], index: int) -> str:
    """Where mount ``index`` appears inside the container: ``/mnt/ro0``, ``/mnt/rw0``..."""
    mode = mounts[index][1]
    return f"/mnt/{mode}{sum(1 for _, other in mounts[:index] if other == mode)}"


class ContainerBackend:
    """Run a command in a container. ``runtime=None`` means none was found."""

    name = "container"

    def __init__(self, runtime: str | None = None, runner: ProcessRunner | None = None) -> None:
        self._runtime = runtime
        self._runner: ProcessRunner = runner or SubprocessRunner()

    def capabilities(self) -> Capabilities:
        if self._runtime is None:
            return Capabilities("container", frozenset(), {"container": RUNTIME_HINT})
        return Capabilities("container", frozenset(LIMITS), {})

    async def run(self, request: BackendRequest) -> BackendResult:
        started = time.monotonic()
        if self._runtime is None:
            return self._result("not_started", started, detail=RUNTIME_HINT)
        runtime, profile = self._runtime, request.profile
        name = f"autobot-flow-{secrets.token_hex(6)}"
        folder = tempfile.mkdtemp(prefix="autobot-flow-") if request.files else None
        try:
            for file_name, content in request.files.items():
                (Path(folder or "") / file_name).write_text(content, encoding="utf-8")
            argv = list(request.argv)
            for index, (host, _mode) in enumerate(request.mounts):
                where = container_path(request.mounts, index)
                argv = [element.replace(host, where) for element in argv]
            command = build_argv(runtime, name, profile, argv, request.mounts, folder)
            if request.stdin is not None:
                command.insert(3, "-i")
            client = await self._runner.run(
                command,
                stdin=request.stdin,
                timeout=profile.timeout_seconds,
                cap=profile.output_kb * 1024,
            )
            killed = client.timed_out or client.truncated
            cleanup: Literal["confirmed", "unconfirmed"] = "confirmed"
            if killed:
                cleanup = await self._remove(runtime, name)
            return self._from_client(client, started, cleanup)
        finally:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)

    async def _remove(self, runtime: str, name: str) -> Literal["confirmed", "unconfirmed"]:
        """Killing the client does not stop the container, so stop and remove it by name."""
        for step in (["kill", name], ["rm", "-f", name]):
            await self._runner.run([runtime, *step], stdin=None, timeout=30, cap=65536)
        probe = await self._runner.run(
            [runtime, "inspect", name], stdin=None, timeout=30, cap=65536
        )
        return "confirmed" if probe.code not in (0, None) else "unconfirmed"

    def _from_client(
        self, client: ClientResult, started: float, cleanup: Literal["confirmed", "unconfirmed"]
    ) -> BackendResult:
        status: BackendStatus = "exited"
        code, signalled = client.code, None
        if client.timed_out:
            status = "timeout"
        elif client.truncated:
            status = "output_limit"
        elif code == _CLIENT_ERROR:
            return self._result("not_started", started, detail=client.stderr.strip()[:500])
        elif code is not None and code > 128:
            status, signalled, code = "signaled", code - 128, None
        elif code is None:
            status = "signaled"
        return BackendResult(
            status,
            code,
            signalled,
            client.stdout,
            client.stderr,
            client.truncated,
            time.monotonic() - started,
            (),
            {},
            cleanup,
            False,
        )

    @staticmethod
    def _result(status: BackendStatus, started: float, detail: str = "") -> BackendResult:
        return BackendResult(
            status, None, None, "", "", False, time.monotonic() - started, (), {},
            "confirmed", False, detail,
        )  # fmt: skip
