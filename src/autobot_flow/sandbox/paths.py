"""Path arguments must stay inside folders the profile names.

This checks the *argument*, not what the process does: a program may still open any file the
account can reach. A link swapped in after the check is not caught either.
"""

from __future__ import annotations

import os
from pathlib import Path

from autobot_flow.sandbox.errors import SandboxRefused
from autobot_flow.sandbox.template import PathMode
from autobot_flow.spec.sandbox import SandboxProfile

__all__ = ["confine"]


def confine(value: str, mode: PathMode, profile: SandboxProfile, base: Path) -> str:
    """Return the resolved absolute path, or raise ``SandboxRefused``.

    Relative values and relative roots resolve against ``base`` (the config file's folder).
    Read mode accepts read and write roots; write mode accepts only write roots.
    """
    if not value or "\0" in value:
        raise SandboxRefused("a path argument must be non-empty text without NUL bytes")
    roots = profile.write_roots if mode == "write" else [*profile.read_roots, *profile.write_roots]
    if not roots:
        field = "write_roots" if mode == "write" else "read_roots"
        raise SandboxRefused(f"path arguments need a folder: name one in the profile's {field}")
    resolved = Path(os.path.realpath(os.path.join(base, value)))
    for root in roots:
        if resolved.is_relative_to(os.path.realpath(os.path.join(base, root))):
            return str(resolved)
    raise SandboxRefused(f"path {value!r} is outside the folders this profile allows for {mode}")
