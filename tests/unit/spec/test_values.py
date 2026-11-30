"""Strict values: canonical JSON, digests, errors, budgets and the strict JSON reader."""

from __future__ import annotations

import enum
import json
from decimal import Decimal

import pytest
from pydantic import ValidationError

from autobot_flow.spec.values import (
    Budget,
    CorruptHistory,
    FlowError,
    FrozenModel,
    JsonValue,
    Problem,
    canonical_json,
    digest,
    float_in_range,
    join_path,
    load_json,
    problems_from_validation,
)


def _nest(depth: int) -> JsonValue:
    value: JsonValue = 0
    for _ in range(depth):
        value = [value]
    return value


# --- canonical JSON and digests -------------------------------------------------------------


def test_digest_ignores_key_order_but_not_types() -> None:
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})
    assert len({digest(1), digest(True), digest("1"), digest(1.0)}) == 4


def test_digest_format() -> None:
    d = digest({"a": 1})
    assert d.startswith("sha256:")
    assert len(d) == len("sha256:") + 64
    assert set(d[7:]) <= set("0123456789abcdef")


def test_canonical_bytes_are_compact_sorted_utf8() -> None:
    e = "\N{LATIN SMALL LETTER E WITH ACUTE}"
    value: JsonValue = {"b": None, "a": [1, 2.5, e, True], e: {}}
    assert canonical_json(value) == f'{{"a":[1,2.5,"{e}",true],"b":null,"{e}":{{}}}}'.encode()
    assert canonical_json(e) == b'"\xc3\xa9"'


def test_keys_sort_by_code_point() -> None:
    assert canonical_json({"b": 1, "B": 2, "a": 3}) == b'{"B":2,"a":3,"b":1}'


def test_control_characters_are_escaped() -> None:
    assert canonical_json('a\nb\x00"\\') == b'"a\\nb\\u0000\\"\\\\"'


def test_unicode_is_not_normalized() -> None:
    composed, decomposed = "\N{LATIN SMALL LETTER E WITH ACUTE}", "e\N{COMBINING ACUTE ACCENT}"
    assert digest(composed) != digest(decomposed)
    assert digest({composed: 1}) != digest({decomposed: 1})
    assert digest("\N{ANGSTROM SIGN}") != digest(
        "\N{LATIN CAPITAL LETTER A WITH RING ABOVE}"
    )  # angstrom sign versus A with ring


def test_negative_zero_is_kept_distinct() -> None:
    # -0.0 and 0.0 compare equal in Python but are different bytes, so different digests.
    # A different digest can only make an approval fail to match, never match wrongly.
    assert canonical_json(-0.0) == b"-0.0"
    assert canonical_json(0.0) == b"0.0"
    assert digest(-0.0) != digest(0.0)


def test_float_and_int_forms_are_distinct() -> None:
    assert canonical_json(1) == b"1"
    assert canonical_json(1.0) == b"1.0"
    assert canonical_json(1e22) == b"1e+22"


@pytest.mark.parametrize(
    "bad",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        "\ud800",
        {"\udfff": 1},
        {1: "a"},
        {None: "a"},
        {("a",): 1},
        ("a", "b"),
        {"a"},
        b"bytes",
        Decimal("1.5"),
        object(),
    ],
)
def test_canonical_json_rejects_unstable_values(bad: object) -> None:
    with pytest.raises(FlowError) as e:
        canonical_json(bad)  # type: ignore[arg-type]
    assert e.value.problems


def test_canonical_json_rejects_subclasses() -> None:
    class Text(str):
        __slots__ = ()

    class Color(enum.IntEnum):
        RED = 1

    for bad in (Text("x"), Color.RED, {Text("k"): 1}):
        with pytest.raises(FlowError):
            canonical_json(bad)  # type: ignore[arg-type]


def test_canonical_json_rejects_cycles() -> None:
    loop: list[JsonValue] = []
    loop.append(loop)
    with pytest.raises(FlowError) as e:
        canonical_json(loop)
    assert "cycle" in e.value.problems[0].message
    table: dict[str, JsonValue] = {}
    table["me"] = table
    with pytest.raises(FlowError):
        canonical_json(table)


def test_shared_but_acyclic_values_are_fine() -> None:
    shared: JsonValue = [1]
    assert canonical_json([shared, shared]) == b"[[1],[1]]"


def test_nesting_limit_is_a_flow_error_not_recursion_error() -> None:
    assert canonical_json(_nest(64))
    with pytest.raises(FlowError) as e:
        canonical_json(_nest(65))
    assert "deeply" in e.value.problems[0].message
    with pytest.raises(FlowError):
        canonical_json(_nest(100_000))


def test_huge_integer_is_a_flow_error() -> None:
    with pytest.raises(FlowError):
        canonical_json(10**5000)


