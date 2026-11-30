"""Strict shared values: JSON, canonical bytes, digests, problems, budgets and the JSON reader.

Everything here fails closed. A value that cannot be written one stable way is rejected, never
converted, so two different meanings can never share a digest. Error messages carry codes and
paths only; they never carry the offending value, because it may be a secret.

Digests are never stored on a model. Frozen models can still hold mutable dicts and lists, so a
digest is always calculated from the current data with ``digest(model.model_dump(mode="json"))``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError
from pydantic_core import PydanticCustomError

__all__ = [
    "MAX_DEPTH",
    "Budget",
    "CorruptHistory",
    "FlowError",
    "FrozenModel",
    "JsonValue",
    "Problem",
    "canonical_json",
    "digest",
    "float_in_range",
    "join_path",
    "load_json",
    "problems_from_validation",
]

MAX_DEPTH = 64
"""Deepest allowed nesting of lists and objects, for every reader and writer in this package."""

MAX_INT_DIGITS = 64
"""Longest integer (in digits) the readers accept."""

_SURROGATE = re.compile("[\ud800-\udfff]")
_SIGNIFICANT = re.compile("[1-9]")
PathPart = str | int


class CorruptHistory(Exception):
    """Stored history is inconsistent. Shared by the store and the kernel; never recoverable."""


@dataclass(frozen=True, slots=True)
class Problem:
    """One reportable problem: a stable code, the field path, and a message without values."""

    code: str
    path: str
    message: str


class FlowError(Exception):
    """One or more problems. ``str()`` shows codes, paths and messages, never input values."""

    def __init__(self, problems: Iterable[Problem]) -> None:
        self.problems: tuple[Problem, ...] = tuple(problems)
        if not self.problems:
            raise ValueError("FlowError needs at least one problem")
        super().__init__(
            "; ".join(
                f"{p.code} at {p.path}: {p.message}" if p.path else f"{p.code}: {p.message}"
                for p in self.problems
            )
        )


def join_path(parts: Iterable[PathPart]) -> str:
    """Format a field path, for example ``rules[0].limit.id``."""
    out = ""
    for part in parts:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else part
    return out


class FrozenModel(BaseModel):
    """Base for every saved model: immutable, strict types, unknown fields are errors."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


def _is_type_error(kind: str) -> bool:
    return kind.endswith(("_type", "_parsing")) or kind == "is_instance_of"


def problems_from_validation(
    error: ValidationError, *, prefix: Iterable[PathPart] = ()
) -> tuple[Problem, ...]:
    """Turn a pydantic error into problems. Messages name the rule, never the input value."""
    base = tuple(prefix)
    out: list[Problem] = []
    for item in error.errors(include_input=False, include_url=False):
        kind = item["type"]
        loc = base + tuple(item["loc"])
        ctx = item.get("ctx") or {}
        if kind == "flow_value":
            loc += tuple(ctx.get("path", ()))
            out.append(Problem("E_VALUE", join_path(loc), str(ctx["reason"])))
        elif kind == "extra_forbidden":
            out.append(Problem("E_UNKNOWN_FIELD", join_path(loc), "unknown field"))
        elif kind == "missing":
            out.append(Problem("E_VALUE", join_path(loc), "required field is missing"))
        elif _is_type_error(kind):
            out.append(Problem("E_TYPE", join_path(loc), f"wrong type ({kind})"))
        else:
            out.append(Problem("E_VALUE", join_path(loc), f"value breaks rule {kind}"))
    return tuple(out)


def flow_value_error(reason: str, *path: PathPart) -> PydanticCustomError:
    """A validator error that ``problems_from_validation`` reports as ``E_VALUE`` at ``path``."""
    return PydanticCustomError("flow_value", "{reason}", {"reason": reason, "path": path})


# --- canonical JSON ---------------------------------------------------------------------------


def _bad(code: str, path: tuple[PathPart, ...], message: str) -> FlowError:
    return FlowError((Problem(code, join_path(path), message),))


def _text(value: str, path: tuple[PathPart, ...]) -> str:
    if _SURROGATE.search(value):
        raise _bad("E_VALUE", path, "text is not valid Unicode")
    return json.dumps(value, ensure_ascii=False)


def _emit(
    value: object, out: list[str], path: tuple[PathPart, ...], active: frozenset[int]
) -> None:
    kind = type(value)  # exact types only: subclasses could carry hidden meaning
    if value is None:
        out.append("null")
    elif kind is bool:
        out.append("true" if value else "false")
    elif kind is int:
        assert isinstance(value, int)
        try:
            out.append(str(value))
        except ValueError:
            raise _bad("E_VALUE", path, "integer is too large") from None
    elif kind is float:
        assert isinstance(value, float)
        if not math.isfinite(value):
            raise _bad("E_VALUE", path, "number is not finite")
        out.append(float.__repr__(value))
    elif kind is str:
        assert isinstance(value, str)
        out.append(_text(value, path))
    elif kind is list or kind is dict:
        if len(path) >= MAX_DEPTH:
            raise _bad("E_VALUE", path, "value is nested too deeply")
        if id(value) in active:
            raise _bad("E_VALUE", path, "value contains a cycle")
        inner = active | {id(value)}
        if isinstance(value, list):
            out.append("[")
            for index, item in enumerate(value):
                if index:
                    out.append(",")
                _emit(item, out, (*path, index), inner)
            out.append("]")
        else:
            assert isinstance(value, dict)
            _emit_object(value, out, path, inner)
    else:
        raise _bad("E_TYPE", path, f"unsupported type {kind.__name__}")


