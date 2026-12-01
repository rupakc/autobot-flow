from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from sbhelpers import PY, alive, req, sync

from autobot_flow.sandbox.local import LocalBackend

pytestmark = pytest.mark.posix_only(reason="process groups and rlimits are POSIX features")


@sync
async def test_a_clean_run_returns_output_and_applied_limits() -> None:
    r = await LocalBackend().run(req(PY, "-c", "print('ok')"))
    assert (r.status, r.exit_code, r.stdout) == ("exited", 0, "ok\n")
    assert "cpu" in r.applied and r.cleanup == "confirmed" and not r.leftover_killed


@sync
async def test_the_working_directory_is_new_private_and_removed() -> None:
    code = "import os,stat;print(os.getcwd(), oct(stat.S_IMODE(os.stat('.').st_mode)))"
    r = await LocalBackend().run(req(PY, "-c", code))
    path, mode = r.stdout.split()
    assert mode == "0o700" and not os.path.exists(path)


@sync
async def test_files_are_written_into_the_working_directory_and_stdin_is_passed() -> None:
    request = req(PY, "main.py", stdin=b"from stdin")
    request = type(request)(
        request.argv, {"main.py": "import sys;print(sys.stdin.read())"}, b"hi", request.profile
    )
    r = await LocalBackend().run(request)
    assert r.stdout == "hi\n"


@sync
async def test_the_environment_has_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_KEY", "sk-test-FAKE")
    r = await LocalBackend().run(req(PY, "-c", "import os;print('API_KEY' in os.environ)"))
    assert r.stdout == "False\n"


def _grandchild_code() -> str:
    return (
        "import subprocess,sys,time;"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        "print(p.pid,flush=True);time.sleep(60)"
    )


@sync
async def test_timeout_kills_the_whole_group_including_grandchildren() -> None:
    r = await LocalBackend().run(req(PY, "-c", _grandchild_code(), timeout_seconds=1))
    assert r.status == "timeout" and r.cleanup == "confirmed"
    assert not alive(int(r.stdout.split()[0]))


@sync
async def test_a_child_that_ignores_sigterm_is_still_killed() -> None:
    code = "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)"
    r = await LocalBackend().run(req(PY, "-c", code, timeout_seconds=1))
    assert r.status == "timeout"


@sync
async def test_an_output_flood_stops_and_kills() -> None:
    code = "import sys\nwhile True: sys.stdout.write('x'*65536)"
    r = await LocalBackend().run(req(PY, "-c", code, output_kb=64))
    assert r.status == "output_limit" and r.truncated and len(r.stdout) <= 64 * 1024


@sync
async def test_a_stderr_flood_also_stops() -> None:
    code = "import sys\nwhile True: sys.stderr.write('x'*65536)"
    r = await LocalBackend().run(req(PY, "-c", code, output_kb=64))
    assert r.status == "output_limit" and len(r.stderr) <= 64 * 1024


@sync
async def test_a_nonzero_exit_is_exited_not_signaled() -> None:
    r = await LocalBackend().run(req(PY, "-c", "raise SystemExit(3)"))
    assert (r.status, r.exit_code, r.signal) == ("exited", 3, None)


@sync
async def test_a_signal_death_is_reported_with_the_signal() -> None:
    r = await LocalBackend().run(
        req(PY, "-c", "import os,signal;os.kill(os.getpid(),signal.SIGSEGV)")
    )
    assert r.status == "signaled" and r.signal == signal.SIGSEGV and r.exit_code is None


@sync
async def test_cpu_limit_kills_a_spinning_process() -> None:
    r = await LocalBackend().run(
        req(PY, "-c", "while True: pass", cpu_seconds=1, timeout_seconds=20)
    )
    assert r.status == "signaled" and r.signal in (signal.SIGXCPU, signal.SIGKILL)


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="address-space limits are applied only on Linux"
)
@sync
async def test_memory_limit_stops_a_big_allocation() -> None:
    r = await LocalBackend().run(req(PY, "-c", "x = bytearray(2 * 1024**3)", memory_mb=256))
    assert r.exit_code not in (0, None) and "memory" in r.applied


@sync
async def test_memory_is_reported_not_enforced_on_a_system_that_cannot_apply_it() -> None:
    from autobot_flow.sandbox.capabilities import Platform

    backend = LocalBackend(platform=Platform("darwin", True))
    r = await backend.run(req(PY, "-c", "print(1)", memory_mb=256))
    assert "memory" in r.not_applied and "memory" not in r.applied and r.stdout == "1\n"


@sync
async def test_file_size_limit_stops_a_large_write() -> None:
    code = "open('big','wb').write(b'x'*(5*1024*1024))"
    r = await LocalBackend().run(req(PY, "-c", code, max_file_mb=1))
    assert (r.status == "signaled" and r.signal == signal.SIGXFSZ) or r.exit_code not in (0, None)


@sync
async def test_background_process_left_after_a_clean_exit_is_killed_and_flagged() -> None:
    code = (
        "import subprocess,sys;"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);print(p.pid)"
    )
    r = await LocalBackend().run(req(PY, "-c", code))
    assert r.status == "exited" and r.leftover_killed and not alive(int(r.stdout))


@sync
async def test_missing_program_is_not_started() -> None:
    r = await LocalBackend().run(req("definitely-not-a-program"))
    assert r.status == "not_started" and "not found" in r.detail


@sync
async def test_refuse_mode_means_not_started_when_a_limit_cannot_apply() -> None:
    backend = LocalBackend(limit_overrides={"open_files": 2**70})
    r = await backend.run(req(PY, "-c", "print('ran')", on_unenforced="refuse", memory_mb=None))
    assert r.status == "not_started" and r.stdout == "" and "open_files" in r.detail


@sync
async def test_warn_mode_runs_and_lists_the_limit_that_did_not_apply() -> None:
    backend = LocalBackend(limit_overrides={"open_files": 2**70})
    r = await backend.run(req(PY, "-c", "print('ran')"))
    assert r.stdout == "ran\n" and "open_files" in r.not_applied and "open_files" not in r.applied


@sync
async def test_a_program_that_cannot_be_executed_is_not_started(tmp_path: Path) -> None:
    script = tmp_path / "plain.txt"
    script.write_text("x")
    script.chmod(0o755)
    r = await LocalBackend().run(req(str(script)))
    assert r.status == "not_started" and "exec" in r.detail.lower()


@sync
async def test_a_spawn_failure_is_not_started(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*_a: object, **_k: object) -> None:
        raise OSError("no processes left")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)
    r = await LocalBackend().run(req(PY, "-c", "print(1)"))
    assert r.status == "not_started" and "no processes left" in r.detail


@sync
async def test_cancelling_the_task_kills_the_group() -> None:
    marker = "61.4217"  # a sleep length no other process uses, so the search below is exact
    code = (
        "import subprocess,sys,time;"
        f"subprocess.Popen([sys.executable,'-c','import time;time.sleep({marker})']);"
        f"time.sleep({marker})"
    )
    task = asyncio.create_task(LocalBackend().run(req(PY, "-c", code, timeout_seconds=30)))
    await asyncio.sleep(1.0)
    found = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True, check=False)
    assert found.stdout.split()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)
    found = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True, check=False)
    assert found.stdout.strip() == ""


@sync
async def test_a_stdin_the_program_never_reads_does_not_hang_the_run() -> None:
    r = await LocalBackend().run(
        req(PY, "-c", "print('done')", stdin=b"x" * 1_000_000, timeout_seconds=10)
    )
    assert r.status == "exited" and r.stdout == "done\n"
