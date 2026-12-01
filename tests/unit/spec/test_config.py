"""Strict configuration: YAML reading, prose goals, typed safety settings and error hygiene."""

from __future__ import annotations

import os
import re
import traceback
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from autobot_flow.spec.config import Budget, Verification, WorkflowConfig, load_config, load_yaml
from autobot_flow.spec.values import FlowError, digest

SECRET = "sk-test-" + "SECRET-123"
MIB = 1_048_576
Write = Callable[[str, str | bytes], Path]


def _config_error(path: Path) -> FlowError:
    with pytest.raises(FlowError) as e:
        load_config(path)
    return e.value


def _yaml_error(path: Path) -> FlowError:
    with pytest.raises(FlowError) as e:
        load_yaml(path)
    return e.value


# --- the smallest configs ---------------------------------------------------------------------


def test_goal_only_defaults(write: Write) -> None:
    c = load_config(write("autobot.yaml", "goal: Sort the reports"))
    assert (c.version, c.autonomy, c.on_expired) == (1, "semi-autonomous", "warn")
    assert (c.amendments, c.name, c.goal) == ("auto", "flowdir", "Sort the reports")
    assert c.budget == Budget()
    assert c.verification == Verification(allow_model_checks=False)
    assert (c.inputs, c.outputs, c.evaluation, c.models) == ({}, {}, [], {})
    assert (c.labels, c.reads, c.rules, c.scenarios) == ({}, [], [], [])


def test_windows_line_endings_in_prose_are_converted(write: Write) -> None:
    assert load_config(write("flow.md", b"Line one.\r\nLine two.\r\n")).goal == (
        "Line one.\nLine two."
    )


def test_prose_file_is_the_goal(write: Write) -> None:
    assert load_config(write("flow.md", "Sort reports.\n")).goal == "Sort reports."
    assert load_config(write("notes.TXT", "\ufeffLine one.\n\nLine two.\n\n")).goal == (
        "Line one.\n\nLine two."
    )


def test_prose_name_defaults_to_the_folder(write: Write) -> None:
    assert load_config(write("flow.md", "Do it.")).name == "flowdir"


@pytest.mark.parametrize("name", ["flow.md", "flow.txt"])
def test_empty_prose_is_a_config_error(write: Write, name: str) -> None:
    for body in ("", "  \n\t\n"):
        assert _config_error(write(name, body)).problems[0].code == "E_CONFIG"


def test_prose_with_control_characters_is_rejected(write: Write) -> None:
    err = _config_error(write("flow.md", "Sort\x00 reports"))
    assert err.problems[0].code == "E_CONFIG"


def test_prose_must_be_utf8(write: Write) -> None:
    assert _config_error(write("flow.md", b"Sort \xff reports")).problems[0].code == "E_CONFIG"


def test_full_example_loads(write: Write) -> None:
    text = """
version: 1
name: support-triage
goal: Read new support emails, draft replies, and create tickets when needed.
inputs:  { emails: "Unread messages in the support inbox" }
outputs: { drafts: "One draft reply per answerable email" }
evaluation:
  - Every factual statement cites a help article.
  - Anything about refunds goes to a person.
autonomy: semi-autonomous
budget: { usd: 5, minutes: 30 }
models: { default: "anthropic:<model-id>", reviewer: "openai:<model-id>" }
reads:
  - { action: email.list, when: { mailbox: "support@example.com" } }
rules:
  - id: create-support-tickets
    action: ticket.create
    effect: allow
    when: { project: SUPPORT }
    limit: { id: daily-tickets, count: 50, per: day }
  - { action: email.send, effect: deny }
verification: { allow_model_checks: false }
amendments: ask
on_expired: stop
scenarios: [refund-email]
"""
    c = load_config(write("autobot.yaml", text))
    assert c.name == "support-triage"
    assert c.budget == Budget(usd=Decimal(5), minutes=30)
    assert c.rules[1] == {"action": "email.send", "effect": "deny"}
    assert c.reads[0] == {"action": "email.list", "when": {"mailbox": "support@example.com"}}
    assert (c.amendments, c.on_expired, c.scenarios) == ("ask", "stop", ["refund-email"])
    assert c.evaluation[1] == "Anything about refunds goes to a person."


def test_config_is_frozen(write: Write) -> None:
    c = load_config(write("autobot.yaml", "goal: x"))
    with pytest.raises(ValidationError):
        c.goal = "y"  # type: ignore[misc]


def test_digest_ignores_file_layout_but_sees_content(write: Write) -> None:
    a = load_config(write("a.yaml", "goal: x\nbudget: {usd: 5, actions: 3}\n# note\n"))
    b = load_config(write("b.yml", "budget: {actions: 3, usd: '5'}\ngoal: x\n"))
    c = load_config(write("c.yaml", "budget: {actions: 4, usd: '5'}\ngoal: x\n"))
    assert digest(a.model_dump(mode="json")) == digest(b.model_dump(mode="json"))
    assert digest(a.model_dump(mode="json")) != digest(c.model_dump(mode="json"))


