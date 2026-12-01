from __future__ import annotations

from typing import Any

import pytest

from autobot_flow.sandbox.errors import SandboxRefused
from autobot_flow.sandbox.template import CommandTemplate


def tpl(**kw: Any) -> CommandTemplate:
    return CommandTemplate(argv=kw.pop("argv", ("tool", "{a}")), **kw)


def test_values_replace_placeholders_without_a_shell_or_rescanning() -> None:
    r = tpl(argv=("tool", "--name={a}", "{b}")).render({"a": "x y;rm -rf /", "b": "{a}"})
    assert r.argv == ("tool", "--name=x y;rm -rf /", "{a}")


def test_non_text_arguments_become_text_and_none_is_refused() -> None:
    assert tpl().render({"a": 5}).argv == ("tool", "5")
    assert tpl().render({"a": 2.5}).argv == ("tool", "2.5")
    assert tpl().render({"a": True}).argv == ("tool", "true")
    assert tpl().render({"a": False}).argv == ("tool", "false")
    with pytest.raises(SandboxRefused):
        tpl().render({"a": None})
    with pytest.raises(SandboxRefused):
        tpl().render({"a": ["x"]})
    with pytest.raises(SandboxRefused, match="missing"):
        tpl().render({})


@pytest.mark.parametrize("value", ["-rf", "--help", "-"])
def test_a_leading_dash_is_refused_unless_allowed(value: str) -> None:
    with pytest.raises(SandboxRefused, match="starts with"):
        tpl().render({"a": value})
    assert tpl(allow_dash=frozenset({"a"})).render({"a": value}).argv[1] == value


def test_nul_bytes_are_refused_everywhere() -> None:
    with pytest.raises(SandboxRefused):
        tpl().render({"a": "x\0y"})
    with pytest.raises(SandboxRefused):
        tpl(argv=("t",), files={"f": "{a}"}).render({"a": "x\0y"})


def test_files_use_whole_value_substitution_so_braces_in_code_are_safe() -> None:
    t = tpl(argv=("py", "main.py"), files={"main.py": "{code}", "note.txt": "keep {this}"})
    r = t.render({"code": "print('{x}')\n"})
    assert r.files == {"main.py": "print('{x}')\n", "note.txt": "keep {this}"}


def test_the_dash_rule_does_not_apply_to_file_content_or_stdin() -> None:
    t = tpl(argv=("t",), files={"f": "{code}"}, stdin="text")
    r = t.render({"code": "-1", "text": "-x"})
    assert r.files == {"f": "-1"} and r.stdin == "-x"


def test_paths_are_reported_for_confinement_not_checked_here() -> None:
    r = tpl(paths={"a": "write"}).render({"a": "out/file.txt"})
    assert r.paths == {"a": ("out/file.txt", "write")}


def test_validate_accepts_a_good_template() -> None:
    tpl(
        paths={"a": "read"},
        stdin="a",
        allow_dash=frozenset({"a"}),
        files={"m.py": "{a}", "n.txt": "literal"},
    ).validate({"a"})


def test_validate_rejects_unknown_placeholders_and_bad_names() -> None:
    with pytest.raises(TypeError, match="no parameter"):
        tpl(argv=("t", "{zzz}")).validate({"a"})
    with pytest.raises(TypeError, match="no parameter"):
        tpl(paths={"zzz": "read"}).validate({"a"})
    with pytest.raises(TypeError, match="no parameter"):
        tpl(stdin="zzz").validate({"a"})
    with pytest.raises(TypeError, match="no parameter"):
        tpl(allow_dash=frozenset({"zzz"})).validate({"a"})
    with pytest.raises(TypeError, match="no parameter"):
        tpl(files={"f": "{zzz}"}).validate({"a"})
    with pytest.raises(TypeError, match="file name"):
        tpl(files={"../x": "{a}"}).validate({"a"})
    with pytest.raises(TypeError, match="program"):
        tpl(argv=("{a}",)).validate({"a"})
    with pytest.raises(TypeError, match="program"):
        tpl(argv=()).validate({"a"})
    with pytest.raises(TypeError, match="program"):
        tpl(argv=("",)).validate({"a"})
    with pytest.raises(TypeError, match="success"):
        tpl(success_codes=()).validate({"a"})
