"""Token scopes and refusals. Tokens here are made up."""

from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any

import pytest

from autobot_flow.service.settings import Tokens, is_loopback, load_tokens

GOOD = "s" * 24
OPER = "o" * 24


def test_scopes_and_constant_time_use() -> None:
    tokens = load_tokens(
        {"AUTOBOT_FLOW_SERVICE_TOKEN": GOOD, "AUTOBOT_FLOW_OPERATOR_TOKEN": OPER},
        no_auth=False,
        host="0.0.0.0",
    )
    assert tokens.scope_of(f"Bearer {GOOD}") == "submit"
    assert tokens.scope_of(f"Bearer {OPER}") == "operate"
    assert tokens.scope_of(f"bearer {OPER}") == "operate"
    for bad in (None, "", "Bearer", "Basic xx", f"Bearer {GOOD}x", "Bearer ", f"Token {GOOD}"):
        assert tokens.scope_of(bad) is None


def test_compare_digest_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        calls.append(1)
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    tokens = load_tokens({"AUTOBOT_FLOW_SERVICE_TOKEN": GOOD}, no_auth=False, host="127.0.0.1")
    assert tokens.scope_of(f"Bearer {GOOD}") == "submit"
    assert calls


@pytest.mark.parametrize(
    ("env", "kwargs"),
    [
        ({"AUTOBOT_FLOW_SERVICE_TOKEN": "short"}, {}),
        ({"AUTOBOT_FLOW_SERVICE_TOKEN": GOOD, "AUTOBOT_FLOW_OPERATOR_TOKEN": GOOD}, {}),
        ({"AUTOBOT_FLOW_OPERATOR_TOKEN": OPER}, {}),
        ({}, {"host": "0.0.0.0"}),
        ({}, {"host": "0.0.0.0", "no_auth": True}),
        ({"AUTOBOT_FLOW_SERVICE_TOKEN": GOOD}, {"no_auth": True}),
        ({"AUTOBOT_FLOW_SERVICE_TOKEN": GOOD, "AUTOBOT_FLOW_SERVICE_TOKEN_FILE": "/x"}, {}),
        ({"AUTOBOT_FLOW_SERVICE_TOKEN_FILE": "/does/not/exist"}, {}),
    ],
)
def test_unsafe_settings_are_refused_without_echoing_secrets(
    env: dict[str, str], kwargs: dict[str, Any]
) -> None:
    args: dict[str, Any] = {"no_auth": False, "host": "127.0.0.1", **kwargs}
    with pytest.raises(ValueError) as caught:
        load_tokens(env, **args)
    assert not any(v in str(caught.value) for v in env.values() if len(v) > 6)


def test_token_file_is_read_and_trimmed(tmp_path: Path) -> None:
    path = tmp_path / "t"
    path.write_text(GOOD + "\n")
    tokens = load_tokens(
        {"AUTOBOT_FLOW_SERVICE_TOKEN_FILE": str(path)}, no_auth=False, host="127.0.0.1"
    )
    assert tokens.submit == GOOD


def test_empty_values_count_as_unset() -> None:
    env = {"AUTOBOT_FLOW_SERVICE_TOKEN": "", "AUTOBOT_FLOW_OPERATOR_TOKEN_FILE": ""}
    tokens = load_tokens(env, no_auth=False, host="127.0.0.1")
    assert tokens == Tokens()
    assert tokens.scope_of(f"Bearer {GOOD}") is None


def test_no_auth_on_loopback_is_open_access() -> None:
    assert load_tokens({}, no_auth=True, host="127.0.0.1").scope_of(None) == "operate"


def test_repr_hides_tokens() -> None:
    tokens = Tokens(GOOD, OPER)
    assert GOOD not in repr(tokens) and OPER not in repr(tokens) and GOOD not in str(tokens)


def test_loopback_detection() -> None:
    hosts = ("127.0.0.1", "127.9.9.9", "::1", "localhost", "0.0.0.0", "10.0.0.1", "example.com")
    assert [is_loopback(h) for h in hosts] == [True, True, True, True, False, False, False]