def test_problem_paths_point_at_the_bad_value() -> None:
    with pytest.raises(FlowError) as e:
        canonical_json({"a": [1, {"b": float("nan")}]})
    assert e.value.problems[0].path == "a[1].b"


def test_nested_change_changes_a_fresh_digest() -> None:
    class Holder(FrozenModel):
        data: dict[str, JsonValue]

    held = Holder(data={"a": {"b": [1, 2]}})
    before = digest(held.model_dump(mode="json"))
    assert before == digest(held.model_dump(mode="json"))
    inner = held.data["a"]
    assert isinstance(inner, dict)
    inner["b"] = [1, 3]  # frozen models still hold mutable dicts and lists
    assert digest(held.model_dump(mode="json")) != before
    assert not any("digest" in name for name in Holder.model_fields)
    assert not hasattr(held, "digest")


def test_money_becomes_a_string_in_json() -> None:
    dumped = Budget(usd=Decimal("0.10")).model_dump(mode="json")
    assert dumped["usd"] == "0.10"
    assert digest(dumped) != digest(Budget(usd=Decimal("0.1")).model_dump(mode="json"))


# --- errors -----------------------------------------------------------------------------------


def test_problem_is_frozen() -> None:
    p = Problem("E_X", "a.b", "msg")
    with pytest.raises(AttributeError):
        p.code = "E_Y"  # type: ignore[misc]
    assert (p.code, p.path, p.message) == ("E_X", "a.b", "msg")


def test_flow_error_text_and_shape() -> None:
    err = FlowError((Problem("E_A", "x", "one"), Problem("E_B", "", "two")))
    assert err.problems[1].code == "E_B"
    assert str(err) == "E_A at x: one; E_B: two"
    assert isinstance(err, Exception)


def test_flow_error_needs_a_problem() -> None:
    with pytest.raises(ValueError):
        FlowError(())


def test_corrupt_history_is_an_exception() -> None:
    assert issubclass(CorruptHistory, Exception)
    assert not issubclass(CorruptHistory, FlowError)


def test_join_path() -> None:
    assert join_path(()) == ""
    assert join_path(("rules", 0, "limit", "id")) == "rules[0].limit.id"
    assert join_path((0, "a")) == "[0].a"


# --- models -----------------------------------------------------------------------------------


class _Pair(FrozenModel):
    n: int
    s: str = "x"


