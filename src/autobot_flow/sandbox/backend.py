"""The small interface every backend implements: how one process gets started under limits."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from autobot_flow.sandbox.capabilities import Capabilities
from autobot_flow.spec.sandbox import SandboxProfile

__all__ = ["Backend", "BackendRequest", "BackendResult", "BackendStatus"]

BackendStatus = Literal["exited", "timeout", "signaled", "output_limit", "not_started"]


@dataclass(frozen=True)
class BackendRequest:
    """One command to run. ``mounts`` are ``(path, "ro" | "rw")`` pairs and are container only."""

    argv: tuple[str, ...]
    files: Mapping[str, str]
    stdin: bytes | None
    profile: SandboxProfile
    mounts: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class BackendResult:
    """What happened. ``applied`` and ``not_applied`` come from the launcher, not from a table."""

    status: BackendStatus
    exit_code: int | None
    signal: int | None
    stdout: str
    stderr: str
    truncated: bool
    seconds: float
    applied: tuple[str, ...]
    not_applied: Mapping[str, str]
    cleanup: Literal["confirmed", "unconfirmed"]
    leftover_killed: bool
    detail: str = ""


class Backend(Protocol):
    name: str

    def capabilities(self) -> Capabilities: ...

    async def run(self, request: BackendRequest) -> BackendResult: ...
