from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NoReturn

import pytest
from sbhelpers import sync

from autobot_flow.sandbox.backend import BackendRequest, BackendResult
from autobot_flow.sandbox.capabilities import Capabilities, Platform, local_capabilities
from autobot_flow.sandbox.errors import SandboxRefused, SandboxUncertain
from autobot_flow.sandbox.runtime import PreparedCall, Sandbox
from autobot_flow.sandbox.template import CommandTemplate
from autobot_flow.spec.sandbox import SandboxConfig, SandboxProfile

ROOT = Path(".")
PY = sys.executable
TPL = CommandTemplate(argv=(PY, "-c", "print('{a}')"))
UNTRUSTED = CommandTemplate(
    argv=(PY, "-I", "main.py"), files={"main.py": "{code}"}, trust="untrusted"
)
# These tests run on every system, so they do not depend on this machine's own gaps.
WARN = SandboxProfile(on_unenforced="warn")


def exited(
    code: int = 0, *, status: str = "exited", cleanup: str = "confirmed", **kw: Any
) -> BackendResult:
    base: dict[str, Any] = {
        "status": status,
        "exit_code": code,
        "signal": None,
        "stdout": "ok",
        "stderr": "",
        "truncated": False,
        "seconds": 0.1,
        "applied": ("cpu",),
        "not_applied": {},
        "cleanup": cleanup,
        "leftover_killed": False,
    }
    return BackendResult(**{**base, **kw})


class FakeBackend:
    name = "local"

    def __init__(self, *results: BackendResult, gaps: Mapping[str, str] | None = None) -> None:
        self.results = list(results) or [exited()]
        self.requests: list[BackendRequest] = []
        self._gaps = dict(gaps or {})

    def capabilities(self) -> Capabilities:
        return Capabilities("fake", frozenset(), self._gaps)

    async def run(self, request: BackendRequest) -> BackendResult:
        self.requests.append(request)
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


def make(fake: Any, **cfg: Any) -> Sandbox:
    cfg.setdefault("profiles", {"w": WARN})
    cfg.setdefault("default", "w")
    return Sandbox(
        SandboxConfig(**cfg), ROOT, backends={"local": fake}, environ={"PATH": "/usr/bin"}
    )


def prep(
    effect: str = "read", *, success: tuple[int, ...] = (0,), no_change: tuple[int, ...] = ()
) -> PreparedCall:
    template = CommandTemplate(argv=TPL.argv, success_codes=success, no_change_codes=no_change)
    return make(FakeBackend()).prepare("t", template, effect, {"a": "x"})  # type: ignore[arg-type]


def _boom(*_a: Any, **_k: Any) -> NoReturn:
    raise AssertionError("prepare must not start anything")


@sync
async def test_a_success_code_returns_the_result_dict() -> None:
    fake = FakeBackend(exited())
    out = await make(fake).run(prep(effect="read"))
    assert out == {"exit_code": 0, "stdout": "ok", "stderr": "", "truncated": False}


@sync
async def test_the_record_is_filled_for_the_outcome_event() -> None:
    prepared = prep()
    await make(FakeBackend()).run(prepared)
    assert prepared.record["status"] == "exited" and prepared.record["applied"] == ["cpu"]
    assert "stdout" not in prepared.record and prepared.record["stdout_bytes"] == 2


@pytest.mark.parametrize("status", ["timeout", "signaled", "output_limit"])
@sync
async def test_every_limit_kill_is_uncertain_for_a_change_and_names_the_limit(status: str) -> None:
    fake = FakeBackend(exited(None, status=status, signal=9))  # type: ignore[arg-type]
    with pytest.raises(SandboxUncertain) as e:
        await make(fake).run(prep(effect="change"))
    assert e.value.outcome["status"] == status and "may have" in str(e.value)
    assert e.value.outcome["stdout"] == "ok"


@sync
async def test_a_limit_kill_is_uncertain_for_a_read_too_without_the_change_wording() -> None:
    with pytest.raises(SandboxUncertain) as e:
        await make(FakeBackend(exited(None, status="timeout"))).run(prep(effect="read"))
    assert "may have changed" not in str(e.value) and "incomplete" in str(e.value)