# --- the brief's cases ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,code",
    [
        ("goal: x\ngoal: y", "E_YAML_DUPLICATE_KEY"),
        ("goal: x\nautonmy: supervised", "E_UNKNOWN_FIELD"),
        ("goal: x\nautonomy: NO", "E_TYPE"),
        ("goal: x\nbudget: {actions: '5'}", "E_TYPE"),
        ("goal: x\nbudget: {actions: -1}", "E_VALUE"),
        ("goal: !!python/object:os.system x", "E_YAML"),
        ("goal: &a x\nname: *a", "E_YAML"),
        ("goal: ''", "E_VALUE"),
        ("goal: '  '", "E_VALUE"),
        ("name: x", "E_VALUE"),
        ("goal:", "E_TYPE"),
        ("goal: 5", "E_TYPE"),
        ("goal: yes", "E_TYPE"),
    ],
)
def test_unsafe_or_unclear_yaml_is_rejected(write: Write, text: str, code: str) -> None:
    assert _config_error(write("autobot.yaml", text)).problems[0].code == code


def test_money(write: Write) -> None:
    def usd(raw: str) -> Decimal | None:
        return load_config(write("autobot.yaml", f"goal: x\nbudget: {{usd: {raw}}}")).budget.usd

    assert usd("5") == Decimal(5)
    assert usd('"0.10"') == Decimal("0.10")
    assert str(usd('"0.10"')) == "0.10"
    assert usd("0") == Decimal(0)
    assert usd('"0"') == Decimal(0)
    assert usd("null") is None
    assert usd("~") is None


@pytest.mark.parametrize(
    "raw,code",
    [
        ("0.1", "E_TYPE"),
        ("1.5e+3", "E_TYPE"),
        ("true", "E_TYPE"),
        ("[1]", "E_TYPE"),
        ("-1", "E_VALUE"),
        ('"-1"', "E_VALUE"),
        ('"abc"', "E_VALUE"),
        ('""', "E_VALUE"),
        ('"NaN"', "E_VALUE"),
        ('"Infinity"', "E_VALUE"),
        ('"1e3"', "E_VALUE"),
        ('" 5"', "E_VALUE"),
        ('"1_0"', "E_VALUE"),
        ('"5."', "E_VALUE"),
        ('"' + "9" * 31 + '"', "E_VALUE"),
    ],
)
def test_bad_money(write: Write, raw: str, code: str) -> None:
    err = _config_error(write("autobot.yaml", f"goal: x\nbudget: {{usd: {raw}}}"))
    assert [(p.code, p.path) for p in err.problems] == [(code, "budget.usd")]


@pytest.mark.parametrize(
    "line,code",
    [
        ("minutes: -1", "E_VALUE"),
        ("tokens: -5", "E_VALUE"),
        ("model_calls: true", "E_TYPE"),
        ("actions: 1.5", "E_TYPE"),
        ("actions: '5'", "E_TYPE"),
        ("tokns: 5", "E_UNKNOWN_FIELD"),
    ],
)
def test_bad_budget_fields(write: Write, line: str, code: str) -> None:
    err = _config_error(write("autobot.yaml", f"goal: x\nbudget: {{{line}}}"))
    assert err.problems[0].code == code
    expected = "<unknown>" if code == "E_UNKNOWN_FIELD" else line.split(":")[0]
    assert err.problems[0].path == "budget." + expected


def test_zero_budget_means_none_allowed(write: Write) -> None:
    text = "goal: x\nbudget: {usd: 0, minutes: 0, tokens: 0, model_calls: 0, actions: 0}"
    b = load_config(write("autobot.yaml", text)).budget
    assert (b.usd, b.minutes, b.tokens, b.model_calls, b.actions) == (Decimal(0), 0, 0, 0, 0)


# --- named fields -----------------------------------------------------------------------------


@pytest.mark.parametrize("label", ["supervised", "semi-autonomous", "fully-autonomous"])
def test_builtin_autonomy_labels(write: Write, label: str) -> None:
    assert load_config(write("autobot.yaml", f"goal: x\nautonomy: {label}")).autonomy == label


def test_custom_autonomy_label_must_be_defined(write: Write) -> None:
    ok = "goal: x\nautonomy: careful\nlabels: {careful: {low: ask, high: ask}}"
    assert load_config(write("autobot.yaml", ok)).autonomy == "careful"
    err = _config_error(write("autobot.yaml", "goal: x\nautonomy: careful"))
    assert [(p.code, p.path) for p in err.problems] == [("E_VALUE", "autonomy")]
    err = _config_error(write("autobot.yaml", "goal: x\nautonomy: Supervised"))
    assert err.problems[0].path == "autonomy"


def test_custom_label_cannot_redefine_a_builtin(write: Write) -> None:
    err = _config_error(write("autobot.yaml", "goal: x\nlabels: {supervised: {low: run}}"))
    assert [(p.code, p.path) for p in err.problems] == [("E_VALUE", "labels.<key>")]


