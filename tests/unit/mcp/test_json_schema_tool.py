import asyncio

import pytest
from pydantic import BaseModel

from autobot_flow.actions.tools import ArgumentError, Tool, validate_arguments

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "n": {"type": "integer", "default": 3}},
    "required": ["title"],
}


class _Unused(BaseModel):
    pass


def test_valid_arguments_pass_unchanged_and_defaults_are_not_added() -> None:
    assert validate_arguments(SCHEMA, {"title": "x"}) == {"title": "x"}


def test_missing_wrong_type_and_extra_arguments_are_rejected() -> None:
    for bad in ({}, {"title": 1}, {"title": "x", "other": 1}, ["x"], "x", None):
        with pytest.raises(ArgumentError) as caught:
            validate_arguments(SCHEMA, bad)
        assert caught.value.problems


def test_server_that_allows_extra_properties_keeps_its_choice() -> None:
    open_schema = {**SCHEMA, "additionalProperties": True}
    assert validate_arguments(open_schema, {"title": "x", "other": 1})["other"] == 1


def test_composed_schemas_are_not_closed() -> None:
    schema = {"type": "object", "allOf": [{"properties": {"a": {"type": "string"}}}]}
    assert validate_arguments(schema, {"a": "x"}) == {"a": "x"}


def test_schema_without_properties_is_not_closed() -> None:
    assert validate_arguments({"type": "object"}, {"a": 1}) == {"a": 1}


def test_problem_list_is_short_and_bounded() -> None:
    schema = {"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(30)}}
    with pytest.raises(ArgumentError) as caught:
        validate_arguments(schema, {f"p{i}": 1 for i in range(30)})
    assert len(caught.value.problems) == 8
    assert all(len(p) <= 200 for p in caught.value.problems)


def test_long_messages_are_cut() -> None:
    schema = {"type": "object", "properties": {"a": {"const": "y" * 500}}}
    with pytest.raises(ArgumentError) as caught:
        validate_arguments(schema, {"a": "x" * 500})
    assert len(caught.value.problems[0]) == 200


def test_json_schema_tool_calls_its_function_with_the_arguments() -> None:
    seen: list[dict[str, object]] = []

    async def invoke(**arguments: object) -> dict[str, bool]:
        seen.append(arguments)
        return {"ok": True}

    t = Tool("mcp.s.t", "d", "change", "high", _Unused, invoke, json_schema=SCHEMA, origin="mcp:s")
    assert t.schema == SCHEMA
    assert t.parse({"title": "x"}) == {"title": "x"}
    assert asyncio.run(t.call({"title": "x", "weird-key": 1})) == {"ok": True}
    assert seen == [{"title": "x", "weird-key": 1}]


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"a": {"$ref": "http://127.0.0.1:9/x.json"}}},
        {"type": "object", "properties": {"a": {"$ref": "file:///etc/hosts"}}},
        {"$ref": "http://127.0.0.1:9/x.json"},
        {"type": "bogus"},
    ],
)
def test_hostile_schemas_become_argument_errors_without_fetching(
    schema: dict[str, object],
) -> None:
    with pytest.raises(ArgumentError) as caught:
        validate_arguments(schema, {"a": 1})  # type: ignore[arg-type]
    assert caught.value.problems and "can't be used" in caught.value.problems[0]
