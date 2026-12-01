"""Suite builders for the hill-climb tests."""

from __future__ import annotations

from typing import Any

from autobot_flow.app.evalrun import EvalOptions
from autobot_flow.spec.evals import EvalSuite

SIM = EvalOptions(simulate=True)
INSTR = {"target": "agent_instructions", "agent": "worker"}
STEP = {"target": "step_task", "step": "draft"}
REFUND = {"type": "contains", "text": "refund"}


def case(case_id: str, split: str = "dev", *, x: str = "support", **extra: Any) -> dict[str, Any]:
    return {"id": case_id, "split": split, "inputs": {"x": x}, "checks": [REFUND], **extra}


def make_suite(
    *,
    cases: list[dict[str, Any]] | None = None,
    tunable: list[dict[str, Any]] | None = None,
    **climb: Any,
) -> EvalSuite:
    settings = {"max_iterations": 1, **climb}
    extra = {k: settings.pop(k) for k in ("model_graded", "allow_live_changes") if k in settings}
    return EvalSuite.model_validate(
        {
            "cases": cases or [case("d1"), case("v1", "validation", x="VAL-ONLY-MARKER")],
            "tunable": tunable or [INSTR],
            "climb": settings,
            **extra,
        }
    )
