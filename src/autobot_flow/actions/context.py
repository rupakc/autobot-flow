"""What a tool may learn about the call it is part of."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from autobot_flow.store.runs import RunStore

__all__ = ["ToolContext"]


@dataclass(frozen=True)
class ToolContext:
    """The run and step of a call, the run's own folder (not created yet), and the run store."""

    run: str
    step: str
    workspace: Path
    store: RunStore
