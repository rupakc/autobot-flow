"""Process-wide isolation, applied while pytest imports this file, before any test module.

Tests must never reach the real repository (GIT_* variables), the real term list
(AUTOBOT_FLOW_PRIVATE_TERMS*) or the real home folder.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path


def _no_os_home(*_args: object, **_kwargs: object) -> object:
    raise RuntimeError("OS home fallback used: tests must read HOME from the environment")


def _isolate() -> None:
    for key in [k for k in os.environ if k.startswith(("GIT_", "AUTOBOT_FLOW_", "GITLEAKS_"))]:
        del os.environ[key]
    home = tempfile.mkdtemp(prefix="abf-test-home-")
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    os.environ.update(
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


_isolate()
