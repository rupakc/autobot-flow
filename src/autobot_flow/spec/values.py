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
import types
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, TypeVar, Union, get_args, get_origin

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    PlainSerializer,
    ValidationError,
    ValidationInfo,
)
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
    "float_is_exact",
    "join_path",
    "load_json",
    "load_model",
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

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


def _is_type_error(kind: str) -> bool:
    return kind.endswith(("_type", "_parsing")) or kind in ("is_instance_of", "flow_type")


def _unwrap(annotation: Any) -> Any:
    """Strip ``Annotated`` and ``X | None``; anything still ambiguous becomes None."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _unwrap(get_args(annotation)[0])
    if origin is Union or origin is types.UnionType:
        options = [a for a in get_args(annotation) if a is not type(None)]
        return _unwrap(options[0]) if len(options) == 1 else None
    return annotation


def _safe_loc(model: type[BaseModel], loc: Iterable[PathPart]) -> tuple[PathPart, ...]:
    """Show field names the model defines and list positions; hide every other name.

    Whether a text part is a field name is decided by where it sits in the data (the model it
    belongs to), never by what it says, so a custom key called ``goal`` is still ``<key>``.
    """
    out: list[PathPart] = []
    current: Any = model
    for part in loc:
        if isinstance(part, int):
            out.append(part)
            args = get_args(current)
            current = _unwrap(args[0]) if get_origin(current) in (list, tuple) and args else None
        elif isinstance(current, type) and issubclass(current, BaseModel):
            if part in current.model_fields:
                out.append(part)
                current = _unwrap(current.model_fields[part].annotation)
            else:
                out.append("<unknown>")
                current = None
        else:
            out.append("<key>")
            args = get_args(current)
            current = _unwrap(args[1]) if get_origin(current) is dict and len(args) == 2 else None
    return tuple(out)


def problems_from_validation(
    error: ValidationError, *, model: type[BaseModel], prefix: Iterable[PathPart] = ()
) -> tuple[Problem, ...]:
    """Turn a pydantic error into problems: rule names only, no input, no unknown names.

    Problems come out sorted by model field order and then path, code and message, so the order
    never depends on the order of keys in the input.
    """
    base = tuple(prefix)
    found: list[tuple[tuple[PathPart, ...], Problem]] = []
    for item in error.errors(include_input=False, include_url=False):
        kind = item["type"]
        ctx = item.get("ctx") or {}
        loc = _safe_loc(model, item["loc"]) + tuple(
            ctx.get("path", ()) if kind == "flow_value" else ()
        )
        path = join_path(base + loc)
        if kind == "flow_value":
            problem = Problem(str(ctx.get("code", "E_VALUE")), path, str(ctx["reason"]))
        elif kind == "extra_forbidden":
            problem = Problem("E_UNKNOWN_FIELD", path, "unknown field")
        elif kind == "missing":
            problem = Problem("E_VALUE", path, "required field is missing")
        elif kind == "flow_type":
            problem = Problem("E_TYPE", path, str(ctx["reason"]))
        elif _is_type_error(kind):
            problem = Problem("E_TYPE", path, f"wrong type ({kind})")
        else:
            problem = Problem("E_VALUE", path, f"value breaks rule {kind}")
        found.append((loc, problem))
    fields = list(model.model_fields)

    def rank(entry: tuple[tuple[PathPart, ...], Problem]) -> tuple[int, str, str, str]:
        first = entry[0][0] if entry[0] else None
        index = fields.index(first) if isinstance(first, str) and first in fields else len(fields)
        problem = entry[1]
        return (index, problem.path, problem.code, problem.message)

    return tuple(problem for _, problem in sorted(found, key=rank))


def flow_value_error(reason: str, *path: PathPart) -> PydanticCustomError:
    """A validator error that ``problems_from_validation`` reports as ``E_VALUE`` at ``path``.

    ``path`` must hold only names the model defines or ``<key>``, never input text.
    """
    return PydanticCustomError("flow_value", "{reason}", {"reason": reason, "path": path})


def flow_coded_error(code: str, reason: str, *path: PathPart) -> PydanticCustomError:
    """Like ``flow_value_error``, but reported under its own stable ``code`` (such as E_SANDBOX)."""
    return PydanticCustomError(
        "flow_value", "{reason}", {"reason": reason, "path": path, "code": code}
    )


def flow_type_error(reason: str) -> PydanticCustomError:
    """A validator error that ``problems_from_validation`` reports as ``E_TYPE``."""
    return PydanticCustomError("flow_type", "{reason}", {"reason": reason})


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
        out.append(_text(key, (*path, "<key>")))
        out.append(":")
        _emit(value[key], out, (*path, "<key>"), active)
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


_MONEY_TEXT = re.compile(r"[0-9]{1,30}(?:\.[0-9]{1,30})?")


def _money_in(value: object, info: ValidationInfo) -> object:
    """In saved JSON, money is plain decimal text; a JSON number is never money."""
    if info.mode != "json":
        return value
    if not isinstance(value, str):
        raise flow_type_error("money must be written as decimal text")
    if not _MONEY_TEXT.fullmatch(value):
        raise flow_value_error("money must be plain decimal text such as 5 or 0.10")
    return Decimal(value)


def _money_out(value: Decimal) -> Decimal:
    exponent = value.as_tuple().exponent
    plain = format(value, "f") if isinstance(exponent, int) and -30 <= exponent <= 30 else ""
    if value.is_signed() or not _MONEY_TEXT.fullmatch(plain):
        raise flow_value_error("money must be a plain non-negative decimal of at most 30+30 digits")
    return value


Money = Annotated[
    Decimal,
    Field(ge=0, allow_inf_nan=False),
    BeforeValidator(_money_in),
    AfterValidator(_money_out),
    PlainSerializer(lambda value: format(value, "f"), return_type=str, when_used="json"),
]
"""A non-negative decimal. Saved JSON always holds fixed-point text (``5``, ``5.0``, ``0.0000001``),
never an exponent form or a JSON number, so reloading text can never change a digest. Different
text for the same number (``5`` and ``5.0``) is kept: the exact text is what was approved."""


class Budget(FrozenModel):
    """Limits for a run. ``None`` means no limit; ``0`` means none allowed."""

    usd: Money | None = None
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


_EXPONENT = re.compile(r"[eE]([-+]?[0-9]+)\Z")


def float_is_exact(text: str) -> bool:
    """True if a decimal number's text is exactly the float it becomes.

    The exact decimal value of the text must equal ``Decimal(repr(float(text)))``, so nothing is
    rounded: ``0.1``, ``1.50`` and ``1e3`` pass; ``9007199254740993.0`` and
    ``0.1000000000000000055`` do not. Overflow, underflow to zero and exponents over six digits
    are refused before any decimal arithmetic. Signed zero is kept as written.
    """
    exponent = _EXPONENT.search(text)
    if exponent is not None and len(exponent.group(1).lstrip("+-").lstrip("0")) > 6:
        return False
    number = float(text)
    if not math.isfinite(number):
        return False
    if number == 0.0:
        return _SIGNIFICANT.search(re.split("[eE]", text)[0]) is None
    return Decimal(text) == Decimal(repr(number))


def _real(text: str) -> float:
    if not float_is_exact(text):
        raise _json_problem("number cannot be stored exactly")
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

    Duplicate keys (``E_JSON_DUPLICATE_KEY``), NaN, infinity (including ``1e999``), floats that
    would be rounded, invalid UTF-8 or Unicode, a byte-order mark, trailing data, integers over
    64 digits, input over ``max_bytes`` and nesting over ``MAX_DEPTH`` are all rejected with a
    ``FlowError`` that has no cause, no context and no input text.
    """
    if len(data) > max_bytes:
        raise _json_error("input is too large")
    problem: Problem | None = None
    value: JsonValue = None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = ""
        problem = Problem("E_JSON", "", "input is not valid UTF-8")
    if problem is None and not _nesting_ok(text):
        problem = Problem("E_JSON", "", "input is nested too deeply")
    if problem is None:
        try:
            value = json.loads(
                text,
                object_pairs_hook=_pairs,
                parse_int=_integer,
                parse_float=_real,
                parse_constant=_constant,
            )
        except _Reject as rejected:
            problem = rejected.problem
        except json.JSONDecodeError as exc:
            problem = Problem("E_JSON", "", f"invalid JSON at offset {exc.pos}")
    if problem is None and not _unicode_ok(value):
        problem = Problem("E_JSON", "", "text is not valid Unicode")
    if problem is not None:
        raise FlowError((problem,))
    return value


M = TypeVar("M", bound=BaseModel)


def load_model(cls: type[M], data: bytes, *, max_bytes: int = 1_048_576) -> M:
    """Reload a saved model from JSON bytes.

    Every ``load_json`` check runs first (duplicate keys, floats, size, nesting). Then Pydantic's
    strict JSON mode builds the model; money fields accept only decimal text, never a JSON number
    (strict JSON mode alone would turn ``5.5`` into a Decimal). Any problem is a ``FlowError``
    without cause, context or input text.
    """
    load_json(data, max_bytes=max_bytes)
    problems: tuple[Problem, ...] = ()
    model: M | None = None
    try:
        model = cls.model_validate_json(data, strict=True)
    except ValidationError as exc:
        problems = problems_from_validation(exc, model=cls)
    if model is None:
        raise FlowError(problems)
    return model
