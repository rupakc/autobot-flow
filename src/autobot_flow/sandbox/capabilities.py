"""Which limits this machine can enforce. Nothing here starts a process."""

from __future__ import annotations

import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from autobot_flow.spec.sandbox import SandboxProfile

__all__ = [
    "LIMITS",
    "RUNTIME_HINT",
    "Capabilities",
    "Platform",
    "detect_platform",
    "expected_gaps",
    "find_runtime",
    "local_capabilities",
]

LIMITS: Final = ("timeout", "output", "cpu", "memory", "file_size", "open_files", "processes")
_RLIMITS: Final = ("cpu", "memory", "file_size", "open_files", "processes")
_FIELDS: Final[Mapping[str, str]] = {
    "cpu": "cpu_seconds",
    "memory": "memory_mb",
    "file_size": "max_file_mb",
    "open_files": "open_files",
    "processes": "max_processes",
}
_NO_RESOURCE = "not enforced: this system has no resource module for per-process limits"
_NO_MEMORY = "not enforced: this operating system does not apply address-space limits"


RUNTIME_HINT: Final = (
    "container backend not found: install docker or podman (autobot-flow never installs one)"
)


def find_runtime(names: Sequence[str] = ("docker", "podman")) -> str | None:
    """The first container runtime on PATH. A file lookup only; nothing is started."""
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


@dataclass(frozen=True)
class Platform:
    """``system`` is linux, darwin, windows or other."""

    system: str
    has_resource: bool


@dataclass(frozen=True)
class Capabilities:
    """``gaps`` maps a limit to the plain-language reason it is not enforced."""

    backend: str
    enforced: frozenset[str]
    gaps: Mapping[str, str]


def detect_platform() -> Platform:
    """Read ``sys.platform`` and try to import ``resource``. Spawns nothing."""
    name = sys.platform
    system = (
        "linux"
        if name.startswith("linux")
        else "darwin"
        if name == "darwin"
        else "windows"
        if name in ("win32", "cygwin")
        else "other"
    )
    try:
        import resource  # noqa: F401
    except ImportError:
        return Platform(system, False)
    return Platform(system, True)


def local_capabilities(platform: Platform) -> Capabilities:
    """What the standard-library backend can enforce on ``platform``."""
    gaps: dict[str, str] = {}
    if not platform.has_resource:
        gaps = dict.fromkeys(_RLIMITS, _NO_RESOURCE)
    elif platform.system != "linux":
        gaps = {"memory": _NO_MEMORY}
    return Capabilities("local", frozenset(LIMITS) - set(gaps), gaps)


def expected_gaps(profile: SandboxProfile, caps: Capabilities) -> dict[str, str]:
    """The gaps that matter for this profile: only limits it actually asks for."""
    return {
        limit: caps.gaps[limit]
        for limit, name in _FIELDS.items()
        if limit in caps.gaps and getattr(profile, name) is not None
    }
