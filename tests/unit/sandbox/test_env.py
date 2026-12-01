from __future__ import annotations

from autobot_flow.sandbox.env import build_env
from autobot_flow.spec.sandbox import SandboxProfile

PARENT = {
    "PATH": "/usr/bin",
    "LANG": "C",
    "API_KEY": "sk-test-FAKE",
    "HOME": "/real/home",
    "EXTRA": "1",
}


def test_only_allowed_names_pass_and_secrets_never_do() -> None:
    env = build_env(SandboxProfile(), PARENT, "/w")
    assert env["PATH"] == "/usr/bin" and env["LANG"] == "C"
    assert "API_KEY" not in env and "EXTRA" not in env


def test_home_and_temp_point_at_the_working_directory() -> None:
    env = build_env(SandboxProfile(), PARENT, "/w")
    assert {env[k] for k in ("HOME", "TMPDIR", "TEMP", "TMP")} == {"/w"}
    assert env["PYTHONNOUSERSITE"] == "1"


def test_a_name_in_env_allow_that_the_parent_lacks_is_simply_absent() -> None:
    assert "TZ" not in build_env(SandboxProfile(), PARENT, "/w")


def test_env_allow_can_add_a_harmless_name_but_not_override_the_fixed_ones() -> None:
    env = build_env(SandboxProfile(env_allow=["PATH", "EXTRA", "HOME"]), PARENT, "/w")
    assert env["EXTRA"] == "1" and env["HOME"] == "/w"


def test_a_secret_like_name_is_dropped_even_if_it_reaches_this_function() -> None:
    profile = SandboxProfile.model_construct(env_allow=["PATH", "API_KEY"])
    env = build_env(profile, PARENT, "/w")
    assert "API_KEY" not in env and env["PATH"] == "/usr/bin"
