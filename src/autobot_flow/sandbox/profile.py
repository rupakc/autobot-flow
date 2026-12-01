"""Choose the profile for a tool. The workflow file owns policy; tool code is only a hint."""

from __future__ import annotations

from dataclasses import dataclass

from autobot_flow.spec.sandbox import BUILTIN_PROFILE, SandboxConfig, SandboxProfile
from autobot_flow.spec.values import FlowError, Problem, digest

__all__ = ["ResolvedProfile", "resolve_profile"]


@dataclass(frozen=True)
class ResolvedProfile:
    """A profile with its name and a digest that changes when any setting changes."""

    name: str
    settings: SandboxProfile
    digest: str


def resolve_profile(config: SandboxConfig, tool: str, declared: str | None) -> ResolvedProfile:
    """Precedence: sandbox.tools, the tool's declaration, sandbox.default, then standard."""
    name = config.tools.get(tool) or declared or config.default or BUILTIN_PROFILE
    if name != BUILTIN_PROFILE and name not in config.profiles:
        message = f"tool {tool!r} names the sandbox profile {name!r}, which isn't defined"
        raise FlowError((Problem("E_SANDBOX", "sandbox", message),))
    settings = config.profile(name)
    return ResolvedProfile(
        name, settings, digest({"name": name, "settings": settings.model_dump(mode="json")})
    )
