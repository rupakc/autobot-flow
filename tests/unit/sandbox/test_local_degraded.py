"""The backend where the system has no ``resource`` module. Platforms are injected, so these
run on every OS, but they start real child processes."""

from __future__ import annotations

import pytest
from sbhelpers import PY, req, sync

from autobot_flow.sandbox import local
from autobot_flow.sandbox.capabilities import Platform
from autobot_flow.sandbox.local import LocalBackend


@sync
async def test_without_resource_the_program_still_runs_and_gaps_are_listed() -> None:
    backend = LocalBackend(platform=Platform("other", False))
    r = await backend.run(req(PY, "-c", "print('ok')"))
    assert r.stdout.replace("\r\n", "\n") == "ok\n" and r.applied == ()
    assert set(r.not_applied) == {"cpu", "memory", "file_size", "open_files"}
    assert all("not enforced" in reason for reason in r.not_applied.values())


@sync
async def test_timeout_and_output_cap_still_work_without_resource() -> None:
    backend = LocalBackend(platform=Platform("other", False))
    slow = await backend.run(req(PY, "-c", "import time;time.sleep(30)", timeout_seconds=1))
    assert slow.status == "timeout"
    flood = "import sys\nwhile True: sys.stdout.write('x'*65536)"
    assert (await backend.run(req(PY, "-c", flood, output_kb=64))).status == "output_limit"


@sync
async def test_windows_kill_uses_taskkill_on_the_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(local, "_run_taskkill", calls.append)
    backend = LocalBackend(platform=Platform("windows", False))
    r = await backend.run(req(PY, "-c", "import time;time.sleep(30)", timeout_seconds=1))
    assert r.status == "timeout" and len(calls) == 1


@sync
async def test_strict_profiles_refuse_before_starting_when_a_limit_cannot_be_applied() -> None:
    backend = LocalBackend(platform=Platform("windows", False))
    r = await backend.run(req(PY, "-c", "print('ran')", on_unenforced="refuse"))
    assert r.status == "not_started" and "memory" in r.detail and r.stdout == ""
    assert "cpu" in r.not_applied


def test_capabilities_come_from_the_injected_platform() -> None:
    caps = LocalBackend(platform=Platform("windows", False)).capabilities()
    assert caps.enforced == {"timeout", "output"}


def test_an_empty_status_pipe_means_the_launcher_never_reported() -> None:
    import os

    read, write = os.pipe()
    os.close(write)
    try:
        applied, refused, problem = LocalBackend._read_status(read)
    finally:
        os.close(read)
    assert (applied, refused) == ([], {}) and "before the program started" in problem


@sync
async def test_a_process_group_that_will_not_go_away_is_reported_unconfirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(local, "_group_alive", lambda pgid: True)
    monkeypatch.setattr(local, "_CONFIRM_SECONDS", 0.05)
    backend = LocalBackend(platform=Platform("other", False))
    r = await backend.run(req(PY, "-c", "print(1)"))
    assert r.cleanup == "unconfirmed" and r.stdout.replace("\r\n", "\n") == "1\n"
