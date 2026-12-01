"""Apply resource limits, report what was applied, then exec the program.

Run as a script, never imported: ``python -I _launcher.py <status_fd> <strict> <limits> -- prog``.
It uses only the standard library. This is part of a resource and accident guard, not a
security boundary.

The status pipe gets one JSON line before ``exec``: ``{"applied": [...], "not_applied": {...}}``.
With ``strict`` set and any limit not applied it writes ``{"abort": ...}`` and exits 70. If
``exec`` fails it writes ``{"exec_error": ...}`` and exits 71. The pipe is close-on-exec, so the
program never holds it.
"""

import contextlib
import json
import os
import sys
from collections.abc import Callable
from typing import Any

_NAMES = {
    "cpu": "RLIMIT_CPU",
    "memory": "RLIMIT_AS",
    "file_size": "RLIMIT_FSIZE",
    "open_files": "RLIMIT_NOFILE",
    "processes": "RLIMIT_NPROC",
}


def _load() -> Any:
    try:
        import resource
    except ImportError:
        return None
    return resource


def _apply(limits: dict[str, int], resource: Any) -> tuple[list[str], dict[str, str]]:
    applied: list[str] = []
    refused: dict[str, str] = {}
    if resource is None:
        return applied, {name: "the resource module is missing" for name in limits}
    os.umask(0o077)
    with contextlib.suppress(ValueError, OSError):  # core files stay a best effort
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for name, value in limits.items():
        try:
            resource.setrlimit(getattr(resource, _NAMES[name]), (value, value))
        except (ValueError, OverflowError, OSError, AttributeError, KeyError) as exc:
            refused[name] = f"{type(exc).__name__}: {exc}"
        else:
            applied.append(name)
    return applied, refused


def main(
    argv: list[str],
    execv: Callable[[str, list[str]], None] = os.execv,
    loader: Callable[[], Any] = _load,
) -> int:
    fd, strict = int(argv[1]), argv[2] == "1"
    limits: dict[str, int] = json.loads(argv[3])
    program = argv[argv.index("--") + 1 :]
    applied, refused = _apply(limits, loader())

    def say(message: dict[str, object]) -> None:
        os.write(fd, (json.dumps(message) + "\n").encode())

    if strict and refused:
        say({"abort": "limits not applied: " + ", ".join(sorted(refused)), "not_applied": refused})
        return 70
    say({"applied": applied, "not_applied": refused})
    os.set_inheritable(fd, False)
    try:
        execv(program[0], program)
    except OSError as exc:
        say({"exec_error": f"{type(exc).__name__}: {exc}"})
    return 71


if __name__ == "__main__":  # pragma: no cover - the entry point is covered through subprocesses
    sys.exit(main(sys.argv))
