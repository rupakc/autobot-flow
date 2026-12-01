"""Ask a model for a plan, check it, and send back any problems to fix."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from pydantic import JsonValue, ValidationError

from autobot_flow.actions.tools import Tool
from autobot_flow.adapters.base import Message, Model
from autobot_flow.harness.replies import parse_object
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan, check_plan, plan_source
from autobot_flow.spec.values import FlowError, Problem

__all__ = ["PlanDraft", "make_plan"]

REPAIRS = 3
_SYSTEM = """You design small teams of AI agents that complete a workflow.
Reply with exactly one JSON object and nothing else.

If missing information would change the plan, its result or what it's allowed to do, ask for it
(at most 5 questions), and don't repeat questions that are already answered:
{"questions": ["..."]}

Otherwise, reply with the plan:
{"summary": "what the team will do",
 "agents": [{"name": "...", "instructions": "...", "tools": ["tool_name"], "model": "default"}],
 "steps": [{"id": "short-id", "agent": "agent name", "task": "...", "after": ["step-id"]}],
 "result_step": "the id of the step that produces the workflow's final result"}

Use the fewest agents and steps that do the job well. Steps that don't depend on each other run in
parallel. A step sees the workflow inputs and the outputs of the steps in its "after" list, so list
every step whose output it needs. Give each agent only the tools it needs, and use only listed tools
and model keys. Never invent tools. If the goal needs a missing tool, ask how to handle it."""


@dataclass(frozen=True)
class PlanDraft:
    """Either a checked plan, or questions for the user."""

    plan: FlowPlan | None = None
    questions: list[str] = field(default_factory=list)


async def make_plan(
    config: WorkflowConfig,
    tools: Mapping[str, Tool],
    models: Collection[str],
    model: Model,
    answers: Mapping[str, str] | None = None,
    source: str | None = None,
) -> PlanDraft:
    """Create a plan. ``answers`` maps earlier questions to the user's answers.

    ``source`` is the digest stored on the plan to detect config changes; when it is ``None`` the
    plain ``plan_source(config)`` is used (which ignores any pinned MCP tools).
    """
    answers = dict(answers or {})
    stamp = source if source is not None else plan_source(config)
    request: dict[str, JsonValue] = {
        "goal": config.goal,
        "inputs": dict(config.inputs),
        "outputs": dict(config.outputs),
        "evaluation": list(config.evaluation),
        "autonomy": config.autonomy,
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "effect": t.effect,
                "arguments": t.schema,
            }
            for t in tools.values()
        ],
        "model_keys": [*sorted(models)],
        "answers": dict(answers),
    }
    messages = [
        Message("system", _SYSTEM),
        Message("user", json.dumps(request, ensure_ascii=False, indent=1)),
    ]
    problem = ""
    for _ in range(REPAIRS + 1):
        reply = (await model.complete(messages, json_output=True)).text
        try:
            data = parse_object(reply)
            questions = data.get("questions")
            if isinstance(questions, list) and questions:
                asked = [q.strip() for q in questions if isinstance(q, str) and q.strip()]
                new = [q for q in asked if q not in answers][:5]
                if new:
                    return PlanDraft(questions=new)
                raise ValueError("those questions are empty or already answered; reply with a plan")
            plan = FlowPlan.model_validate({**data, "clarifications": answers, "source": stamp})
            check_plan(plan, tools=set(tools), models=set(models))
            return PlanDraft(plan=plan)
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_url=False)
            problem = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in errors[:8])
        except (FlowError, ValueError) as exc:
            problem = str(exc)
        messages += [
            Message("assistant", reply),
            Message("user", f"That reply can't be used: {problem}. Send a corrected JSON object."),
        ]
    message = f"the model couldn't make a valid plan after {REPAIRS + 1} tries: {problem}"
    raise FlowError((Problem("E_PLAN", "", message),))
