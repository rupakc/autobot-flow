"""Shared helpers for the workflow tests: a scripted model and a quick plan builder."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from autobot_flow.adapters.base import Completion, Message
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan, plan_source

__all__ = ["Script", "call", "final", "make_plan"]


def call(name: str, /, **arguments: Any) -> str:
    return json.dumps({"type": "tool", "tool": name, "arguments": arguments})


def final(output: Any) -> str:
    return json.dumps({"type": "final", "output": output})


class Script:
    """A model that answers with a function of the messages, or a list of replies."""

    name = "script"

    def __init__(self, replies: list[str] | Callable[[Sequence[Message]], str], **usage: Any):
        self.replies = replies
        self.usage = usage
        self.calls: list[list[Message]] = []

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300
    ) -> Completion:
        self.calls.append(list(messages))
        text = self.replies(messages) if callable(self.replies) else self.replies.pop(0)
        return Completion(text, self.name, **self.usage)


def make_plan(config: WorkflowConfig, tools: list[str], steps: Any = None) -> FlowPlan:
    return FlowPlan.model_validate(
        {
            "summary": "test",
            "agents": [{"name": "worker", "instructions": "Work.", "tools": tools}],
            "steps": steps or [{"id": "one", "agent": "worker", "task": "Do it."}],
            "result_step": (steps or [{"id": "one"}])[-1]["id"],
            "source": plan_source(config),
        }
    )
