from __future__ import annotations

import pytest

from autobot_flow.sandbox.errors import SandboxRefused, SandboxUncertain
from autobot_flow.sandbox.profile import resolve_profile
from autobot_flow.spec.sandbox import SandboxConfig, SandboxProfile
from autobot_flow.spec.values import FlowError


def test_config_beats_declaration_beats_default_beats_standard() -> None:
    cfg = SandboxConfig(
        default="d",
        profiles={
            "d": SandboxProfile(timeout_seconds=5),
            "t": SandboxProfile(timeout_seconds=6),
            "c": SandboxProfile(timeout_seconds=7),
        },
        tools={"run": "c"},
    )
    assert resolve_profile(cfg, "run", "t").name == "c"
    assert resolve_profile(cfg, "other", "t").name == "t"
    assert resolve_profile(cfg, "other", None).name == "d"
    assert resolve_profile(SandboxConfig(), "other", None).name == "standard"
    assert resolve_profile(cfg, "run", "t").settings.timeout_seconds == 7


def test_the_digest_changes_with_any_limit_and_is_stable_otherwise() -> None:
    a = resolve_profile(SandboxConfig(profiles={"p": SandboxProfile()}), "x", "p")
    b = resolve_profile(SandboxConfig(profiles={"p": SandboxProfile()}), "x", "p")
    c = resolve_profile(SandboxConfig(profiles={"p": SandboxProfile(memory_mb=300)}), "x", "p")
    assert a.digest == b.digest != c.digest


def test_an_unknown_declared_profile_is_a_typed_error() -> None:
    with pytest.raises(FlowError) as e:
        resolve_profile(SandboxConfig(), "run", "missing")
    assert e.value.problems[0].code == "E_SANDBOX" and "missing" in e.value.problems[0].message


def test_uncertain_keeps_its_outcome_and_refused_is_not_uncertain() -> None:
    err = SandboxUncertain("killed", {"status": "timeout"})
    assert err.outcome == {"status": "timeout"} and not issubclass(SandboxRefused, SandboxUncertain)
    assert str(err) == "killed"