def test_frozen_model_is_frozen_strict_and_closed() -> None:
    p = _Pair(n=1)
    with pytest.raises(ValidationError):
        p.n = 2  # type: ignore[misc]
    with pytest.raises(ValidationError):
        _Pair(n="1")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _Pair(n=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _Pair.model_validate({"n": 1, "extra": 2})


def test_problems_from_validation_codes_and_no_values() -> None:
    secret = "sk-test-SECRET-123"
    with pytest.raises(ValidationError) as e:
        _Pair.model_validate({"n": secret, "extra": secret})
    problems = problems_from_validation(e.value)
    assert [(p.code, p.path) for p in problems] == [("E_TYPE", "n"), ("E_UNKNOWN_FIELD", "extra")]
    assert secret not in repr(problems)
    with pytest.raises(ValidationError) as e2:
        _Pair.model_validate({})
    assert problems_from_validation(e2.value)[0].code == "E_VALUE"


def test_problems_from_validation_prefix() -> None:
    with pytest.raises(ValidationError) as e:
        Budget.model_validate({"actions": -1})
    (problem,) = problems_from_validation(e.value, prefix=("budget",))
    assert (problem.code, problem.path) == ("E_VALUE", "budget.actions")


def test_budget_defaults_and_zero() -> None:
    assert Budget().model_dump() == {
        "usd": None,
        "minutes": None,
        "tokens": None,
        "model_calls": None,
        "actions": None,
    }
    zero = Budget(usd=Decimal(0), minutes=0, tokens=0, model_calls=0, actions=0)
    assert zero.actions == 0
    assert zero.usd == Decimal(0)


@pytest.mark.parametrize(
    "field,bad",
    [
        ("usd", Decimal("-0.01")),
        ("usd", Decimal("NaN")),
        ("usd", Decimal("Infinity")),
        ("usd", 0.1),
        ("usd", "5"),
        ("usd", True),
        ("minutes", -1),
        ("minutes", True),
        ("minutes", 1.5),
        ("tokens", "5"),
        ("model_calls", -1),
        ("actions", False),
    ],
)
def test_budget_rejects_bad_values(field: str, bad: object) -> None:
    with pytest.raises(ValidationError):
        Budget(**{field: bad})  # type: ignore[arg-type]


# --- strict JSON ------------------------------------------------------------------------------


def _code(data: bytes, **kw: int) -> str:
    with pytest.raises(FlowError) as e:
        load_json(data, **kw)
    assert len(e.value.problems) == 1
    return e.value.problems[0].code


def test_load_json_reads_values() -> None:
    text = '{"a": [1, 2.5, "x", null, true, {"b": []}], "c": -0.0, "d": 1E2}'
    assert load_json(text.encode()) == json.loads(text)
    assert load_json(b" 7 ") == 7
    assert load_json(b'"\\u00e9"') == "\N{LATIN SMALL LETTER E WITH ACUTE}"


@pytest.mark.parametrize(
    "text",
    [
        '{"effect": "change", "effect": "pure"}',
        '{"a": {"x": 1, "y": 2, "x": 3}}',
        '[{"k": 1, "k": 1}]',
        '{"a": 1, "\\u0061": 2}',
        '{"e\\u0301": 1, "e\N{COMBINING ACUTE ACCENT}": 2}',
    ],
)
def test_duplicate_keys_are_rejected_at_every_level(text: str) -> None:
    assert _code(text.encode()) == "E_JSON_DUPLICATE_KEY"


def test_similar_but_different_keys_are_not_duplicates() -> None:
    assert load_json(
        '{"\N{LATIN SMALL LETTER E WITH ACUTE}": 1, "e\N{COMBINING ACUTE ACCENT}": 2}'.encode()
    ) == {"\N{LATIN SMALL LETTER E WITH ACUTE}": 1, "e\N{COMBINING ACUTE ACCENT}": 2}
    assert load_json(b'{"a": 1, "A": 2, "a ": 3}') == {"a": 1, "A": 2, "a ": 3}


@pytest.mark.parametrize(
    "data",
    [
        b"NaN",
        b"[Infinity]",
        b'{"a": -Infinity}',
        b"1e999",
        b"[-1e999]",
        b"1e-999",
        b"[0.000e0, 1e-400]",
        b"-5E-9999",
        b"\xff\xfe",
        b'"\xc3"',
        b'"\\ud800"',
        b'{"\\udfff": 1}',
        b'["a", ["\\ud83d"]]',
        b"\xef\xbb\xbf[]",
        b"",
        b"   ",
        b"{",
        b"[1,]",
        b"{'a': 1}",
        b"[1] [2]",
        b"01",
        b"\x00",
    ],
)
def test_load_json_rejects_bad_input_as_flow_error(data: bytes) -> None:
    assert _code(data) == "E_JSON"


def test_real_zero_and_small_numbers_are_kept() -> None:
    assert load_json(b"[0.0, 0e5, -0.0, 0.000, 1e-300, 5e-324]") == [
        0.0,
        0.0,
        -0.0,
        0.0,
        1e-300,
        5e-324,
    ]


def test_float_in_range() -> None:
    assert float_in_range("1.5")
    assert float_in_range("0.0e+10")
    assert not float_in_range("1e999")
    assert not float_in_range("-1e999")
    assert not float_in_range("1e-999")


def test_valid_surrogate_pair_is_fine() -> None:
    assert load_json(b'"\\ud83d\\ude00"') == "\U0001f600"


def test_long_integers_are_rejected_not_crashed() -> None:
    assert load_json(b"1" * 64) == int("1" * 64)
    assert _code(b"1" * 65) == "E_JSON"
    assert _code(b"[" + b"9" * 5000 + b"]") == "E_JSON"
    assert _code(b"-" + b"9" * 100_000) == "E_JSON"


def test_size_limit() -> None:
    assert load_json(b"[" + b" " * 10 + b"]", max_bytes=12) == []
    assert _code(b"[" + b" " * 11 + b"]", max_bytes=12) == "E_JSON"
    assert _code(b"[" + b"0," * 600_000 + b"0]") == "E_JSON"


def test_json_nesting_limit() -> None:
    assert load_json(b"[" * 64 + b"]" * 64)
    assert _code(b"[" * 65 + b"]" * 65) == "E_JSON"
    assert _code(b"[" * 100_000, max_bytes=200_000) == "E_JSON"
    assert _code(b'{"a":' * 65 + b"1" + b"}" * 65) == "E_JSON"


def test_brackets_inside_strings_do_not_count_as_nesting() -> None:
    text = '["' + "[" * 500 + '\\"' + "{" * 500 + '"]'
    assert load_json(text.encode()) == ["[" * 500 + '"' + "{" * 500]


def test_json_errors_never_contain_the_input() -> None:
    secret = "sk-test-SECRET-123"
    for data in (
        f'{{"token": "{secret}", '.encode(),
        f'{{"{secret}": 1, "{secret}": 2}}'.encode(),
        f'{{"a": "{secret}\\ud800"}}'.encode(),
        f'["{secret}", NaN]'.encode(),
    ):
        with pytest.raises(FlowError) as e:
            load_json(data)
        assert secret not in str(e.value)
        assert secret not in repr(e.value.problems)
        assert e.value.__cause__ is None
        assert e.value.__suppress_context__ or e.value.__context__ is None
