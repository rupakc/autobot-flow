from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from evals_support import ResponsiveAgent, ScriptedProposer

from autobot_flow import Workflow
from autobot_flow.app import cli
from autobot_flow.app.cli import main
from autobot_flow.spec.config import load_config
from autobot_flow.spec.flow import FlowPlan

CONFIG = """goal: Answer mail
inputs: {x: the mailbox}
models: {default: "claude-code:default"}
"""
EVALS = """cases:
  - {id: d1, inputs: {x: support}, checks: [{type: contains, text: simulated}]}
"""
CLIMB_EVALS = """cases:
  - {id: d1, inputs: {x: support}, checks: [{type: contains, text: refund}]}
  - {id: v1, split: validation, inputs: {x: other}, checks: [{type: contains, text: refund}]}
tunable:
  - {target: agent_instructions, agent: worker}
climb: {max_iterations: 1, max_model_calls: 100}
"""
TOOLS = """from autobot_flow import tool


@tool
def send(to: str = "a") -> dict:
    \"\"\"Send mail.\"\"\"
    return {"sent": to}
"""


def project(tmp_path: Path, evals: str | None = EVALS, *, tools: bool = False) -> Path:
    config = CONFIG + ("tools: [tools.py]\n" if tools else "")
    (tmp_path / "autobot.yaml").write_text(config, encoding="utf-8")
    if tools:
        (tmp_path / "tools.py").write_text(TOOLS, encoding="utf-8")
    if evals is not None:
        (tmp_path / "autobot.evals.yaml").write_text(evals, encoding="utf-8")
    workflow = Workflow.from_file(tmp_path / "autobot.yaml")
    plan = FlowPlan.model_validate(
        {
            "summary": "s",
            "agents": [
                {"name": "worker", "instructions": "Reply.", "tools": ["send"] if tools else []}
            ],
            "steps": [{"id": "one", "agent": "worker", "task": "Go."}],
            "result_step": "one",
            "source": workflow.source,
        }
    )
    workflow.save_plan(plan)
    return tmp_path / "autobot.yaml"


def test_eval_simulate_prints_scores_and_the_simulated_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = project(tmp_path)
    assert main(["eval", "-c", str(cfg), "--simulate", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["simulated"] is True and "dev" in out["splits"]
    assert out["splits"]["dev"]["fraction"] == "1" and "simulated" in out["note"]
    assert main(["eval", "-c", str(cfg), "--simulate"]) == 0
    text = capsys.readouterr().out
    assert "1/1 (1)" in text and "says nothing about real quality" in text


def test_eval_without_a_suite_file_explains_what_to_create(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = project(tmp_path, evals=None)
    assert main(["eval", "-c", str(cfg), "--simulate"]) == 1
    assert "autobot.evals.yaml" in capsys.readouterr().err


def test_eval_reports_an_invalid_suite_with_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = project(tmp_path, evals=EVALS.replace("{x: support}", "{}"))
    assert main(["eval", "-c", str(cfg), "--simulate"]) == 1
    assert "E_EVAL_INPUT" in capsys.readouterr().err


def test_eval_reports_waiting_with_exit_3_and_an_invalid_score_with_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = project(tmp_path, tools=True)
    assert main(["eval", "-c", str(cfg), "--simulate"]) == 3
    assert "never answers" in capsys.readouterr().out
    bad = EVALS.replace(
        "{type: contains, text: simulated}", "{type: matches_schema, schema: {pattern: x}}"
    )
    cfg2 = project(tmp_path / "other" if (tmp_path / "other").mkdir() is None else tmp_path, bad)
    assert main(["eval", "-c", str(cfg2), "--simulate"]) == 1
    assert "INVALID" in capsys.readouterr().out


def test_eval_live_refuses_unstubbed_change_tools(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = project(tmp_path, tools=True)
    assert main(["eval", "-c", str(cfg)]) == 1
    assert "E_EVAL_LIVE_CHANGE" in capsys.readouterr().err


def test_improve_simulate_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = project(tmp_path, CLIMB_EVALS)
    assert main(["improve", "-c", str(cfg), "--simulate"]) == 2
    assert "generic fake" in capsys.readouterr().err


def climb_args(cfg: Path, *extra: str):  # type: ignore[no-untyped-def]
    return cli._parser().parse_args(["improve", "-c", str(cfg), *extra])


def test_improve_writes_a_proposal_never_the_saved_plan_and_adopt_applies_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = project(tmp_path, CLIMB_EVALS)
    saved = (tmp_path / "autobot.plan.json").read_bytes()
    models = {"default": ResponsiveAgent([({"cite"}, "refund issued")])}
    code = cli._improve(climb_args(cfg), proposer=ScriptedProposer(["Always cite."]), models=models)
    out = capsys.readouterr()
    assert code == 0 and "local search" in out.out and "can miss better settings" in out.out
    assert "step 1: agent_instructions:worker -> accepted" in out.out
    assert "+ 'Always cite.'" in out.out and "Hill climb: at most 1 iteration" in out.err
    assert (tmp_path / "autobot.plan.json").read_bytes() == saved
    improved = FlowPlan.model_validate_json((tmp_path / "autobot.plan.improved.json").read_text())
    assert improved.agents[0].instructions == "Always cite."
    session = re.search(r"autobot-flow adopt (\w+)", out.out)
    assert session is not None
    assert main(["adopt", session.group(1), "-c", str(cfg)]) == 0
    assert "autobot.plan.previous.json" in capsys.readouterr().out
    assert "Always cite." in (tmp_path / "autobot.plan.json").read_text()


def test_improve_replay_and_resume_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = project(tmp_path, CLIMB_EVALS)
    models = {"default": ResponsiveAgent([({"cite"}, "refund issued")])}
    cli._improve(climb_args(cfg, "--json"), proposer=ScriptedProposer(["Be nice."]), models=models)
    out = capsys.readouterr().out
    session = out[out.rindex('"session": "') + 12 :].split('"')[0]
    assert cli._improve(climb_args(cfg, "--replay", session), models=models) == 0
    assert "recorded no_gain, recomputed no_gain  ok" in capsys.readouterr().out
    store = tmp_path / ".autobot-flow" / "evals.db"
    from autobot_flow.store.evals import EvalStore

    EvalStore(store).update_step(session, 1, code="improved")
    assert cli._improve(climb_args(cfg, "--replay", session), models=models) == 1
    assert "MISMATCH" in capsys.readouterr().out
    resumed = cli._improve(
        climb_args(cfg, "--resume", session), proposer=ScriptedProposer([]), models=models
    )
    assert resumed == 0


def test_improve_reports_errors_with_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = project(tmp_path, EVALS)
    assert main(["improve", "-c", str(cfg)]) == 1
    assert "E_EVAL_CLIMB" in capsys.readouterr().err
    assert main(["improve", "-c", str(cfg), "--replay", "x"]) == 1


def test_adopt_unknown_session_exits_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = project(tmp_path)
    assert main(["adopt", "nope", "-c", str(cfg)]) == 1
    assert "E_EVAL_SESSION" in capsys.readouterr().err


def test_help_lists_the_new_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    text = capsys.readouterr().out
    assert {"eval", "improve", "adopt"} <= set(re.findall(r"\b(eval|improve|adopt)\b", text))
    assert load_config is not None
