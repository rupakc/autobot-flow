"""The standard-library backend: limits through a launcher, a fresh folder and a scrubbed env.

This is a resource and accident guard, not a security boundary. It limits time, output and (where
the operating system allows) CPU, address space, file size and open files. It does not stop a
process from reading or writing any file the account can reach, using the network, signalling
other processes of the account, leaving its process group or exploiting the operating system.
Limits the system can't apply are reported as not enforced; they are never silently skipped.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from autobot_flow.sandbox import _launcher
from autobot_flow.sandbox.backend import BackendRequest, BackendResult, BackendStatus
from autobot_flow.sandbox.capabilities import (
    Capabilities,
    Platform,
    detect_platform,
    expected_gaps,
    local_capabilities,
)
from autobot_flow.sandbox.env import build_env
from autobot_flow.spec.sandbox import SandboxProfile

__all__ = ["LocalBackend"]

_LAUNCHER = str(Path(_launcher.__file__))
_MB = 1024 * 1024
_CHUNK = 65536
_CONFIRM_SECONDS = 1.0


def _run_taskkill(pid: int) -> None:  # pragma: no cover - runs only on Windows
    subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False, timeout=10
    )


def _spawn_options() -> dict[str, Any]:
    if os.name == "nt":  # pragma: no cover - runs only on Windows
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _limit_values(profile: SandboxProfile) -> dict[str, int]:
    """The launcher's native numbers (seconds, bytes, counts) for the limits a profile asks for."""
    values: dict[str, int | None] = {
        "cpu": profile.cpu_seconds,
        "memory": None if profile.memory_mb is None else profile.memory_mb * _MB,
        "file_size": None if profile.max_file_mb is None else profile.max_file_mb * _MB,
        "open_files": profile.open_files,
        "processes": profile.max_processes,
    }
    return {name: value for name, value in values.items() if value is not None}


def _group_alive(pgid: int) -> bool:
    if not hasattr(os, "killpg"):  # pragma: no cover - Windows has no process groups to ask
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - macOS reports a group of zombies this way
        return True
    return True


async def _confirm_gone(pgid: int) -> bool:
    deadline = time.monotonic() + _CONFIRM_SECONDS
    while _group_alive(pgid):
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.01)
    return True


async def _exited(proc: asyncio.subprocess.Process) -> None:
    """Wait until the process itself has ended.

    ``proc.wait()`` also waits for its pipes to close, and a leftover grandchild can hold them
    open for as long as it likes, so this polls the return code instead.
    """
    while proc.returncode is None:
        await asyncio.sleep(0.01)


