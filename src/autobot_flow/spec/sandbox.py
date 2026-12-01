"""Sandbox settings for command tools and code tools. Models only.

The default sandbox is a resource and accident guard, not a security boundary. These settings
choose limits; they never grant permission. See ``docs/wiki/Sandbox.md``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final, Literal

from pydantic import Field, model_validator

from autobot_flow.spec.values import FrozenModel, flow_coded_error

__all__ = [
    "BUILTIN_PROFILE",
    "CEILINGS",
    "SECRET_NAME",
    "SandboxConfig",
    "SandboxProfile",
]

BUILTIN_PROFILE: Final = "standard"
CEILINGS: Final[Mapping[str, int]] = {
    "timeout_seconds": 3600,
    "cpu_seconds": 3600,
    "memory_mb": 65536,
    "max_file_mb": 10240,
    "open_files": 65536,
    "max_processes": 32768,
    "output_kb": 10240,
}
SECRET_NAME: Final = re.compile(r"(?i)(key|token|secret|password|credential|auth)")
_PROFILE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _error(reason: str, *path: str) -> Exception:
    return flow_coded_error("E_SANDBOX", reason, *path)


def _default_env() -> list[str]:
    return ["PATH", "LANG", "LC_ALL", "TZ"]


class SandboxProfile(FrozenModel):
    """Limits for one kind of command. ``None`` removes a soft limit; time and output stay.

    ``on_unenforced`` defaults to ``refuse``: a call is stopped before it starts if this system
    can't apply a limit the profile asks for. Set ``warn`` to run anyway; the gap is then
    recorded on every call.
    """

    timeout_seconds: int = Field(default=60, ge=1, le=CEILINGS["timeout_seconds"])
    cpu_seconds: int | None = Field(default=30, ge=1, le=CEILINGS["cpu_seconds"])
    memory_mb: int | None = Field(default=512, ge=1, le=CEILINGS["memory_mb"])
    max_file_mb: int | None = Field(default=50, ge=1, le=CEILINGS["max_file_mb"])
    open_files: int | None = Field(default=256, ge=1, le=CEILINGS["open_files"])
    max_processes: int | None = Field(default=None, ge=1, le=CEILINGS["max_processes"])
    output_kb: int = Field(default=256, ge=1, le=CEILINGS["output_kb"])
    env_allow: list[str] = Field(default_factory=_default_env)
    read_roots: list[str] = Field(default_factory=list)
    write_roots: list[str] = Field(default_factory=list)
    network: Literal["allow", "block"] = "allow"
    isolation: Literal["none", "container"] = "none"
    container_image: str | None = None
    on_unenforced: Literal["warn", "refuse"] = "refuse"
    accept_weak_isolation: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> SandboxProfile:
        for name in self.env_allow:
            if not _ENV_NAME.fullmatch(name):
                raise _error("must hold environment variable names", "env_allow")
            if SECRET_NAME.search(name):
                raise _error("names that look like secrets are never passed on", "env_allow")
        for field_name, roots in (
            ("read_roots", self.read_roots),
            ("write_roots", self.write_roots),
        ):
            if any(not root.strip() or "\0" in root for root in roots):
                raise _error("must hold non-empty folder names", field_name)
        if self.network == "block" and self.isolation != "container":
            raise _error("block needs isolation: container", "network")
        if self.isolation == "container" and not (self.container_image or "").strip():
            raise _error("isolation: container needs container_image", "container_image")
        return self


class SandboxConfig(FrozenModel):
    """The ``sandbox:`` section: named profiles, a default and per-tool choices."""

    default: str | None = None
    profiles: dict[str, SandboxProfile] = Field(default_factory=dict)
    tools: dict[str, str] = Field(default_factory=dict)
    max_parallel: int = Field(default=4, ge=1, le=64)

    @model_validator(mode="after")
    def _names(self) -> SandboxConfig:
        for name in self.profiles:
            if name == BUILTIN_PROFILE or not _PROFILE_NAME.fullmatch(name):
                raise _error(
                    "profile names start with a letter and are not 'standard'", "profiles", "<key>"
                )
        known = {BUILTIN_PROFILE, *self.profiles}
        if self.default is not None and self.default not in known:
            raise _error("names a profile that doesn't exist", "default")
        if any(name not in known for name in self.tools.values()):
            raise _error("names a profile that doesn't exist", "tools", "<key>")
        return self

    def profile(self, name: str) -> SandboxProfile:
        """A profile by name. ``standard`` always resolves and cannot be redefined."""
        if name == BUILTIN_PROFILE:
            return SandboxProfile()
        return self.profiles[name]