@pytest.mark.parametrize(
    "line,code,path",
    [
        ("version: 2", "E_VALUE", "version"),
        ("version: 0", "E_VALUE", "version"),
        ("version: '1'", "E_TYPE", "version"),
        ("version: true", "E_TYPE", "version"),
        ("version: 1.0", "E_TYPE", "version"),
        ("amendments: sometimes", "E_VALUE", "amendments"),
        ("amendments: on", "E_TYPE", "amendments"),
        ("on_expired: ignore", "E_VALUE", "on_expired"),
        ("on_expired: no", "E_TYPE", "on_expired"),
        ("name: ''", "E_VALUE", "name"),
        ("name: 5", "E_TYPE", "name"),
        ("autonomy: off", "E_TYPE", "autonomy"),
        ("inputs: {emails: 5}", "E_TYPE", "inputs.<key>"),
        ("inputs: [a]", "E_TYPE", "inputs"),
        ("models: {default: true}", "E_TYPE", "models.<key>"),
        ("evaluation: [a, 5]", "E_TYPE", "evaluation[1]"),
        ("evaluation: a", "E_TYPE", "evaluation"),
        ("rules: {a: 1}", "E_TYPE", "rules"),
        ("reads: x", "E_TYPE", "reads"),
        ("labels: [a]", "E_TYPE", "labels"),
        ("scenarios: [1]", "E_TYPE", "scenarios[0]"),
        ("verification: {allow_model_checks: 'yes'}", "E_TYPE", "verification.allow_model_checks"),
        ("verification: {allow: true}", "E_UNKNOWN_FIELD", "verification.<unknown>"),
        ("verification: true", "E_TYPE", "verification"),
        ("budget: 5", "E_TYPE", "budget"),
    ],
)
def test_field_errors(write: Write, line: str, code: str, path: str) -> None:
    err = _config_error(write("autobot.yaml", f"goal: x\n{line}"))
    assert [(p.code, p.path) for p in err.problems] == [(code, path)]


def test_problems_come_in_stable_field_order(write: Write) -> None:
    text = "goal: x\nzzz: 1\nbudget: {actions: -1}\nversion: 3\nname: ''\naaa: 2"
    first = _config_error(write("autobot.yaml", text))
    second = _config_error(write("autobot.yaml", text))
    assert first.problems == second.problems
    # model fields in declaration order, then unknown fields
    assert [p.path for p in first.problems] == [
        "version",
        "name",
        "budget.actions",
        "<unknown>",
        "<unknown>",
    ]


def test_autonomy_label_check_runs_once_the_fields_are_valid(write: Write) -> None:
    err = _config_error(write("autobot.yaml", "goal: x\nautonomy: nope\nbudget: {actions: -1}"))
    assert [p.path for p in err.problems] == ["budget.actions"]


def test_reads_and_rules_stay_json_for_now(write: Write) -> None:
    text = "goal: x\nreads: [1, a, {b: [null, 2.5]}]\nrules: [[], {c: true}]"
    c = load_config(write("autobot.yaml", text))
    assert c.reads == [1, "a", {"b": [None, 2.5]}]
    assert c.rules == [[], {"c": True}]


def test_goal_keeps_folded_text(write: Write) -> None:
    c = load_config(write("autobot.yaml", "goal: >\n  Read mail,\n  then reply.\n"))
    assert c.goal == "Read mail, then reply.\n"


def test_goal_with_control_character_is_rejected(write: Write) -> None:
    err = _config_error(write("autobot.yaml", 'goal: "a\\x00b"'))
    assert (err.problems[0].code, err.problems[0].path) == ("E_VALUE", "goal")


def test_top_level_must_be_a_mapping(write: Write) -> None:
    for body in ("- a\n- b", "just text", "5"):
        err = _config_error(write("autobot.yaml", body))
        assert (err.problems[0].code, err.problems[0].path) == ("E_TYPE", "")


# --- files ------------------------------------------------------------------------------------


@pytest.mark.parametrize("body", ["", "  \n", "# only a comment\n", "---\n", "null\n", "~"])
def test_empty_yaml_is_a_config_error(write: Write, body: str) -> None:
    assert _config_error(write("autobot.yaml", body)).problems[0].code == "E_CONFIG"


def test_size_limit(write: Write) -> None:
    head = b"goal: x\n# "
    exact = write("a.yaml", head + b"." * (MIB - len(head)))
    assert exact.stat().st_size == MIB
    assert load_config(exact).goal == "x"
    over = write("b.yaml", head + b"." * (MIB - len(head) + 1))
    assert _config_error(over).problems[0].code == "E_CONFIG"
    assert _config_error(write("c.md", b"x" * (MIB + 1))).problems[0].code == "E_CONFIG"


def test_unreadable_files(write: Write, tmp_path: Path) -> None:
    assert _config_error(tmp_path / "missing.yaml").problems[0].code == "E_CONFIG"
    folder = tmp_path / "folder.yaml"
    folder.mkdir()
    assert _config_error(folder).problems[0].code == "E_CONFIG"
    assert _yaml_error(folder).problems[0].code == "E_CONFIG"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs POSIX named pipes")
def test_named_pipe_is_refused_without_blocking(tmp_path: Path) -> None:
    pipe = tmp_path / "pipe.yaml"
    os.mkfifo(pipe)
    assert _config_error(pipe).problems[0].code == "E_CONFIG"


def test_unsupported_suffix(write: Write) -> None:
    assert _config_error(write("autobot.json", '{"goal": "x"}')).problems[0].code == "E_CONFIG"
    assert _config_error(write("autobot", "goal: x")).problems[0].code == "E_CONFIG"


def test_utf8_handling(write: Write) -> None:
    assert load_config(write("a.yaml", b"\xef\xbb\xbfgoal: caf\xc3\xa9")).goal == "caf\u00e9"
    assert _yaml_error(write("b.yaml", b"goal: caf\xe9")).problems[0].code == "E_YAML"
    assert _yaml_error(write("c.yaml", b"goal: \xff\xfe")).problems[0].code == "E_YAML"
    # only one byte-order mark is removed; a second one is never silently accepted as nothing
    twice = write("d.yaml", b"\xef\xbb\xbf\xef\xbb\xbfgoal: x")
    with pytest.raises(FlowError):
        load_config(twice)


