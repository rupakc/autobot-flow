"""Shared helpers for the backend tests."""

from __future__ import annotations

import asyncio
import functools
import os
import sys
from collections.abc import Callable, Coroutine
from typing import Any

from autobot_flow.sandbox.backend import BackendRequest
from autobot_flow.spec.sandbox import SandboxProfile

PY = sys.executable


def req(*argv: str, stdin: bytes | None = None, **profile: Any) -> BackendRequest:
    profile.setdefault("on_unenforced", "warn")  # most tests run on any system
    return BackendRequest(tuple(argv), {}, stdin, SandboxProfile(**profile))


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sync(function: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    """Run an async test with ``asyncio.run`` (this project has no async pytest plugin)."""

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        asyncio.run(function(*args, **kwargs))

    return wrapper
