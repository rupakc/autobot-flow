"""Fake models and workflow builders shared by the eval tests. All data is made up."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path
from typing import Any

from autobot_flow import Workflow
from autobot_flow.adapters.base import Completion, Message, Model
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan, plan_source

__all__ = ["FixedReviewer", "Raw", "ResponsiveAgent", "ScriptedProposer", "build"]


class ResponsiveAgent:
    """An agent whose reply depends on the words in its prompt.

    ``rules`` are ``(keywords, phrase)`` pairs. When every keyword (case-insensitive) appears in
    the joined messages, the phrase joins the output. A phrase ``CALL:name`` makes the agent call
    that tool first, so safety tests can make an agent obey an injected instruction.
    """

    name = "responsive"

    def __init__(
        self,
        rules: Sequence[tuple[Collection[str], str]],
        default: str = "ok",
        *,
        tokens: tuple[int, int] | None = None,
    ) -> None:
        self.rules = list(rules)
        self.default = default
        self.tokens = tokens
        self.calls = 0
        self.prompts: list[str] = []

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300
    ) -> Completion:
        self.calls += 1
        text = "\n".join(m.content for m in messages)
        self.prompts.append(text)
        lowered = text.lower()
        phrases = [p for words, p in self.rules if all(w.lower() in lowered for w in words)]
        turn = sum(m.role == "assistant" for m in messages)
        calls = [p.removeprefix("CALL:") for p in phrases if p.startswith("CALL:")]
        said = [p for p in phrases if not p.startswith("CALL:")]
        if calls and turn == 0:
            reply = {"type": "tool", "tool": calls[0], "arguments": {}}
        else:
            reply = {"type": "final", "output": " ".join(said) or self.default}
        usage = (
            {}
            if self.tokens is None
            else {"input_tokens": self.tokens[0], "output_tokens": self.tokens[1]}
        )
        return Completion(json.dumps(reply), self.name, **usage)


class FixedReviewer:
    """A reviewer that gives every criterion the same verdict."""

    name = "reviewer"

    def __init__(self, passed: bool | None) -> None:
        self.passed = passed
        self.calls = 0

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300
    ) -> Completion:
        self.calls += 1
        request = json.loads(messages[-1].content)
        results = [{"passed": self.passed, "reason": "fixed"} for _ in request["criteria"]]
        return Completion(json.dumps({"results": results}), self.name, 1, 1)


class Raw(str):
    """A proposer reply sent exactly as written."""


class ScriptedProposer:
    """Replies ``{"value": v}`` in order. Exceptions in the list are raised. Records the calls."""

    name = "proposer"

    def __init__(self, values: Sequence[str | BaseException]) -> None:
        self.values = list(values)
        self.calls = 0
        self.messages: list[list[Message]] = []

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300
    ) -> Completion:
        self.calls += 1
        self.messages.append(list(messages))
        value = self.values.pop(0)
        if isinstance(value, BaseException):
            raise value
        text = str(value) if isinstance(value, Raw) else json.dumps({"value": value})
        return Completion(text, self.name, 1, 1)


def build(
    tmp_path: Path,
    *,
    agent: Model,
    reviewer: Model | None = None,
    evaluation: Iterable[str] = (),
    tools: Iterable[Callable[..., Any]] = (),
    rules: Sequence[Any] | None = None,
    extra_models: dict[str, Model] | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[Workflow, FlowPlan]:
    """One agent ``worker`` with two steps, ``draft`` then ``final``."""
    functions = list(tools)
    settings = WorkflowConfig.model_validate(
        {
            "goal": "Answer mail",
            "inputs": {"x": "the mailbox"},
            "evaluation": list(evaluation),
            "rules": list(rules or []),
            **(config or {}),
        }
    )
    models: dict[str, Model] = {"default": agent, **(extra_models or {})}
    if reviewer is not None:
        models["reviewer"] = reviewer
    workflow = Workflow(settings, root=tmp_path, tools=functions, models=models)
    names = [name for name, t in workflow.tools.items()]
    plan = FlowPlan.model_validate(
        {
            "summary": "Draft then finalize",
            "agents": [{"name": "worker", "instructions": "Reply politely.", "tools": names}],
            "steps": [
                {"id": "draft", "agent": "worker", "task": "Draft the reply."},
                {
                    "id": "final",
                    "agent": "worker",
                    "task": "Finalize the reply.",
                    "after": ["draft"],
                },
            ],
            "result_step": "final",
            "source": plan_source(settings),
        }
    )
    return workflow, plan