# --- YAML meaning -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "scalar",
    [
        "010",
        "0x10",
        "0b101",
        "1_000",
        "1:30",
        "12:30:45",
        "1:30.5",
        "+0x1f",
        "00",
        "-010",
        "2026-11-30",
        "2026-11-30 10:20:30",
        "2026-11-30T10:20:30Z",
        ".inf",
        "-.inf",
        ".nan",
        ".Inf",
        "1.0e+999",
        "1.5e-999",
        "-1.5e-999",
        "1.",
        "1_0.5",
        "<<",
        "=",
        "1" * 65,
        "-" + "1" * 65,
        "1" * 5000,
    ],
)
def test_unclear_yaml_scalars_are_rejected(write: Write, scalar: str) -> None:
    err = _yaml_error(write("a.yaml", f"key: {scalar}\n"))
    assert [p.code for p in err.problems] == ["E_YAML"]
    err = _yaml_error(write("b.yaml", f"- {scalar}\n"))
    assert err.problems[0].code == "E_YAML"
    err = _yaml_error(write("c.yaml", f"key: [{scalar}]\n"))
    assert err.problems[0].code == "E_YAML"
    err = _yaml_error(write("d.yaml", f"{scalar}: value\n"))
    assert err.problems[0].code == "E_YAML"


@pytest.mark.parametrize(
    "scalar",
    [
        "010",
        "0x10",
        "1_000",
        "1:30",
        "2026-11-30",
        ".inf",
        "<<",
        "NO",
        "1" * 5000,
        "1.0e+999",
        "!!int 5",
        "&a b",
        "*a",
        "5",
    ],
)
def test_quoted_values_stay_text(write: Write, scalar: str) -> None:
    for quote in ('"', "'"):
        loaded = load_yaml(write("a.yaml", f"key: {quote}{scalar}{quote}\n"))
        assert loaded == {"key": scalar}
    block = load_yaml(write("b.yaml", f"key: |\n  {scalar}\n  more\n"))
    assert block == {"key": f"{scalar}\nmore\n"}
    folded = load_yaml(write("c.yaml", f"key: >-\n  {scalar}\n"))
    assert folded == {"key": scalar}


def test_text_that_only_looks_like_yaml_syntax_is_fine(write: Write) -> None:
    text = (
        "a: fish & chips\nb: 'say !hello *world'\nc: x # trailing comment\nd: 12:30pm\ne: 1.2.3\n"
    )
    assert load_yaml(write("a.yaml", text)) == {
        "a": "fish & chips",
        "b": "say !hello *world",
        "c": "x",
        "d": "12:30pm",
        "e": "1.2.3",
    }
    assert load_yaml(write("b.yaml", "a: 1e\nb: 0.5\nc: -1.5e+3\nd: +7\ne: .5\n")) == {
        "a": "1e",
        "b": 0.5,
        "c": -1500.0,
        "d": 7,
        "e": 0.5,
    }


def test_ordinary_decimal_numbers_and_literals_load(write: Write) -> None:
    text = (
        "a: 0\nb: -12\nc: 1" + "0" * 63 + "\nd: ~\ne: null\nf:\ng: true\nh: False\ni: yes\nj: off\n"
    )
    loaded = load_yaml(write("a.yaml", text))
    assert loaded == {
        "a": 0,
        "b": -12,
        "c": int("1" + "0" * 63),
        "d": None,
        "e": None,
        "f": None,
        "g": True,
        "h": False,
        "i": True,
        "j": False,
    }


@pytest.mark.parametrize(
    "text",
    [
        "a: !!str x",
        "a: !!int 5",
        "a: !custom x",
        "a: !!binary aGk=",
        "!!map {a: 1}",
        "a: !!set {b}",
        "a: !<tag:yaml.org,2002:str> x",
        "&a goal: x",
        "a: &a x",
        "a: &a [1]\nb: *a",
        "a: *b",
        "a: &a x\nb: *a",
        "? &k a\n: 1",
        "%YAML 1.1\n---\na: 1",
        "%TAG ! tag:example.com,2000:\n---\na: 1",
        "a: 1\n---\nb: 2",
        "---\na: 1\n---\n",
        "a: 1\n...\n---\nb: 2",
        "a: [unclosed",
        "a: {b: 1",
        "a: 'unterminated",
        "a:\n\t- tab",
        "a: b: c",
        "a: \x07",
        "a: \x00",
        "a: \ufffe",
        'a: "\\ud800"',
        'a: "\\udfff"',
        '"\\ud800": 1',
        "a: |\n  ok\n bad",
    ],
)
def test_other_unsafe_or_broken_yaml(write: Write, text: str) -> None:
    err = _yaml_error(write("a.yaml", text))
    assert [p.code for p in err.problems] == ["E_YAML"]


def test_yaml_problem_names_the_line(write: Write) -> None:
    err = _yaml_error(write("a.yaml", "a: 1\nb: 0x10\n"))
    assert "line 2" in err.problems[0].message


