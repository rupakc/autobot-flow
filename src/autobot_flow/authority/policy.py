"""Decide whether a tool call runs, asks the user or is blocked."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Literal

from pydantic import Field, JsonValue, ValidationError

from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import Effect, Risk
from autobot_flow.spec.knowledge import RETRIEVE_TOOL
from autobot_flow.spec.values import FlowError, FrozenModel, Problem, digest

__all__ = ["Decision", "Forecast", "Policy"]

Outcome = Literal["allow", "ask", "block"]
Forecast = Literal["runs", "depends", "holds", "blocked"]
_LABELS: dict[str, dict[str, str]] = {
    "supervised": {"low": "ask", "high": "ask"},
    "semi-autonomous": {"low": "run", "high": "ask"},
    "fully-autonomous": {"low": "run", "high": "run"},
}


class _Rule(FrozenModel):
    action: str = Field(min_length=1)
    effect: Literal["allow", "ask", "deny"] = "allow"
    when: dict[str, JsonValue] = Field(default_factory=dict)
    risk: Risk | None = None
    approval: Literal["label", "always", "never"] = "label"

    def matches(self, action: str, arguments: dict[str, JsonValue]) -> bool:
        return fnmatchcase(action, self.action) and all(
            key in arguments and digest(arguments[key]) == digest(value)
            for key, value in self.when.items()
        )


class _Label(FrozenModel):
    low: Literal["run", "ask"]
    high: Literal["run", "ask"]


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    reason: str


class Policy:
    """The user's rules and autonomy label."""

    def __init__(self, config: WorkflowConfig) -> None:
        self.label = config.autonomy
        error = ""
        try:
            self._rules = [_Rule.model_validate(rule) for rule in config.rules]
            self._reads = [_Rule.model_validate(rule) for rule in config.reads]
            labels = {name: _Label.model_validate(v) for name, v in config.labels.items()}
        except ValidationError as exc:
            first = exc.errors(include_input=False, include_url=False)[0]
            error = f"{first['loc'][-1]}: {first['msg']}"
        if error:
            message = (
                f"a rule or label isn't valid ({error}). Rules support action, effect, when, risk "
                "and approval; labels need low and high, each set to run or ask"
            )
            raise FlowError((Problem("E_RULE", "rules", message),))
        # Derived from the config by code, like ``reads``: declaring a local source is the grant.
        self._knowledge = [
            _Rule(action=RETRIEVE_TOOL, when={"source": source.name})
            for source in config.knowledge
            if source.access == "allow" and not (source.embedder and source.embedder.remote)
        ]
        custom: dict[str, dict[str, str]] = {
            name: {"low": v.low, "high": v.high} for name, v in labels.items()
        }
        tables: dict[str, dict[str, str]] = {**_LABELS, **custom}
        self._table = tables[self.label]

    def decide(
        self, action: str, effect: Effect, risk: Risk, arguments: dict[str, JsonValue]
    ) -> Decision:
        """Apply deny, then ask, then allow. With no matching rule, ask."""
        rules = [*self._rules, *(self._reads if effect == "read" else [])]
        if effect == "read" and action == RETRIEVE_TOOL:
            rules += self._knowledge
        matching = [rule for rule in rules if rule.matches(action, arguments)]
        return self._resolve(matching, effect, risk)

    def hold_forecast(self, action: str, effect: Effect, risk: Risk) -> Forecast:
        """Say, from the config alone, whether a tool will run, hold for a person or be blocked.

        Rules are checked against arguments at call time, so this is conservative: any doubt is
        ``depends`` or ``holds``, and ``runs`` is only returned when an empty call would be allowed.
        """
        rules = [*self._rules, *(self._reads if effect == "read" else [])]
        named = [rule for rule in rules if fnmatchcase(action, rule.action)]
        if not named:
            return "holds"
        fixed = [rule for rule in named if not rule.when]
        conditional = len(fixed) != len(named)
        outcome = self._resolve(fixed, effect, risk).outcome
        if outcome == "block":
            return "blocked"
        if conditional:
            return "depends"
        return "runs" if outcome == "allow" else "holds"

    def _resolve(self, matching: list[_Rule], effect: Effect, risk: Risk) -> Decision:
        effects = {rule.effect for rule in matching}
        if "deny" in effects:
            return Decision("block", "a rule denies it")
        if "ask" in effects:
            return Decision("ask", "a rule requires approval")
        if not matching:
            return Decision("ask", "no rule covers it")
        if effect == "read":
            return Decision("allow", "a rule allows this read")
        approvals = {rule.approval for rule in matching}
        if "always" in approvals:
            return Decision("ask", "a rule always requires approval")
        if approvals == {"never"}:
            return Decision("allow", "a rule allows it without approval")
        risks = {rule.risk for rule in matching if rule.risk}
        level = "high" if "high" in risks else "low" if "low" in risks else risk
        if self._table[level] == "run":
            return Decision("allow", f"{self.label} runs allowed {level}-risk changes")
        return Decision("ask", f"{self.label} asks before {level}-risk changes")
