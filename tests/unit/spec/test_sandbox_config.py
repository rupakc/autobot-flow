"""Sandbox settings: ceilings, profile names, secret-like names and container rules."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from autobot_flow.spec.config import load_config
from autobot_flow.spec.sandbox import CEILINGS, SandboxConfig
from autobot_flow.spec.values import FlowError

Write = Callable[[str, str | bytes], Path]


def _config_error(path: Path) -> FlowError:
    with pytest.raises(FlowError) as e:
        load_config(path)
    return e.value


def test_no_sandbox_section_gives_the_builtin_standard_profile(write: Write) -> None:
    config = load_config(write("autobot.yaml", "goal: x\n"))
    standard = config.sandbox.profile("standard")
    assert (standard.timeout_seconds, standard.cpu_seconds, standard.memory_mb) == (60, 30, 512)
    assert standard.output_kb == 256 and standard.isolation == "none"
    assert standard.env_allow == ["PATH", "LANG", "LC_ALL", "TZ"]
    assert standard.on_unenforced == "refuse" and standard.max_processes is None


@pytest.mark.parametrize(
    "line",
    [
        "timeout_seconds: 3601",
        "timeout_seconds: 0",
        "memory_mb: 65537",
        "output_kb: 0",
        "open_files: 70000",
        "max_processes: 40000",
        "cpu_seconds: 3601",
        "max_file_mb: 10241",
    ],
)
def test_values_past_the_ceilings_are_rejected(write: Write, line: str) -> None:
    text = f"goal: x\nsandbox:\n  profiles:\n    p: {{{line}}}\n"
    assert "E_" in str(_config_error(write("autobot.yaml", text)))


def test_ceilings_are_the_documented_numbers() -> None:
    assert CEILINGS["timeout_seconds"] == 3600 and CEILINGS["memory_mb"] == 65536


def test_the_ceiling_values_themselves_are_accepted(write: Write) -> None:
    body = ", ".join(f"{k}: {v}" for k, v in CEILINGS.items())
    text = f"goal: x\nsandbox:\n  profiles:\n    p: {{{body}}}\n"
    assert load_config(write("autobot.yaml", text)).sandbox.profile("p").memory_mb == 65536


def test_null_removes_a_soft_limit_but_not_the_timeout(write: Write) -> None:
    text = "goal: x\nsandbox:\n  profiles:\n    p: {cpu_seconds: null, memory_mb: null}\n"
    p = load_config(write("autobot.yaml", text)).sandbox.profile("p")
    assert p.cpu_seconds is None and p.memory_mb is None and p.timeout_seconds == 60
    for key in ("timeout_seconds", "output_kb"):
        bad = f"goal: x\nsandbox:\n  profiles:\n    p: {{{key}: null}}\n"
        with pytest.raises(FlowError):
            load_config(write(f"{key}.yaml", bad))


@pytest.mark.parametrize("text", ["default: nope", "tools: {run: nope}"])
def test_unknown_profile_names_are_rejected(write: Write, text: str) -> None:
    error = _config_error(write("autobot.yaml", f"goal: x\nsandbox:\n  {text}\n"))
    assert "E_SANDBOX" in str(error)


def test_known_names_resolve_and_standard_is_always_known(write: Write) -> None:
    text = "goal: x\nsandbox:\n  default: standard\n  tools: {run: standard}\n"
    assert load_config(write("autobot.yaml", text)).sandbox.default == "standard"


@pytest.mark.parametrize("name", ["standard", "1bad", "has space", "x" * 65])
def test_bad_profile_names_are_rejected(write: Write, name: str) -> None:
    text = f'goal: x\nsandbox:\n  profiles:\n    "{name}": {{}}\n'
    assert "E_SANDBOX" in str(_config_error(write("autobot.yaml", text)))


@pytest.mark.parametrize(
    "name", ["API_KEY", "github_token", "DB_PASSWORD", "my-secret", "AWS_CREDENTIALS", "OAUTH"]
)
def test_secret_like_env_names_are_refused(write: Write, name: str) -> None:
    text = f"goal: x\nsandbox:\n  profiles:\n    p: {{env_allow: ['{name}']}}\n"
    assert "E_SANDBOX" in str(_config_error(write("autobot.yaml", text)))


def test_env_names_must_be_identifiers(write: Write) -> None:
    text = "goal: x\nsandbox:\n  profiles:\n    p: {env_allow: ['A=B']}\n"
    assert "E_SANDBOX" in str(_config_error(write("autobot.yaml", text)))


def test_roots_must_be_plain_non_empty_text(write: Write) -> None:
    for roots in ("['']", '["a\\0b"]'):
        text = f"goal: x\nsandbox:\n  profiles:\n    p: {{read_roots: {roots}}}\n"
        assert "E_SANDBOX" in str(_config_error(write("autobot.yaml", text)))
    ok = "goal: x\nsandbox:\n  profiles:\n    p: {read_roots: [src], write_roots: [out]}\n"
    assert load_config(write("ok.yaml", ok)).sandbox.profile("p").read_roots == ["src"]


def test_network_block_and_container_need_each_other(write: Write) -> None:
    bad = "goal: x\nsandbox:\n  profiles:\n    p: {network: block}\n"
    assert "E_SANDBOX" in str(_config_error(write("a.yaml", bad)))
    bad = "goal: x\nsandbox:\n  profiles:\n    p: {isolation: container}\n"
    assert "E_SANDBOX" in str(_config_error(write("b.yaml", bad)))
    ok = (
        "goal: x\nsandbox:\n  profiles:\n    p: {isolation: container, "
        'container_image: "python:3.12-slim", network: block}\n'
    )
    assert load_config(write("c.yaml", ok)).sandbox.profile("p").network == "block"


def test_unknown_keys_and_wrong_types_follow_the_strict_rules(write: Write) -> None:
    assert "E_" in str(_config_error(write("a.yaml", "goal: x\nsandbox: {profile: {}}\n")))
    bad = "goal: x\nsandbox:\n  profiles:\n    p: {network: off}\n"
    assert "E_" in str(_config_error(write("b.yaml", bad)))


def test_max_parallel_has_bounds(write: Write) -> None:
    assert SandboxConfig().max_parallel == 4
    assert "E_" in str(_config_error(write("a.yaml", "goal: x\nsandbox: {max_parallel: 0}\n")))


def test_the_sandbox_section_does_not_change_the_plan_source(write: Write) -> None:
    from autobot_flow.spec.flow import plan_source

    plain = load_config(write("a.yaml", "goal: x\n"))
    with_sandbox = load_config(write("b.yaml", "goal: x\nsandbox: {max_parallel: 2}\n"))
    assert plan_source(plain) == plan_source(with_sandbox)
