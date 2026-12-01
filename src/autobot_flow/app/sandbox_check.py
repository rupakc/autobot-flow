"""Static sandbox checks and the machine report. Nothing here starts a process.

The standard-library sandbox is a resource and accident guard, not a security boundary. Limits
this machine can't enforce are listed here as not enforced.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import JsonValue

from autobot_flow.actions.tools import Tool
from autobot_flow.sandbox.capabilities import (
    LIMITS,
    RUNTIME_HINT,
    Platform,
    detect_platform,
    expected_gaps,
    find_runtime,
    local_capabilities,
)
from autobot_flow.sandbox.profile import resolve_profile
from autobot_flow.spec.sandbox import SandboxConfig
from autobot_flow.spec.values import FlowError, Problem

__all__ = ["SandboxReport", "check_sandbox", "sandbox_report"]


@dataclass(frozen=True)
class SandboxReport:
    """``backends`` describes this machine; ``tools`` has one entry per command tool."""

    backends: dict[str, dict[str, JsonValue]] = field(default_factory=dict)
    tools: list[dict[str, JsonValue]] = field(default_factory=list)


def check_sandbox(config: SandboxConfig, tools: Mapping[str, Tool]) -> None:
    """Raise ``FlowError`` (E_SANDBOX) for settings that can never work. Static only.

    Whether Docker or Podman exists is runtime information, so a machine without one can still
    check and simulate a workflow that has a container profile.
    """
    problems: list[Problem] = []

    def bad(path: str, message: str) -> None:
        problems.append(Problem("E_SANDBOX", path, message))

    for name in sorted(config.tools):
        if name not in tools:
            bad(f"sandbox.tools.{name}", "there is no tool with this name")
        elif tools[name].command is None:
            bad(f"sandbox.tools.{name}", "this tool is not a command tool, so it isn't sandboxed")
    local = local_capabilities(detect_platform())
    for name, tool in sorted(tools.items()):
        template = tool.command
        if template is None:
            continue
        try:
            profile = resolve_profile(config, name, template.profile)
        except FlowError as exc:
            problems.extend(exc.problems)
            continue
        settings = profile.settings
        if (
            template.trust == "untrusted"
            and settings.isolation == "none"
            and not settings.accept_weak_isolation
        ):
            bad(
                f"tools.{name}",
                f"runs model-written code, and profile {profile.name!r} has no container "
                "isolation: use isolation: container, or set accept_weak_isolation: true "
                "(the standard-library sandbox is a resource and accident guard, not a "
                "security boundary)",
            )
        gaps = expected_gaps(settings, local) if settings.isolation == "none" else {}
        if gaps and settings.on_unenforced == "refuse":
            listing = ", ".join(sorted(gaps))
            bad(
                f"tools.{name}",
                f"profile {profile.name!r} refuses to run when a limit can't be enforced, and "
                f"this system can't enforce: {listing}. Set those limits to null, or set "
                "on_unenforced: warn",
            )
    if problems:
        raise FlowError(problems)


def sandbox_report(
    config: SandboxConfig,
    tools: Mapping[str, Tool],
    root: Path,
    platform: Platform | None = None,
) -> SandboxReport:
    """What each backend can do here, and what each command tool would get."""
    here = platform or detect_platform()
    caps = local_capabilities(here)
    runtime = find_runtime()
    backends: dict[str, dict[str, JsonValue]] = {
        "local": {
            "available": True,
            "enforced": [limit for limit in LIMITS if limit in caps.enforced],
            "not_enforced": dict(caps.gaps),
        },
        "container": {
            "available": runtime is not None,
            "runtime": runtime,
            "note": None if runtime else RUNTIME_HINT,
        },
    }
    entries: list[dict[str, JsonValue]] = []
    for name, tool in sorted(tools.items()):
        if tool.command is None:
            continue
        profile = resolve_profile(config, name, tool.command.profile)
        container = profile.settings.isolation == "container"
        gaps: dict[str, str]
        if container:
            gaps = {} if runtime else {"container": RUNTIME_HINT}
        else:
            gaps = expected_gaps(profile.settings, caps)
        entries.append(
            {
                "tool": name,
                "profile": profile.name,
                "backend": "container" if container else "local",
                "effect": tool.effect,
                "trust": tool.command.trust,
                "not_enforced": dict(gaps),
            }
        )
    return SandboxReport(backends, entries)
