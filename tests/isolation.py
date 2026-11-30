"""Process-wide test isolation, shared by every conftest.py (so --confcutdir cannot skip it).

Tests must never reach the real repository (GIT_* variables), the real term list
(AUTOBOT_FLOW_PRIVATE_TERMS*), the caller's REFS or the real home folder.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path


def _no_os_home(*_args: object, **_kwargs: object) -> object:
    raise RuntimeError("OS home fallback used: tests must read HOME from the environment")


_done = False


def isolate() -> None:
    """Idempotent: safe to call from the root and the unit conftest."""
    global _done
    if _done:
        return
    _done = True
    for key in [k for k in os.environ if k.startswith(("GIT_", "AUTOBOT_FLOW_", "GITLEAKS_"))]:
        del os.environ[key]
    os.environ.pop("REFS", None)
    home = tempfile.mkdtemp(prefix="abf-test-home-")
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    os.environ.update(
        USER="tester",  # pytest asks for a user name, and the OS lookup is blocked below
        LOGNAME="tester",
        HOME=home,
        USERPROFILE=home,
        XDG_CONFIG_HOME=home,
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    Path.home = classmethod(_no_os_home)  # type: ignore[assignment,method-assign]
    try:
        import pwd
    except ImportError:  # Windows
        return
    pwd.getpwuid = _no_os_home  # type: ignore[assignment]