@sync
async def test_a_nonzero_exit_depends_on_effect_and_declared_codes() -> None:
    fake = FakeBackend(exited(2))
    sb = make(fake)
    with pytest.raises(SandboxUncertain, match="code 2"):
        await sb.run(prep(effect="change"))
    assert (await sb.run(prep(effect="change", no_change=(2,))))["exit_code"] == 2
    assert (await sb.run(prep(effect="read")))["exit_code"] == 2
    assert (await sb.run(prep(effect="change", success=(0, 2))))["exit_code"] == 2


@sync
async def test_not_started_is_a_refusal_not_uncertain() -> None:
    fake = FakeBackend(exited(None, status="not_started", detail="no such thing"))
    with pytest.raises(SandboxRefused, match="no such thing"):
        await make(fake).run(prep())
    empty = FakeBackend(exited(None, status="not_started"))
    with pytest.raises(SandboxRefused, match="could not be started"):
        await make(empty).run(prep())


@sync
async def test_unconfirmed_cleanup_is_uncertain_even_after_a_clean_exit() -> None:
    fake = FakeBackend(exited(0, cleanup="unconfirmed"))
    with pytest.raises(SandboxUncertain, match="may still be running"):
        await make(fake).run(prep(effect="read"))


@sync
async def test_the_backend_is_called_exactly_once_after_a_timeout() -> None:
    fake = FakeBackend(exited(None, status="timeout"))
    with pytest.raises(SandboxUncertain):
        await make(fake).run(prep())
    assert len(fake.requests) == 1


@sync
async def test_stdin_and_files_reach_the_backend() -> None:
    template = CommandTemplate(argv=(PY, "main.py"), files={"main.py": "{code}"}, stdin="text")
    fake = FakeBackend()
    sb = make(fake)
    await sb.run(sb.prepare("t", template, "read", {"code": "pass", "text": "in"}))
    assert fake.requests[0].files == {"main.py": "pass"} and fake.requests[0].stdin == b"in"


def test_prepare_has_no_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "Popen", _boom)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _boom)
    prepared = make(FakeBackend()).prepare("t", TPL, "read", {"a": "ok"})
    assert prepared.argv[-1] == "print('ok')" and prepared.backend == "local"


def test_the_program_must_exist_on_the_scrubbed_path() -> None:
    template = CommandTemplate(argv=("definitely-not-a-program", "{a}"))
    with pytest.raises(SandboxRefused, match="not found"):
        make(FakeBackend()).prepare("t", template, "read", {"a": "x"})
    no_path = Sandbox(
        SandboxConfig(profiles={"w": WARN}, default="w"),
        ROOT,
        backends={"local": FakeBackend()},
        environ={},
    )
    with pytest.raises(SandboxRefused, match="not found"):
        no_path.prepare("t", CommandTemplate(argv=("sh",)), "read", {})


def test_untrusted_code_needs_acknowledgement_and_it_is_in_the_summary() -> None:
    with pytest.raises(SandboxRefused, match="accept_weak_isolation"):
        make(FakeBackend()).prepare("t", UNTRUSTED, "change", {"code": "x"})
    profiles = {"p": SandboxProfile(accept_weak_isolation=True, on_unenforced="warn")}
    ok = make(FakeBackend(), profiles=profiles, default="p")
    summary = ok.prepare("t", UNTRUSTED, "change", {"code": "x"}).summary()
    assert summary["accept_weak_isolation"] is True and summary["trust"] == "untrusted"
    assert summary["files"] == {"main.py": "x"}


def test_container_profile_without_a_backend_refuses_with_the_install_hint() -> None:
    profiles = {"c": SandboxProfile(isolation="container", container_image="img:1")}
    sb = make(FakeBackend(), profiles=profiles, default="c")
    with pytest.raises(SandboxRefused, match="docker or podman"):
        sb.prepare("t", TPL, "read", {"a": "x"})


