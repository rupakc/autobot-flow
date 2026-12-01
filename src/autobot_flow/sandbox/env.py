"""The child process environment: an allowlist, never a copy of the parent's."""

from __future__ import annotations

from collections.abc import Mapping

from autobot_flow.spec.sandbox import SECRET_NAME, SandboxProfile

__all__ = ["build_env"]


def build_env(profile: SandboxProfile, parent: Mapping[str, str], workdir: str) -> dict[str, str]:
    """Pass on only ``env_allow`` names, then fix home and temp folders to ``workdir``.

    Names that look like secrets are dropped even if they reach this function. That is a
    heuristic guard against mistakes, not a promise.
    """
    env = {
        name: parent[name]
        for name in profile.env_allow
        if name in parent and not SECRET_NAME.search(name)
    }
    for name in ("HOME", "TMPDIR", "TEMP", "TMP"):
        env[name] = workdir
    env["PYTHONNOUSERSITE"] = "1"
    return env
