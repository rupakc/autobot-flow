"""Service settings and token scopes. Tokens come from the environment or ``*_FILE`` paths."""

from __future__ import annotations

import hmac
import ipaddress
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

__all__ = [
    "OPERATOR_TOKEN",
    "SERVICE_TOKEN",
    "Scope",
    "ServiceSettings",
    "Tokens",
    "is_loopback",
    "load_tokens",
]

Scope = Literal["submit", "operate"]
SERVICE_TOKEN = "AUTOBOT_FLOW_SERVICE_TOKEN"
OPERATOR_TOKEN = "AUTOBOT_FLOW_OPERATOR_TOKEN"
MIN_TOKEN = 20


def is_loopback(host: str) -> bool:
    """True for ``localhost`` and loopback addresses (127.0.0.0/8, ::1)."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _same(given: str, token: str | None) -> bool:
    return token is not None and hmac.compare_digest(given.encode(), token.encode())


@dataclass(frozen=True)
class Tokens:
    """The two bearer tokens. Neither is ever shown by ``repr``."""

    submit: str | None = field(default=None, repr=False)
    operate: str | None = field(default=None, repr=False)
    open_access: bool = False

    def scope_of(self, header: str | None) -> Scope | None:
        """The scope an ``Authorization`` header grants, or None."""
        if self.open_access:
            return "operate"
        scheme, _, given = (header or "").partition(" ")
        if scheme.lower() != "bearer" or not given:
            given = ""
        # Both comparisons always run, so timing doesn't say which token was close.
        is_operate = _same(given, self.operate)
        is_submit = _same(given, self.submit)
        if not given:
            return None
        if is_operate:
            return "operate"
        return "submit" if is_submit else None


@dataclass(frozen=True)
class ServiceSettings:
    host: str
    port: int
    state_dir: Path
    workers: int
    drain_seconds: float
    allow_fully_autonomous: bool
    require_no_holds: bool
    max_body: int = 1_048_576
    max_claims: int = 3


def _read(env: Mapping[str, str], name: str) -> str | None:
    value, path = env.get(name) or None, env.get(name + "_FILE") or None
    if value is not None and path is not None:
        raise ValueError(f"set either {name} or {name}_FILE, not both")
    if path is not None:
        try:
            value = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"can't read the file named by {name}_FILE") from exc
        value = value.removesuffix("\n").removesuffix("\r") or None
    if value is not None and len(value) < MIN_TOKEN:
        raise ValueError(f"{name} must be at least {MIN_TOKEN} characters")
    return value


def load_tokens(env: Mapping[str, str], *, no_auth: bool, host: str) -> Tokens:
    """Read the tokens and refuse unsafe combinations. Messages never contain a token."""
    submit = _read(env, SERVICE_TOKEN)
    operate = _read(env, OPERATOR_TOKEN)
    if submit is not None and submit == operate:
        raise ValueError("the submit and operator tokens must differ")
    if operate is not None and submit is None:
        raise ValueError(f"{OPERATOR_TOKEN} needs {SERVICE_TOKEN} as well")
    if no_auth:
        if not is_loopback(host):
            raise ValueError("--no-auth is only allowed on a loopback address")
        if submit is not None:
            raise ValueError("--no-auth can't be combined with tokens")
        return Tokens(open_access=True)
    if submit is None and not is_loopback(host):
        raise ValueError(f"binding to a non-loopback address needs {SERVICE_TOKEN}")
    return Tokens(submit, operate)
