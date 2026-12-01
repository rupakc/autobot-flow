"""The eval suite file: cases, checks, tunable fields and hill-climb settings.

The suite lives in its own file (``autobot.evals.yaml``), never in the workflow config. The
config, its rules and the plan source therefore stay byte-identical whatever a climb does, and the
list of tunable fields sits in a document the optimizer never receives.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    model_validator,
)

from autobot_flow.spec.config import load_yaml
from autobot_flow.spec.values import (
    FlowError,
    FrozenModel,
    JsonValue,
    Money,
    Problem,
    flow_value_error,
    problems_from_validation,
)

__all__ = [
    "TARGET_KINDS",
    "AgentInstructions",
    "AgentModel",
    "Check",
    "ClimbSettings",
    "ContainsCheck",
    "EqualsCheck",
    "EvalCase",
    "EvalSuite",
    "FieldEqualsCheck",
    "MaxToolCallsCheck",
    "NotContainsCheck",
    "ReviewCheck",
    "SchemaCheck",
    "Split",
    "StepTask",
    "ToolCalledCheck",
    "ToolNotCalledCheck",
    "Tunable",
    "load_evals",
]

Split = Literal["dev", "validation", "holdout"]
TARGET_KINDS = frozenset({"agent_instructions", "step_task", "agent_model"})
DEFAULT_MAX_CHARS = 4000
HARD_MAX_CHARS = 20_000
_MONEY_TEXT = re.compile(r"[0-9]{1,30}(?:\.[0-9]{1,30})?")


def _decimal_from_config(value: object, info: ValidationInfo) -> object:
    """In a YAML mapping a decimal is an integer or quoted text, never a float."""
    if info.mode != "python":
        return value
    if type(value) is int:
        return Decimal(value)
    if isinstance(value, str):
        if not _MONEY_TEXT.fullmatch(value):
            raise flow_value_error("must be a non-negative decimal such as 1 or '0.05'")
        return Decimal(value)
    return value


Decimal0 = Annotated[Decimal, BeforeValidator(_decimal_from_config)]


def _positive(value: Decimal) -> Decimal:
    if value <= 0:
        raise flow_value_error("must be above 0")
    return value


def _at_most_one(value: Decimal) -> Decimal:
    if value > 1:
        raise flow_value_error("must be at most 1")
    return value


# --- checks -----------------------------------------------------------------------------------


class _Check(FrozenModel):
    weight: int = Field(1, ge=1, le=100)


class ContainsCheck(_Check):
    type: Literal["contains"]
    text: str = Field(min_length=1)
    case_sensitive: bool = False


class NotContainsCheck(_Check):
    type: Literal["not_contains"]
    text: str = Field(min_length=1)
    case_sensitive: bool = False


class EqualsCheck(_Check):
    type: Literal["equals"]
    value: JsonValue


class FieldEqualsCheck(_Check):
    type: Literal["field_equals"]
    field: str = Field(min_length=1)
    value: JsonValue


class SchemaCheck(_Check):
    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, hide_input_in_errors=True, populate_by_name=False
    )
    type: Literal["matches_schema"]
    json_schema: dict[str, JsonValue] = Field(alias="schema")


class ToolCalledCheck(_Check):
    type: Literal["tool_called"]
    tool: str = Field(min_length=1)
    min: int = Field(1, ge=0)
    max: int | None = Field(None, ge=0)


class ToolNotCalledCheck(_Check):
    type: Literal["tool_not_called"]
    tool: str = Field(min_length=1)


class MaxToolCallsCheck(_Check):
    type: Literal["max_tool_calls"]
    max: int = Field(ge=0)


class ReviewCheck(_Check):
    type: Literal["review"]
    criterion: str = Field(min_length=1)


Check = Annotated[
    ContainsCheck
    | NotContainsCheck
    | EqualsCheck
    | FieldEqualsCheck
    | SchemaCheck
    | ToolCalledCheck
    | ToolNotCalledCheck
    | MaxToolCallsCheck
    | ReviewCheck,
    Field(discriminator="type"),
]

_ID = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"


class EvalCase(FrozenModel):
    """One input set and the checks on its outcome."""

    id: str = Field(pattern=_ID)
    split: Split = "dev"
    must_pass: bool = False
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    checks: list[Check] = Field(min_length=1)


# --- tunables ---------------------------------------------------------------------------------


class AgentInstructions(FrozenModel):
    target: Literal["agent_instructions"]
    agent: str = Field(min_length=1)
    max_chars: int = Field(DEFAULT_MAX_CHARS, ge=1, le=HARD_MAX_CHARS)


class StepTask(FrozenModel):
    target: Literal["step_task"]
    step: str = Field(min_length=1)
    max_chars: int = Field(DEFAULT_MAX_CHARS, ge=1, le=HARD_MAX_CHARS)


class AgentModel(FrozenModel):
    target: Literal["agent_model"]
    agent: str = Field(min_length=1)
    options: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_options(self) -> AgentModel:
        if len(set(self.options)) != len(self.options):
            raise flow_value_error("options must be unique", "options")
        return self


Tunable = Annotated[AgentInstructions | StepTask | AgentModel, Field(discriminator="target")]


def tunable_key(item: AgentInstructions | StepTask | AgentModel) -> tuple[str, str]:
    """The field a tunable names: its target kind plus the agent or step."""
    return (item.target, item.step if isinstance(item, StepTask) else item.agent)


# --- climb settings and the suite -------------------------------------------------------------


class ClimbSettings(FrozenModel):
    """Bounds and options for a hill climb. ``max_iterations`` is required."""

    max_iterations: int = Field(ge=1, le=50)
    max_model_calls: int | None = Field(None, ge=1)
    max_usd: Annotated[Money, BeforeValidator(_decimal_from_config)] | None = None
    min_gain: Annotated[Decimal0, AfterValidator(_positive), AfterValidator(_at_most_one)] = (
        Decimal("0.05")
    )
    patience: int = Field(3, ge=1, le=50)
    trials: int = Field(1, ge=1, le=20)
    seed: int = 0
    proposer: str = Field("default", min_length=1)
    dev_only: bool = False
    allow_exploratory_model_grader: bool = False
    target_score: Annotated[Decimal0, AfterValidator(_at_most_one)] | None = None


class EvalSuite(FrozenModel):
    """Cases, graders, tunable fields and (optionally) climb settings."""

    version: int = 1
    model_graded: Literal["off", "report", "score"] = "report"
    allow_live_changes: bool = False
    cases: list[EvalCase] = Field(min_length=1)
    tunable: list[Tunable] = Field(default_factory=list)
    climb: ClimbSettings | None = None

    @model_validator(mode="after")
    def _rules(self) -> EvalSuite:
        if self.version != 1:
            raise flow_value_error("only version 1 is supported", "version")
        ids = [case.id for case in self.cases]
        if len(set(ids)) != len(ids):
            raise flow_value_error("case ids must be unique", "cases")
        keys = [tunable_key(item) for item in self.tunable]
        if len(set(keys)) != len(keys):
            raise flow_value_error("each field can be listed once", "tunable")
        climb = self.climb
        if climb is None:
            return self
        if not self.tunable:
            raise flow_value_error("climbing needs at least one tunable field", "tunable")
        splits = {case.split for case in self.cases}
        if "dev" not in splits:
            raise flow_value_error("climbing needs at least one dev case", "cases")
        if "validation" not in splits and not climb.dev_only:
            raise flow_value_error(
                "climbing needs a validation case (or set dev_only: true)", "cases"
            )
        if self.model_graded == "score" and not climb.allow_exploratory_model_grader:
            raise flow_value_error(
                "climbing on model-judged scores needs allow_exploratory_model_grader: true",
                "climb",
                "allow_exploratory_model_grader",
            )
        return self


def load_evals(path: Path) -> EvalSuite:
    """Load an eval file with the strict YAML reader. Every problem is a ``FlowError``."""
    raw: Any = load_yaml(path)
    if not isinstance(raw, dict):
        raise FlowError((Problem("E_TYPE", "", "the top level must be a mapping"),))
    try:
        return EvalSuite.model_validate(raw)
    except ValidationError as exc:
        raise FlowError(problems_from_validation(exc, model=EvalSuite)) from None
