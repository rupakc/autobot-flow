"""Find and import an optional framework only when it is needed.

This module imports no other part of the project. A framework is loaded only after its
distribution is confirmed to be installed, so an unrelated module that happens to have the same
import name (for example ``agents``) is never mistaken for the real thing.
"""

from __future__ import annotations

import importlib
import importlib.metadata
from dataclasses import dataclass
from types import ModuleType

__all__ = ["FrameworkMissing", "FrameworkStatus", "available_frameworks", "require"]

# extra name -> (distribution to check, module to import)
_EXTRAS: dict[str, tuple[str, str]] = {
    "langchain": ("langchain-core", "langchain_core"),
    "openai-agents": ("openai-agents", "agents"),
}


class FrameworkMissing(ImportError):
    """An optional framework isn't installed. The message names the extra to install."""


@dataclass(frozen=True)
class FrameworkStatus:
    extra: str
    distribution: str
    ready: bool
    hint: str


def _distribution_version(distribution: str) -> str | None:
    """The installed version, or None. The only place that reads package metadata."""
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return None


def _hint(extra: str) -> str:
    return f"pip install 'autobot-flow[{extra}]'"


def require(extra: str, submodule: str = "") -> ModuleType:
    """Import the framework behind an extra, or raise ``FrameworkMissing``."""
    distribution, module = _EXTRAS[extra]
    if _distribution_version(distribution) is None:
        raise FrameworkMissing(
            f"{distribution} needs the optional '{extra}' extra. Install it with: {_hint(extra)}"
        )
    return importlib.import_module(module + ("." + submodule if submodule else ""))


def available_frameworks() -> list[FrameworkStatus]:
    """Which optional frameworks are installed, found from package metadata only."""
    found = []
    for extra, (distribution, _module) in _EXTRAS.items():
        ready = _distribution_version(distribution) is not None
        found.append(
            FrameworkStatus(extra, distribution, ready, "ready" if ready else _hint(extra))
        )
    return found