def test_a_container_backend_that_reports_no_runtime_refuses_with_its_own_reason() -> None:
    class NoRuntime(FakeBackend):
        name = "container"

        def capabilities(self) -> Capabilities:
            return Capabilities("container", frozenset(), {"container": "install docker or podman"})

    profiles = {"c": SandboxProfile(isolation="container", container_image="img:1")}
    sb = Sandbox(
        SandboxConfig(profiles=profiles, default="c"), ROOT, backends={"container": NoRuntime()}
    )
    with pytest.raises(SandboxRefused, match="install docker or podman"):
        sb.prepare("t", TPL, "read", {"a": "x"})


def test_refuse_mode_with_expected_gaps_refuses_in_prepare() -> None:
    sandbox = make(
        FakeBackend(gaps={"memory": "not enforced here"}),
        profiles={"s": SandboxProfile(on_unenforced="refuse")},
        default="s",
    )
    with pytest.raises(SandboxRefused, match="memory"):
        sandbox.prepare("t", TPL, "read", {"a": "x"})


def test_warn_mode_with_gaps_prepares_and_lists_them() -> None:
    sandbox = make(FakeBackend(gaps={"memory": "not enforced here"}))
    assert sandbox.prepare("t", TPL, "read", {"a": "x"}).gaps == {"memory": "not enforced here"}


def test_an_unknown_profile_is_a_refusal_at_run_time() -> None:
    template = CommandTemplate(argv=TPL.argv, profile="ghost")
    with pytest.raises(SandboxRefused, match="ghost"):
        make(FakeBackend()).prepare("t", template, "read", {"a": "x"})


def test_path_arguments_are_confined_and_rendered_as_absolute_paths(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    profile = SandboxProfile(read_roots=["src"], write_roots=["out"], on_unenforced="warn")
    sb = Sandbox(
        SandboxConfig(profiles={"p": profile}, default="p"),
        tmp_path,
        backends={"local": FakeBackend()},
        environ={"PATH": "/usr/bin"},
    )
    template = CommandTemplate(argv=(PY, "{src}", "{dest}"), paths={"src": "read", "dest": "write"})
    prepared = sb.prepare("t", template, "read", {"src": "src/a.py", "dest": "out/b.txt"})
    assert prepared.argv[1] == str((tmp_path / "src" / "a.py").resolve())
    assert prepared.mounts == (
        (prepared.argv[1], "ro"),
        (prepared.argv[2], "rw"),
    )
    with pytest.raises(SandboxRefused, match="outside"):
        sb.prepare("t", template, "read", {"src": "../x", "dest": "out/b"})


def test_the_summary_is_bounded_and_has_no_environment_values() -> None:
    sb = make(FakeBackend())
    template = CommandTemplate(argv=(PY, "{a}", "{a}", "{a}", "{a}"), files={"f": "{a}"})
    s = sb.prepare("t", template, "read", {"a": "x" * 50_000}).summary()
    assert len(json.dumps(s)) < 4_000 and "PATH=" not in json.dumps(s)
    assert s["argv"][-1] == "..."  # type: ignore[index]


@sync
async def test_max_parallel_limits_concurrent_backend_runs() -> None:
    class Blocking(FakeBackend):
        def __init__(self) -> None:
            super().__init__()
            self.inside = self.peak = 0
            self.release = asyncio.Event()

        async def run(self, request: BackendRequest) -> BackendResult:
            self.inside += 1
            self.peak = max(self.peak, self.inside)
            await self.release.wait()
            self.inside -= 1
            return exited()

    fake = Blocking()
    sandbox = make(fake, max_parallel=2)
    prepared = prep()
    tasks = [asyncio.create_task(sandbox.run(prepared)) for _ in range(5)]
    await asyncio.sleep(0.05)
    assert fake.inside == 2 and fake.peak == 2
    fake.release.set()
    await asyncio.gather(*tasks)
    assert fake.peak == 2


def test_from_config_builds_the_standard_library_backend() -> None:
    sandbox = Sandbox.from_config(SandboxConfig(), ROOT)
    assert local_capabilities(Platform("linux", True)).backend == "local"
    assert sandbox.prepare  # constructed without starting anything