def test_non_text_keys_are_type_errors(write: Write) -> None:
    for key in ("1", "-5", "1.5", "true", "No", "~", "null", "yes"):
        err = _yaml_error(write("a.yaml", f"{key}: x\n"))
        assert [(p.code, p.path) for p in err.problems] == [("E_TYPE", "")]
    err = _yaml_error(write("b.yaml", "a:\n  1: x\n"))
    assert [(p.code, p.path) for p in err.problems] == [("E_TYPE", "<key>")]
    for text in ("? [a, b]\n: x", "? {a: b}\n: x", "? - a\n: x"):
        err = _yaml_error(write("c.yaml", text))
        assert err.problems[0].code == "E_TYPE"
    assert load_yaml(write("d.yaml", "'1': x\n\"true\": y\n")) == {"1": "x", "true": "y"}


@pytest.mark.parametrize(
    "text,path",
    [
        ("a: 1\na: 2", "<key>"),
        ("a: 1\n'a': 2", "<key>"),
        ('a: 1\n"a": 2', "<key>"),
        ("{a: 1, a: 2}", "<key>"),
        ("b:\n  c: 1\n  c: 2", "<key>.<key>"),
        ("b:\n  - x: 1\n    x: 2", "<key>[0].<key>"),
        ("b:\n  - 1\n  - {x: 1, y: {z: 1, z: 2}}", "<key>[1].<key>.<key>"),
    ],
)
def test_duplicate_keys_at_every_level(write: Write, text: str, path: str) -> None:
    err = _yaml_error(write("a.yaml", text))
    assert [(p.code, p.path) for p in err.problems] == [("E_YAML_DUPLICATE_KEY", path)]


def test_similar_keys_are_not_duplicates(write: Write) -> None:
    text = 'a: 1\nA: 2\n\'a \': 3\n"\u00e9": 4\n"e\u0301": 5\n'
    assert len(load_yaml(write("a.yaml", text))) == 5  # type: ignore[arg-type]


def test_nesting_limit(write: Write) -> None:
    assert load_yaml(write("a.yaml", "[" * 64 + "]" * 64))
    for name, text in (
        ("flow", "[" * 65 + "]" * 65),
        ("flow-deep", "[" * 100_000),
        ("maps", "{a: " * 65 + "1" + "}" * 65),
        ("block", "".join("  " * i + "a:\n" for i in range(65)) + "  " * 65 + "b: 1\n"),
        ("seq", "".join("  " * i + "-\n" for i in range(70))),
    ):
        err = _yaml_error(write(f"{name}.yaml", text))
        assert err.problems[0].code == "E_YAML", name
        assert "deeply" in err.problems[0].message, name
    block = "".join("  " * i + "a:\n" for i in range(63)) + "  " * 63 + "b: 1\n"
    assert load_yaml(write("ok.yaml", block))


def test_multiline_flow_and_comments_load(write: Write) -> None:
    text = "# header\nrules:\n  - id: a   # why\n    when: {x: [1, 2]}\n\n"
    assert load_yaml(write("a.yaml", text)) == {"rules": [{"id": "a", "when": {"x": [1, 2]}}]}


# --- no leaked values -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        f"goal: x\nautonomy: {SECRET}",
        f"goal: x\nversion: {SECRET}",
        f"goal: x\nbudget: {{actions: {SECRET}}}",
        f"goal: x\nbudget: {{usd: '{SECRET}'}}",
        f"goal: x\nbudget: {{usd: {SECRET}}}",
        f"goal: x\nmodels: {{default: [{SECRET}]}}",
        f"goal: x\nverification: {{allow_model_checks: {SECRET}}}",
        f"goal: [{SECRET}]",
        f"goal: x\nlabels: {SECRET}",
        f"goal: x\nrules: {SECRET}",
        f"goal: {{a: {SECRET}",
        f"goal: x\ngoal: {SECRET}",
        f"goal: &{SECRET} x",
        f"goal: !{SECRET} x",
        f"goal: x\nkey: 1_000 # {SECRET}\nother: 0x10",
        f"goal: {SECRET}\nother: 0x10",
        f"- {SECRET}",
        f"goal: x\nname: {SECRET}\nname: y",
        f"goal: |\n  {SECRET}\n bad",
        f"goal: '{SECRET}\u0000'",
    ],
)
def test_errors_never_leak_config_values(write: Write, text: str) -> None:
    err = _config_error(write("autobot.yaml", text))
    shown = "\n".join(
        [str(err), repr(err), repr(err.problems), "".join(traceback.format_exception(err))]
    )
    assert SECRET not in shown
    assert err.__cause__ is None
    assert err.__context__ is None or err.__suppress_context__


def test_prose_and_yaml_read_errors_do_not_chain(write: Write) -> None:
    for name, body in (("a.yaml", b"goal: \xff"), ("b.md", b"\xff")):
        err = _config_error(write(name, body))
        assert err.__cause__ is None
        assert err.__context__ is None or err.__suppress_context__


def test_validation_error_is_not_exposed_through_the_chain(write: Write) -> None:
    err = _config_error(write("autobot.yaml", f"goal: x\nautonomy: {SECRET}"))
    assert "pydantic" not in "".join(traceback.format_exception(err)).lower()


def test_workflow_config_can_be_built_directly() -> None:
    c = WorkflowConfig(goal="x")
    assert c.name == "workflow"
    with pytest.raises(ValidationError):
        WorkflowConfig(goal="x", autonomy="nope")
    assert WorkflowConfig(goal="x", budget={"actions": 1}).budget.actions == 1  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        WorkflowConfig(goal="x", budget={"actions": "1"})  # type: ignore[arg-type]