def _emit_object(
    value: dict[Any, Any], out: list[str], path: tuple[PathPart, ...], active: frozenset[int]
) -> None:
    for key in value:
        if type(key) is not str:
            raise _bad("E_TYPE", path, "object keys must be text")
    out.append("{")
    for index, key in enumerate(sorted(value)):
        if index:
            out.append(",")
        out.append(_text(key, (*path, key)))
        out.append(":")
        _emit(value[key], out, (*path, key), active)
    out.append("}")


def canonical_json(value: JsonValue) -> bytes:
    """The one stable byte form of a JSON value.

    Keys are sorted by code point, separators are compact, text is UTF-8 and never normalized,
    and ``1``, ``1.0``, ``true`` and ``"1"`` stay distinct. ``-0.0`` and ``0.0`` are also kept
    distinct (a different digest can only make an approval fail to match, never match wrongly).
    Unsupported types (including ``Decimal``, tuples and subclasses), non-text keys, NaN,
    infinity, invalid Unicode, cycles and nesting beyond ``MAX_DEPTH`` raise ``FlowError``.
    """
    out: list[str] = []
    _emit(value, out, (), frozenset())
    return "".join(out).encode("utf-8")


def digest(value: JsonValue) -> str:
    """``sha256:`` plus the hex SHA-256 of the canonical JSON bytes."""
    return "sha256:" + hashlib.sha256(canonical_json(value)).hexdigest()


# --- budgets ----------------------------------------------------------------------------------


class Budget(FrozenModel):
    """Limits for a run. ``None`` means no limit; ``0`` means none allowed."""

    usd: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    minutes: int | None = Field(default=None, ge=0)
    tokens: int | None = Field(default=None, ge=0)
    model_calls: int | None = Field(default=None, ge=0)
    actions: int | None = Field(default=None, ge=0)


# --- strict JSON reader -----------------------------------------------------------------------


class _Reject(Exception):
    def __init__(self, problem: Problem) -> None:
        super().__init__()
        self.problem = problem


def _json_problem(message: str, code: str = "E_JSON") -> _Reject:
    return _Reject(Problem(code, "", message))


def _nesting_ok(text: str) -> bool:
    """True if brackets outside strings never nest deeper than ``MAX_DEPTH``."""
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                return False
        elif ch in "]}":
            depth -= 1
    return True


def _pairs(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    seen: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in seen:
            raise _json_problem("duplicate object key", "E_JSON_DUPLICATE_KEY")
        seen[key] = value
    return seen


def _integer(text: str) -> int:
    if len(text.lstrip("-")) > MAX_INT_DIGITS:
        raise _json_problem("integer is too long")
    return int(text)


def float_in_range(text: str) -> bool:
    """True if a decimal number text becomes a finite float that is not a silent zero.

    Rejects overflow to infinity and underflow of a non-zero number to ``0.0``, because either
    would quietly change what was written.
    """
    number = float(text)
    if not math.isfinite(number):
        return False
    return number != 0.0 or _SIGNIFICANT.search(re.split("[eE]", text)[0]) is None


def _real(text: str) -> float:
    if not float_in_range(text):
        raise _json_problem("number is out of range")
    return float(text)


def _constant(_name: str) -> float:
    raise _json_problem("NaN and infinity are not allowed")


def _unicode_ok(value: JsonValue) -> bool:
    stack: list[JsonValue] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if _SURROGATE.search(item):
                return False
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            if any(_SURROGATE.search(key) for key in item):
                return False
            stack.extend(item.values())
    return True


def _json_error(message: str) -> FlowError:
    return FlowError((Problem("E_JSON", "", message),))


def load_json(data: bytes, *, max_bytes: int = 1_048_576) -> JsonValue:
    """Read one JSON document strictly.

    Duplicate keys (``E_JSON_DUPLICATE_KEY``), NaN, infinity (including ``1e999``), invalid
    UTF-8 or Unicode, a byte-order mark, trailing data, integers over 64 digits, input over
    ``max_bytes`` and nesting over ``MAX_DEPTH`` are all rejected with a ``FlowError``.
    """
    if len(data) > max_bytes:
        raise _json_error("input is too large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _json_error("input is not valid UTF-8") from None
    if not _nesting_ok(text):
        raise _json_error("input is nested too deeply")
    try:
        value: JsonValue = json.loads(
            text,
            object_pairs_hook=_pairs,
            parse_int=_integer,
            parse_float=_real,
            parse_constant=_constant,
        )
    except _Reject as rejected:
        raise FlowError((rejected.problem,)) from None
    except json.JSONDecodeError as exc:
        raise _json_error(f"invalid JSON at offset {exc.pos}") from None
    if not _unicode_ok(value):
        raise _json_error("text is not valid Unicode")
    return value
