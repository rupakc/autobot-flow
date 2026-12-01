"""Prepare and run one sandboxed call.

``prepare`` is pure: it renders the command, confines path arguments, resolves the profile and
checks the backend, and it starts nothing. ``run`` is the only step that spawns a process.

The default backend is a resource and accident guard, not a security boundary. Sandbox limits
compose with the authority gate and never replace it: the sandbox can refuse or limit a call, and
it never changes a tool's effect or risk.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import JsonValue

from autobot_flow.sandbox.backend import Backend, BackendRequest, BackendResult
from autobot_flow.sandbox.capabilities import expected_gaps, find_runtime
from autobot_flow.sandbox.container import ContainerBackend
from autobot_flow.sandbox.env import build_env
from autobot_flow.sandbox.errors import SandboxRefused, SandboxUncertain
from autobot_flow.sandbox.local import LocalBackend
from autobot_flow.sandbox.paths import confine
from autobot_flow.sandbox.profile import ResolvedProfile, resolve_profile
from autobot_flow.sandbox.template import CommandTemplate
from autobot_flow.spec.flow import Effect
from autobot_flow.spec.sandbox import SandboxConfig
from autobot_flow.spec.values import FlowError

__all__ = ["PreparedCall", "Sandbox", "SandboxRuntime"]

_ARGV_ITEM = 400
_ARGV_TOTAL = 1500
_FILE_TOTAL = 1000
_STREAM_KEEP = 2000
_LIMIT_FIELDS = (
    "timeout_seconds",
    "cpu_seconds",
    "memory_mb",
    "max_file_mb",
    "open_files",
    "max_processes",
    "output_kb",
)
_CAUSE = {
    "timeout": "ran past its time limit",
    "output_limit": "wrote more output than its limit allows",
    "signaled": "was ended by a signal (a limit, a crash or the system)",
}
_MAY_HAVE_CHANGED = "The command may have changed things before it stopped."


def _clip(text: str, size: int) -> str:
    return text if len(text) <= size else text[:size] + f"... [{len(text) - size} more characters]"


@dataclass(frozen=True)
class PreparedCall:
    """Everything decided before a process exists. ``record`` is filled in by ``run``."""

    tool: str
    argv: tuple[str, ...]
    files: Mapping[str, str]
    stdin: str | None
    profile: ResolvedProfile
    backend: str
    gaps: Mapping[str, str]
    success_codes: tuple[int, ...]
    no_change_codes: tuple[int, ...]
    effect: Effect
    trust: str = "trusted"
    mounts: tuple[tuple[str, str], ...] = ()
    simulated: bool = False
    record: dict[str, JsonValue] = field(default_factory=dict, compare=False)

    def summary(self) -> dict[str, JsonValue]:
        """A bounded description for approval details and the ``planned`` event."""
        argv: list[JsonValue] = []
        used = 0
        for element in self.argv:
            shown = _clip(element, _ARGV_ITEM)
            if used + len(shown) > _ARGV_TOTAL:
                argv.append("...")
                break
            used += len(shown)
            argv.append(shown)
        files: dict[str, JsonValue] = {}
        budget = _FILE_TOTAL
        for name, content in self.files.items():
            files[name] = _clip(content, max(budget, 0))
            budget -= len(content)
        settings = self.profile.settings
        limits: dict[str, JsonValue] = {name: getattr(settings, name) for name in _LIMIT_FIELDS}
        text = "\0".join(self.argv).encode("utf-8", "replace")
        return {
            "tool": self.tool,
            "argv": argv,
            "argv_digest": "sha256:" + hashlib.sha256(text).hexdigest(),
            "files": files,
            "profile": self.profile.name,
            "profile_digest": self.profile.digest,
            "backend": self.backend,
            "trust": self.trust,
            "isolation": settings.isolation,
            "network": settings.network,
            "on_unenforced": settings.on_unenforced,
            "accept_weak_isolation": settings.accept_weak_isolation,
            "limits": limits,
            "not_enforced": dict(self.gaps),
            "simulated": self.simulated,
        }


class SandboxRuntime(Protocol):
    """What the runner needs. ``Sandbox`` is the real one; ``SimulatedSandbox`` spawns nothing."""

    def prepare(
        self,
        tool: str,
        template: CommandTemplate,
        effect: Effect,
        arguments: Mapping[str, JsonValue],
    ) -> PreparedCall: ...

    async def run(self, prepared: PreparedCall) -> dict[str, JsonValue]: ...


def check_untrusted(template: CommandTemplate, profile: ResolvedProfile) -> None:
    """Model-written code on the standard-library backend needs a recorded acknowledgement."""
    settings = profile.settings
    if (
        template.trust == "untrusted"
        and settings.isolation == "none"
        and not settings.accept_weak_isolation
    ):
        raise SandboxRefused(
            "this tool runs model-written code, and the profile "
            f"{profile.name!r} has no container isolation. The standard-library sandbox is a "
            "resource and accident guard, not a security boundary. Use isolation: container, or "
            "set accept_weak_isolation: true in the profile to accept that."
        )


def profile_for(config: SandboxConfig, tool: str, template: CommandTemplate) -> ResolvedProfile:
    try:
        return resolve_profile(config, tool, template.profile)
    except FlowError as exc:
        raise SandboxRefused(exc.problems[0].message) from None


class Sandbox:
    """The real runtime. ``backends`` maps ``local`` and ``container`` to backend objects."""

    def __init__(
        self,
        config: SandboxConfig,
        root: Path,
        backends: Mapping[str, Backend] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.config = config
        self.root = root
        self._environ = dict(os.environ if environ is None else environ)
        self._backends: dict[str, Backend] = dict(
            backends if backends is not None else {"local": LocalBackend(environ=self._environ)}
        )
        self._semaphore: asyncio.Semaphore | None = None

    @classmethod
    def from_config(cls, config: SandboxConfig, root: Path) -> Sandbox:
        """The standard-library backend, plus the container backend only if a profile needs it."""
        environ = dict(os.environ)
        backends: dict[str, Backend] = {"local": LocalBackend(environ=environ)}
        if any(p.isolation == "container" for p in config.profiles.values()):
            backends["container"] = ContainerBackend(find_runtime())
        return cls(config, root, backends, environ)

    def prepare(
        self,
        tool: str,
        template: CommandTemplate,
        effect: Effect,
        arguments: Mapping[str, JsonValue],
    ) -> PreparedCall:
        profile = profile_for(self.config, tool, template)
        settings = profile.settings
        check_untrusted(template, profile)
        name = "container" if settings.isolation == "container" else "local"
        backend = self._backends.get(name)
        if backend is None:
            raise SandboxRefused(
                "this profile needs the container backend, which isn't available: "
                "install docker or podman"
            )
        caps = backend.capabilities()
        if "container" in caps.gaps:
            raise SandboxRefused(caps.gaps["container"])
        gaps = expected_gaps(settings, caps)
        if gaps and settings.on_unenforced == "refuse":
            listing = "; ".join(f"{limit}: {why}" for limit, why in sorted(gaps.items()))
            raise SandboxRefused(
                f"profile {profile.name!r} refuses to run when a limit can't be enforced "
                f"({listing}). Remove that limit or set on_unenforced: warn."
            )
        rendered = template.render(arguments)
        confined = {
            parameter: confine(raw, mode, settings, self.root)
            for parameter, (raw, mode) in rendered.paths.items()
        }
        if confined:
            rendered = template.render({**arguments, **confined})
        if name == "local":
            path = build_env(settings, self._environ, "").get("PATH", "")
            if shutil.which(rendered.argv[0], path=path) is None:
                raise SandboxRefused(f"program not found: {rendered.argv[0]}")
        mounts = _mounts(confined, rendered.paths)
        return PreparedCall(
            tool,
            rendered.argv,
            rendered.files,
            rendered.stdin,
            profile,
            name,
            gaps,
            template.success_codes,
            template.no_change_codes,
            effect,
            template.trust,
            mounts,
        )

    async def run(self, prepared: PreparedCall) -> dict[str, JsonValue]:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.config.max_parallel)
        backend = self._backends[prepared.backend]
        request = BackendRequest(
            prepared.argv,
            prepared.files,
            None if prepared.stdin is None else prepared.stdin.encode("utf-8"),
            prepared.profile.settings,
            prepared.mounts,
        )
        async with self._semaphore:
            result = await backend.run(request)
        prepared.record.update(_record(result))
        return _decide(prepared, result)


def _mounts(
    confined: Mapping[str, str], paths: Mapping[str, tuple[str, str]]
) -> tuple[tuple[str, str], ...]:
    return tuple(
        (value, "rw" if paths[parameter][1] == "write" else "ro")
        for parameter, value in confined.items()
    )


def _record(result: BackendResult) -> dict[str, JsonValue]:
    """What the ``outcome`` event stores: facts, with no output text."""
    return {
        "status": result.status,
        "exit_code": result.exit_code,
        "signal": result.signal,
        "seconds": round(result.seconds, 3),
        "stdout_bytes": len(result.stdout.encode("utf-8")),
        "stderr_bytes": len(result.stderr.encode("utf-8")),
        "truncated": result.truncated,
        "applied": list(result.applied),
        "not_applied": dict(result.not_applied),
        "leftover_killed": result.leftover_killed,
        "cleanup": result.cleanup,
        "detail": result.detail,
    }


def _uncertain(prepared: PreparedCall, result: BackendResult, cause: str) -> SandboxUncertain:
    outcome = _record(result)
    outcome["stdout"] = _clip(result.stdout, _STREAM_KEEP)
    outcome["stderr"] = _clip(result.stderr, _STREAM_KEEP)
    tail = _MAY_HAVE_CHANGED if prepared.effect == "change" else "Its output is incomplete."
    return SandboxUncertain(f"{prepared.tool} {cause}. {tail}", outcome)


def _decide(prepared: PreparedCall, result: BackendResult) -> dict[str, JsonValue]:
    """Turn a backend result into a tool result, a refusal or an uncertain outcome (spec 7.3)."""
    if result.status == "not_started":
        raise SandboxRefused(result.detail or "the command could not be started")
    if result.cleanup == "unconfirmed":
        raise _uncertain(
            prepared,
            result,
            "ended, but its process group could not be confirmed empty, so a process may still "
            "be running",
        )
    if result.status != "exited":
        raise _uncertain(prepared, result, _CAUSE[result.status])
    code = result.exit_code
    clean = code in prepared.success_codes or code in prepared.no_change_codes
    if not clean and prepared.effect == "change":
        raise _uncertain(prepared, result, f"exited with code {code}")
    return {
        "exit_code": code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "truncated": result.truncated,
    }