def test_forms_pyyaml_reads_as_text_are_rejected_unquoted(write: Write) -> None:
    # YAML 1.2 would read 0o10 as eight and 1e3 as a number, but PyYAML (1.1) reads them as
    # text. Unquoted, they are unclear, so they are refused; quoted, they stay text.
    for text in ("0o10", "1e3", "0.5e3"):
        assert _yaml_error(write("a.yaml", f"a: {text}\n")).problems[0].code == "E_YAML"
        assert load_yaml(write("b.yaml", f'a: "{text}"\n')) == {"a": text}
    err = _config_error(write("c.yaml", "goal: x\nbudget: {actions: 0o10}"))
    assert [(p.code, p.path) for p in err.problems] == [("E_YAML", "<key>.<key>")]


@pytest.mark.parametrize("exc", [ValueError(SECRET), OverflowError(SECRET), RecursionError(SECRET)])
def test_unexpected_parser_failures_become_flow_errors(
    write: Write, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    def explode(*_args: object, **_kwargs: object) -> object:
        raise exc

    monkeypatch.setattr("autobot_flow.spec.config.yaml.load", explode)
    err = _yaml_error(write("a.yaml", "goal: x"))
    assert err.problems[0].code == "E_YAML"
    assert SECRET not in "".join(traceback.format_exception(err))


# --- fix round 1 ------------------------------------------------------------------------------

HIDDEN = {
    "NEL": "\u0085",
    "line separator": "\u2028",
    "paragraph separator": "\u2029",
    "bare CR": "\r",
    "NUL": "\x00",
    "bell": "\x07",
    "escape": "\x1b",
    "DEL": "\x7f",
    "C1 control": "\u009f",
    "arabic letter mark": "\u061c",
    "LRM": "\u200e",
    "RLM": "\u200f",
    "LRE": "\u202a",
    "RLE": "\u202b",
    "PDF": "\u202c",
    "LRO": "\u202d",
    "RLO": "\u202e",
    "LRI": "\u2066",
    "RLI": "\u2067",
    "FSI": "\u2068",
    "PDI": "\u2069",
}


@pytest.mark.parametrize("name", sorted(HIDDEN))
def test_hidden_line_and_direction_characters_are_rejected(write: Write, name: str) -> None:
    char = HIDDEN[name]
    for body in (
        f"goal: x # note{char}autonomy: fully-autonomous\n",
        f"goal: x\n# comment {char} text\nautonomy: supervised\n",
        f"goal: caf{char}e\n",
        f"{char}goal: x\n",
        f"goal: x{char}",
    ):
        err = _config_error(write("autobot.yaml", body))
        assert [p.code for p in err.problems] == ["E_YAML"], (name, body)
        assert "line" in err.problems[0].message
        assert err.__context__ is None
    err = _config_error(write("flow.md", f"Sort {char} reports"))
    assert [p.code for p in err.problems] == ["E_CONFIG"]
    assert _yaml_error(write("b.yaml", f"a: {char}")).problems[0].code == "E_YAML"


def test_crlf_and_tab_are_allowed(write: Write) -> None:
    assert load_yaml(write("a.yaml", 'a: 1\r\nb: "x\ty"\r\n')) == {"a": 1, "b": "x\ty"}
    assert load_config(write("flow.md", "One.\r\nTwo.\tdone\r\n")).goal == "One.\r\nTwo.\tdone"


def test_the_comment_attack_is_stopped_with_the_line_number(write: Write) -> None:
    err = _config_error(write("a.yaml", "goal: x\n# fine\ngoal2: y # note\u2028autonomy: z\n"))
    assert err.problems[0].message.endswith("(line 3)")


@pytest.mark.parametrize("name", sorted(HIDDEN))
def test_escapes_in_quoted_text_are_still_allowed_for_free_text(write: Write, name: str) -> None:
    code = ord(HIDDEN[name])
    escape = f"\\u{code:04x}" if code > 0xFF else f"\\x{code:02x}"
    path = write("a.yaml", f'goal: "a{escape}b"\n')
    if re.search("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", HIDDEN[name]):
        err = _config_error(path)  # plain control characters are never goals
        assert [(p.code, p.path) for p in err.problems] == [("E_VALUE", "goal")]
    else:
        assert load_config(path).goal == f"a{HIDDEN[name]}b"


@pytest.mark.parametrize("name", sorted(HIDDEN))
def test_escapes_that_create_hidden_characters_in_keys_are_rejected(
    write: Write, name: str
) -> None:
    code = ord(HIDDEN[name])
    escape = f"\\u{code:04x}" if code > 0xFF else f"\\x{code:02x}"
    for body in (
        f'goal: x\n"a{escape}b": 1\n',
        f'? "{escape}"\n: 1\n',
        f'goal: x\nbudget: {{"{escape}": 1}}\n',
    ):
        err = _yaml_error(write("a.yaml", body))
        assert err.problems[0].code == "E_YAML"
        assert "line" in err.problems[0].message


def test_escaped_newline_and_tab_are_allowed_in_keys(write: Write) -> None:
    assert load_yaml(write("a.yaml", 'goal: x\n"a\\tb": 1\n"c\\nd": 2\n')) == {
        "goal": "x",
        "a\tb": 1,
        "c\nd": 2,
    }


@pytest.mark.parametrize(
    "line",
    [
        'autonomy: "supervised\\u2028"',
        'autonomy: "supervised\\u200b"',
        'autonomy: "supervised\\u202e"',
        'autonomy: "supervised\\x00"',
        'autonomy: "supervised "',
        'autonomy: " supervised"',
        'autonomy: "supervised\\n"',
        'autonomy: "Supervised"',
        'autonomy: "SUPERVISED"',
        'autonomy: "semi_autonomous"',
        'autonomy: "fully-autonomous\\u00a0"',
        'autonomy: "sup\\u0435rvised"',
        'amendments: "auto\\u2028"',
        'amendments: "Auto"',
        'amendments: "ask "',
        'on_expired: "warn\\x00"',
        'on_expired: "STOP"',
        'on_expired: "stop\\u200b"',
    ],
)
def test_settings_are_compared_exactly(write: Write, line: str) -> None:
    err = _config_error(write("autobot.yaml", f"goal: x\n{line}\n"))
    assert [p.code for p in err.problems] == ["E_VALUE"]
    assert err.problems[0].path == line.split(":")[0]


def test_custom_label_names_are_compared_exactly(write: Write) -> None:
    base = "goal: x\nlabels: {careful: {low: ask}}\n"
    assert load_config(write("a.yaml", base + "autonomy: careful\n")).autonomy == "careful"
    for name in ("Careful", "careful ", "careful\\u200b", "caref\\u0075l\\u00a0", "careful\\n"):
        err = _config_error(write("b.yaml", base + f'autonomy: "{name}"\n'))
        assert [(p.code, p.path) for p in err.problems] == [("E_VALUE", "autonomy")]


@pytest.mark.parametrize(
    "text,path",
    [
        (f"goal: x\n{SECRET}: 1", "<unknown>"),
        (f"goal: x\ninputs: {{{SECRET}: 5}}", "inputs.<key>"),
        (f"goal: x\nmodels: {{{SECRET}: 5}}", "models.<key>"),
        (f"goal: x\nlabels: {{{SECRET}: 5}}", "labels.<key>"),
        (f"goal: x\nbudget: {{{SECRET}: 5}}", "budget.<unknown>"),
        (f"goal: x\nverification: {{{SECRET}: 5}}", "verification.<unknown>"),
        # a custom key that matches a known field name is still a placeholder
        ("goal: x\ninputs: {goal: 5}", "inputs.<key>"),
        ("goal: x\ninputs: {budget: 5}", "inputs.<key>"),
        ("goal: x\nlabels: {version: 5}", "labels.<key>"),
        ("goal: x\nbudget: {goal: 1}", "budget.<unknown>"),
        ("goal: x\nbudget: {name: 1}", "budget.<unknown>"),
        ("goal: x\nverification: {actions: 1}", "verification.<unknown>"),
        ("goal: x\nusd: 1", "<unknown>"),
        ("goal: x\nactions: 1", "<unknown>"),
        ("goal: x\nbudget: {usd: 1, usd: 2}", "<key>.<key>"),
    ],
)
def test_error_paths_use_positions_not_key_text(write: Write, text: str, path: str) -> None:
    err = _config_error(write("autobot.yaml", text))
    assert err.problems[0].path == path
    assert SECRET not in "".join(traceback.format_exception(err))


def test_yaml_problems_never_show_key_text(write: Write) -> None:
    for body in (
        f"{SECRET}: 1\n{SECRET}: 2\n",
        f"a:\n  {SECRET}: 1\n  {SECRET}: 2\n",
        f"{SECRET}: 0x10\n",
        f"{SECRET}: &a x\n",
        f"{SECRET}: !!x y\n",
        f"{SECRET}: *a\n",
        f"{SECRET}:\n  - 1_0\n",
        f"x: [{SECRET}, 2\n",
        f"{SECRET}:\n" + "  " * 70 + "- " * 70 + "x\n",
    ):
        err = _yaml_error(write("a.yaml", body))
        assert SECRET not in str(err), body
        assert SECRET not in repr(err.problems)
        assert "line" in err.problems[0].message


def test_structured_errors_carry_no_input(write: Write) -> None:
    for text in (
        f"goal: x\nversion: {SECRET}",
        f"goal: x\nautonomy: {SECRET}",
        f"goal: x\nbudget: {{usd: '{SECRET}'}}",
        f"goal: x\n{SECRET}: 1",
        f"goal: {SECRET}\nzzz: 1",
    ):
        err = _config_error(write("a.yaml", text))
        assert err.__cause__ is None
        assert err.__context__ is None
        assert err.args == (str(err),)
        assert getattr(err, "__notes__", None) is None
        assert SECRET not in "".join(traceback.format_exception(err))
        assert SECRET not in repr(err.__dict__)


def test_read_errors_have_no_context(write: Write, tmp_path: Path) -> None:
    for path in (tmp_path / "missing.yaml", write("a.yaml", b"goal: \xff"), write("b.md", b"\xff")):
        err = _config_error(path)
        assert err.__cause__ is None
        assert err.__context__ is None


def test_directly_built_models_do_not_print_their_input() -> None:
    with pytest.raises(ValidationError) as e:
        WorkflowConfig(goal="x", version=SECRET)  # type: ignore[arg-type]
    assert SECRET not in str(e.value)
    with pytest.raises(ValidationError) as e2:
        WorkflowConfig(goal="x", **{SECRET: 1})  # type: ignore[arg-type]
    assert SECRET not in str(e2.value.errors(include_input=False)[0]["msg"])


@pytest.mark.parametrize(
    "number", ["9007199254740993.0", "0.1000000000000000055", "1.0000000000000001"]
)
def test_rounded_yaml_floats_are_rejected(write: Write, number: str) -> None:
    for body in (f"a: {number}", f"a: [{number}]", f"a: -{number}"):
        err = _yaml_error(write("a.yaml", body))
        assert [p.code for p in err.problems] == ["E_YAML"]
    assert load_yaml(write("b.yaml", f"a: '{number}'")) == {"a": number}


def test_exact_yaml_floats_load(write: Write) -> None:
    got = load_yaml(
        write("a.yaml", "a: 0.1\nb: 1.50\nc: -0.0\nd: 1.0e+3\ne: .5\nf: 9007199254740992.0")
    )
    assert got == {"a": 0.1, "b": 1.5, "c": -0.0, "d": 1000.0, "e": 0.5, "f": 9007199254740992.0}
    assert repr(got["c"]) == "-0.0"  # type: ignore[index]


@pytest.mark.parametrize(
    "scalar",
    ["09", "00", "007", "-09", "1e3", "1E3", "0o10", "-.5", ".5e3", "5e-3", "1.e3"],
)
def test_unquoted_numbers_by_yaml_1_2_or_with_leading_zero_are_rejected(
    write: Write, scalar: str
) -> None:
    for body in (f"a: {scalar}", f"- {scalar}", f"a: [{scalar}]", f"{scalar}: x"):
        err = _yaml_error(write("a.yaml", body))
        assert [p.code for p in err.problems] == ["E_YAML"], (body,)
        assert "line" in err.problems[0].message


def test_leading_zero_and_numeric_looking_rule_values_in_config(write: Write) -> None:
    for value in ("09", "1e3", "0o10"):
        err = _config_error(write("a.yaml", f"goal: x\nrules: [{{when: {{n: {value}}}}}]"))
        assert [p.code for p in err.problems] == ["E_YAML"]
        quoted = load_config(write("b.yaml", f"goal: x\nrules: [{{when: {{n: '{value}'}}}}]"))
        assert quoted.rules == [{"when": {"n": value}}]


def test_plus_five_is_five_and_plain_text_survives(write: Write) -> None:
    assert load_yaml(write("a.yaml", "a: +5\nb: -5\nc: +0\n")) == {"a": 5, "b": -5, "c": 0}
    loaded = load_yaml(
        write(
            "b.yaml",
            "a: v1\nb: 1.2.3\nc: 12:30pm\nd: e5\ne: 0x\nf: .e3\ng: 1e\ni: +\nj: 5e\n",
        )
    )
    assert loaded == {
        "a": "v1",
        "b": "1.2.3",
        "c": "12:30pm",
        "d": "e5",
        "e": "0x",
        "f": ".e3",
        "g": "1e",
        "i": "+",
        "j": "5e",
    }


def test_labels_must_map_names_to_mappings(write: Write) -> None:
    ok = load_config(write("a.yaml", "goal: x\nlabels: {careful: {low: ask}, other: {}}"))
    assert ok.labels == {"careful": {"low": "ask"}, "other": {}}
    for bad in ("5", "[a]", "text", "null", "true", "[]"):
        err = _config_error(write("b.yaml", f"goal: x\nlabels: {{careful: {bad}}}"))
        assert [(p.code, p.path) for p in err.problems] == [("E_TYPE", "labels.<key>")]


def test_paths_with_nul_are_config_errors(tmp_path: Path) -> None:
    for name in ("a\x00.yaml", "a\x00.md", "\x00"):
        assert _config_error(tmp_path / name).problems[0].code == "E_CONFIG"
    assert _yaml_error(tmp_path / "a\x00.yaml").problems[0].code == "E_CONFIG"


def test_problem_order_does_not_depend_on_mapping_order(write: Write) -> None:
    first = "goal: x\ninputs: {a: 5, b: [x], c: true}\nzzz: 1\naaa: 2\nmodels: {q: 1, p: [1]}\n"
    second = "models: {p: [1], q: 1}\naaa: 2\nzzz: 1\ninputs: {c: true, b: [x], a: 5}\ngoal: x\n"
    one = _config_error(write("a.yaml", first)).problems
    two = _config_error(write("b.yaml", second)).problems
    assert one == two
    assert [p.path for p in one] == [
        "inputs.<key>",
        "inputs.<key>",
        "inputs.<key>",
        "models.<key>",
        "models.<key>",
        "<unknown>",
        "<unknown>",
    ]


def test_config_reloads_from_saved_json(write: Write) -> None:
    from autobot_flow.spec import values

    config = load_config(
        write(
            "a.yaml",
            "goal: x\nbudget: {usd: '0.10', minutes: 3}\nlabels: {careful: {low: ask}}\n"
            "autonomy: careful\nrules: [{a: 1.5, b: [null, true]}]\n",
        )
    )
    saved = values.canonical_json(config.model_dump(mode="json"))
    again = values.load_model(WorkflowConfig, saved)
    assert again == config
    assert digest(again.model_dump(mode="json")) == digest(config.model_dump(mode="json"))