class _Capture:
    """Reads one stream and keeps the first ``cap`` bytes.

    Passing the cap sets ``flood`` (the caller then kills the process). Reading goes on, throwing
    the rest away, because the stream only closes once the process is gone.
    """

    def __init__(self, cap: int, flood: asyncio.Event) -> None:
        self.data = bytearray()
        self.cap = cap
        self.flood = flood
        self.truncated = False

    async def pump(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(_CHUNK):
            room = self.cap - len(self.data)
            self.data += chunk[:room]
            if len(chunk) > room:
                self.truncated = True
                self.flood.set()


class LocalBackend:
    """Run a command with the standard library. ``limit_overrides`` is a test hook."""

    name = "local"

    def __init__(
        self,
        platform: Platform | None = None,
        environ: Mapping[str, str] | None = None,
        limit_overrides: Mapping[str, int] | None = None,
    ) -> None:
        self._platform = platform or detect_platform()
        self._environ = dict(os.environ if environ is None else environ)
        self._overrides = dict(limit_overrides or {})

    def capabilities(self) -> Capabilities:
        return local_capabilities(self._platform)

    async def run(self, request: BackendRequest) -> BackendResult:
        started = time.monotonic()
        profile = request.profile
        caps = self.capabilities()
        gaps = expected_gaps(profile, caps)
        if profile.on_unenforced == "refuse" and gaps:
            detail = "limits not enforced here: " + ", ".join(sorted(gaps))
            return self._failed("not_started", detail, started, gaps)
        workdir = tempfile.mkdtemp(prefix="autobot-flow-")
        try:
            return await self._run_in(request, workdir, caps, gaps, started)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _failed(
        self, status: BackendStatus, detail: str, started: float, gaps: Mapping[str, str]
    ) -> BackendResult:
        return BackendResult(
            status, None, None, "", "", False, time.monotonic() - started, (), dict(gaps),
            "confirmed", False, detail,
        )  # fmt: skip

    async def _run_in(
        self,
        request: BackendRequest,
        workdir: str,
        caps: Capabilities,
        gaps: Mapping[str, str],
        started: float,
    ) -> BackendResult:
        profile = request.profile
        for name, content in request.files.items():
            (Path(workdir) / name).write_text(content, encoding="utf-8")
        env = build_env(profile, self._environ, workdir)
        program = shutil.which(request.argv[0], path=env.get("PATH", ""))
        if program is None:
            return self._failed(
                "not_started", f"program not found: {request.argv[0]}", started, gaps
            )
        command = [program, *request.argv[1:]]
        status_read = status_write = -1
        pass_fds: tuple[int, ...] = ()
        if caps.enforced - {"timeout", "output"}:
            # The launcher applies each limit and reports the truth on this pipe before exec.
            status_read, status_write = os.pipe()
            pass_fds = (status_write,)
            limits = {k: v for k, v in _limit_values(profile).items() if k in caps.enforced}
            limits.update(self._overrides)
            strict = "1" if profile.on_unenforced == "refuse" else "0"
            command = [
                sys.executable, "-I", _LAUNCHER, str(status_write), strict, json.dumps(limits),
                "--", *command,
            ]  # fmt: skip
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=workdir,
                env=env,
                stdin=asyncio.subprocess.PIPE
                if request.stdin is not None
                else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                pass_fds=pass_fds,
                **_spawn_options(),
            )
        except OSError as exc:
            self._close(status_read)
            return self._failed("not_started", f"could not start: {exc}", started, gaps)
        finally:
            self._close(status_write)
        try:
            return await self._supervise(proc, request, status_read, gaps, started)
        finally:
            self._close(status_read)

    @staticmethod
    def _close(fd: int) -> None:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)

    def _kill(self, proc: asyncio.subprocess.Process) -> None:
        if self._platform.system == "windows":
            _run_taskkill(proc.pid)
        if hasattr(os, "killpg"):  # pragma: no branch - every POSIX host has it
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        with contextlib.suppress(ProcessLookupError):
            proc.kill()

    async def _supervise(
        self,
        proc: asyncio.subprocess.Process,
        request: BackendRequest,
        status_read: int,
        gaps: Mapping[str, str],
        started: float,
    ) -> BackendResult:
        profile = request.profile
        flood = asyncio.Event()
        cap = profile.output_kb * 1024
        out, err = _Capture(cap, flood), _Capture(cap, flood)
        assert proc.stdout is not None and proc.stderr is not None
        tasks = [
            asyncio.create_task(out.pump(proc.stdout)),
            asyncio.create_task(err.pump(proc.stderr)),
        ]
        if request.stdin is not None:
            tasks.append(asyncio.create_task(self._feed(proc, request.stdin)))
        outcome: BackendStatus = "exited"
        leftover = False
        try:
            async with asyncio.timeout(profile.timeout_seconds):
                waiter = asyncio.create_task(_exited(proc))
                tripped = asyncio.create_task(flood.wait())
                try:
                    await asyncio.wait({waiter, tripped}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    tripped.cancel()
                if not waiter.done():
                    outcome = "output_limit"
                    self._kill(proc)
                    await _exited(proc)
                elif _group_alive(proc.pid):
                    leftover = True
                    self._kill(proc)
                await asyncio.wait(tasks, timeout=2)
        except TimeoutError:
            outcome = "timeout"
            self._kill(proc)
            await _exited(proc)
        except asyncio.CancelledError:
            self._kill(proc)
            await _exited(proc)
            await _confirm_gone(proc.pid)
            raise
        finally:
            for task in tasks:
                task.cancel()
        if flood.is_set():
            outcome = "output_limit"
        cleanup: Literal["confirmed", "unconfirmed"] = (
            "confirmed" if await _confirm_gone(proc.pid) else "unconfirmed"
        )
        code = proc.returncode
        applied, refused, problem = self._read_status(status_read)
        not_applied = {**gaps, **refused}
        if problem and outcome == "exited":
            return self._failed("not_started", problem, started, not_applied)
        signalled = code is not None and code < 0
        if outcome == "exited" and signalled:
            outcome = "signaled"
        return BackendResult(
            outcome,
            None if signalled else code,
            -code if signalled and code is not None else None,
            out.data.decode("utf-8", "replace"),
            err.data.decode("utf-8", "replace"),
            out.truncated or err.truncated,
            time.monotonic() - started,
            tuple(applied),
            not_applied,
            cleanup,
            leftover,
        )

    @staticmethod
    async def _feed(proc: asyncio.subprocess.Process, data: bytes) -> None:
        assert proc.stdin is not None
        with contextlib.suppress(OSError):
            proc.stdin.write(data)
            await proc.stdin.drain()
        with contextlib.suppress(OSError):
            proc.stdin.close()

    @staticmethod
    def _read_status(fd: int) -> tuple[list[str], dict[str, str], str]:
        """The launcher's report: (applied, not applied with reasons, why it never started)."""
        if fd < 0:
            return [], {}, ""
        set_blocking = getattr(os, "set_blocking", None)
        if set_blocking is not None:  # absent on Windows before 3.12; fd>=0 only on POSIX
            set_blocking(fd, False)
        chunks = b""
        with contextlib.suppress(BlockingIOError):
            while chunk := os.read(fd, 65536):
                chunks += chunk
        applied: list[str] = []
        refused: dict[str, str] = {}
        problem = ""
        seen = False
        for line in chunks.decode("utf-8", "replace").splitlines():
            seen = True
            try:
                data = json.loads(line)
            except ValueError:  # pragma: no cover - the launcher writes only valid JSON
                continue
            applied = list(data.get("applied", applied))
            refused.update(data.get("not_applied", {}))
            problem = str(data.get("abort") or data.get("exec_error") or problem)
        if not seen:
            problem = "the launcher failed before the program started"
        return applied, refused, problem
