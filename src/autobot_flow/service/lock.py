"""One service per state directory, enforced by an operating-system file lock.

The operating system drops the lock when the process dies, so there is no stale-lock cleanup.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import TracebackType
from typing import IO

__all__ = ["StateLock", "StateLockError"]

NAME = "service.lock"


class StateLockError(Exception):
    """Another service holds the lock."""


def _lock(handle: IO[bytes]) -> None:
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle: IO[bytes]) -> None:
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class StateLock:
    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / NAME
        self._handle: IO[bytes] | None = None

    def acquire(self) -> None:
        """Take the lock without waiting. Raises ``StateLockError`` if it is held."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("ab")
        try:
            _lock(handle)
        except OSError:
            handle.close()
            raise StateLockError(
                "another autobot-flow service is using this state directory"
            ) from None
        self._handle = handle

    def release(self) -> None:
        if self._handle is not None:
            try:
                _unlock(self._handle)
            finally:
                self._handle.close()
                self._handle = None

    def __enter__(self) -> StateLock:
        self.acquire()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.release()

    @staticmethod
    def held_elsewhere(state_dir: Path) -> bool:
        """True if a service holds the lock. Never creates the directory or keeps the lock."""
        if not (state_dir / NAME).is_file():
            return False
        probe = StateLock(state_dir)
        try:
            probe.acquire()
        except StateLockError:
            return True
        probe.release()
        return False
