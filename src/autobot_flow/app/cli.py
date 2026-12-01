"""The ``autobot-flow`` command."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from pydantic_core import to_jsonable_python

from autobot_flow import __version__
from autobot_flow.actions import mcp as mcp_actions
from autobot_flow.adapters.base import ModelError
from autobot_flow.adapters.mcp_base import Connector, McpConnection
from autobot_flow.adapters.registry import available
from autobot_flow.app.runner import Event, RunResult
from autobot_flow.app.starter import write_starter
from autobot_flow.app.workflow import Workflow
from autobot_flow.spec.config import load_config
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.mcp import McpServer, McpServerPin, transport_digest
from autobot_flow.spec.values import FlowError
from autobot_flow.store.runs import Item

__all__ = ["main"]

OK, FAILED, USAGE, WAITING = 0, 1, 2, 3


def _say(text: str = "") -> None:
    print(text, file=sys.stderr, flush=True)


def _event(event: Event) -> None:
    labels = {
        "started": "start",
        "done": "done",
        "waiting": "waiting",
        "failed": "FAILED",
        "tool": "tool",
        "reviewing": "Reviewing the result...",
    }
    text = " ".join(part for part in (labels[event.kind], event.step, event.message) if part)
    _say(f"  {text}")


def _json(value: Any) -> None:
    print(json.dumps(to_jsonable_python(value), ensure_ascii=False, indent=2))


def _show_plan(plan: FlowPlan) -> None:
    print(f"{plan.summary}\n\nAgents:")
    for agent in plan.agents:
        print(f"  {agent.name} ({agent.model}): {', '.join(agent.tools) or 'no tools'}")
    print("\nSteps:")
    for step in plan.steps:
        after = f" (after {', '.join(step.after)})" if step.after else ""
        print(f"  {step.id}: {step.agent}{after}\n      {step.task}")
    print(f"\nResult: {plan.result_step}")


def _show_item(item: Item) -> None:
    _say(f"\n[{item.id}] {item.step}: {item.prompt}")
    if item.details:
        _say(json.dumps(item.details, ensure_ascii=False, indent=2))


def _prompt(item: Item) -> str:
    choices = {"approval": "approve/deny", "uncertain": "done/retry"}.get(item.kind, "answer")
    print(f"{choices}> ", end="", file=sys.stderr, flush=True)
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.strip()


def _finish(workflow: Workflow, result: RunResult, args: argparse.Namespace) -> int:
    while result.waiting and not args.json and sys.stdin.isatty():
        for item in result.waiting:
            _show_item(item)
            while True:
                try:
                    workflow.answer(item.id, _prompt(item))
                    break
                except EOFError:
                    _say("\nSaved. Continue with: autobot-flow resume " + result.run_id)
                    return WAITING
                except ValueError as exc:
                    _say(str(exc))
        result = workflow.resume(result.run_id)
    if args.json:
        _json(result)
    else:
        for name, error in result.errors.items():
            _say(f"{name}: {error}")
        if result.status == "completed":
            output = result.output
            print(output if isinstance(output, str) else json.dumps(output, indent=2))
        if result.review:
            _say("\nAI review (an opinion, not proof):")
        for entry in result.review:
            passed = entry["passed"]
            mark = "pass" if passed is True else "FAIL" if passed is False else "unclear"
            _say(f"  {mark}: {entry['criterion']}\n    {entry['reason']}")
        for item in result.waiting:
            _show_item(item)
        if result.waiting:
            _say("\nUse approve, deny or answer with the ID above, then resume the run.")
        _say(f"\nRun {result.run_id}: {result.status}. Usage: {json.dumps(result.usage)}")
    return {"completed": OK, "waiting": WAITING}.get(result.status, FAILED)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autobot-flow", description="Describe a workflow. AI agents plan it and run it."
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, text: str, *, config: bool = True) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=text, description=text)
        command.add_argument("--json", action="store_true", help="print JSON to stdout")
        if config:
            command.add_argument("-c", "--config", default="autobot.yaml", help="the workflow file")
        return command

    init = add("init", "Create a working example in a folder", config=False)
    init.add_argument("folder", nargs="?", default=".")
    init.add_argument("--model", required=True, help="for example, claude-code:default")
    plan = add("plan", "Turn the workflow into a plan and save it")
    plan.add_argument(
        "--answer",
        action="append",
        nargs=2,
        default=[],
        metavar=("QUESTION", "ANSWER"),
        help="answer a question from an earlier try; repeat as needed",
    )
    add("show", "Show the saved plan")
    add("simulate", "Try the plan without calling models or running tool functions")
    run = add("run", "Run the saved plan")
    run.add_argument(
        "-i", "--input", action="append", default=[], metavar="NAME=VALUE", help="set an input"
    )
    run.add_argument("--inputs", type=Path, metavar="FILE", help="read inputs from a JSON file")
    add("resume", "Continue a run").add_argument("run_id")
    add("status", "List runs, and anything waiting for you")
    for name, text in (
        ("approve", "Approve a tool call"),
        ("deny", "Refuse a tool call"),
        ("answer", "Answer a question (or use done or retry for an unclear change)"),
    ):
        command = add(name, text)
        command.add_argument("item_id")
        if name == "answer":
            command.add_argument("text")
    serve = add("serve", "Run the saved plan as a service that accepts runs over HTTP")
    serve.add_argument("--host", help="address to bind (default 127.0.0.1)")
    serve.add_argument("--port", type=int, help="port to bind (default 8080)")
    serve.add_argument("--state-dir", metavar="DIR", help="where runs.db is kept")
    serve.add_argument("--workers", type=int, default=2, help="runs driven at once (default 2)")
    serve.add_argument(
        "--drain-seconds", type=float, default=30.0, help="wait this long on stop (default 30)"
    )
    serve.add_argument(
        "--allow-fully-autonomous",
        action="store_true",
        help="confirm that a fully-autonomous workflow may be served",
    )
    serve.add_argument(
        "--require-no-holds",
        action="store_true",
        help="refuse to start if any tool would always be held for a person",
    )
    serve.add_argument(
        "--no-auth", action="store_true", help="no tokens; loopback only; every caller can approve"
    )
    serve.add_argument(
        "--check", action="store_true", help="show what would be held and exit; binds nothing"
    )
    serve.add_argument(
        "--probe", metavar="URL", help="check that a running service answers (for health checks)"
    )
    add("doctor", "Show which models are ready to use", config=False)
    mcp = commands.add_parser("mcp", help="Pin and list MCP tool servers")
    mcp_commands = mcp.add_subparsers(dest="mcp_command", required=True)
    for name, text in (
        (
            "pin",
            "Starts the configured MCP commands and only lists their tools; "
            "it never calls a tool. Saves the tools to the lock file.",
        ),
        ("list", "Show the pinned tools and which ones the workflow exposes (never connects)"),
    ):
        sub = mcp_commands.add_parser(name, help=text.split(";")[0], description=text)
        sub.add_argument("--json", action="store_true", help="print JSON to stdout")
        sub.add_argument("-c", "--config", default="autobot.yaml", help="the workflow file")
        if name == "pin":
            sub.add_argument(
                "--server", action="append", default=[], metavar="NAME", help="only this server"
            )
    return parser


def _plan_command(workflow: Workflow, args: argparse.Namespace) -> int:
    answers = {question: answer for question, answer in args.answer}
    while True:
        _say("Planning...")
        draft = workflow.plan(answers)
        if draft.plan:
            path = workflow.save_plan(draft.plan)
            if args.json:
                _json(draft.plan)
            else:
                _show_plan(draft.plan)
                _say(f"\nSaved {path.name}. Review it, then run: autobot-flow simulate")
            return OK
        if args.json or not sys.stdin.isatty():
            if args.json:
                _json({"questions": draft.questions})
            else:
                for question in draft.questions:
                    print(question)
                _say('\nRun plan again with --answer "QUESTION" "ANSWER" for each one.')
            return WAITING
        for question in draft.questions:
            _say(f"\n{question}")
            while not (answer := _prompt(Item("", "", "plan", "question", question, None, None))):
                pass
            answers[question] = answer


def _inputs(args: argparse.Namespace) -> dict[str, Any]:
    values: dict[str, Any] = {}
    if args.inputs:
        loaded = json.loads(args.inputs.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError("the inputs file must contain a JSON object")
        values.update(loaded)
    for text in args.input:
        name, separator, value = text.partition("=")
        if not separator:
            raise ValueError(f"write inputs as NAME=VALUE, not {text!r}")
        values[name] = value
    return values


def _sdk_connector(
    server: McpServer, environ: Mapping[str, str]
) -> AbstractAsyncContextManager[McpConnection]:
    """The real connector; the SDK adapter is imported only when a command connects."""
    from autobot_flow.adapters.mcp_sdk import connect

    return connect(server, environ)


def _connector() -> Connector:
    return _sdk_connector


def _describe_tool(name: str, server: McpServer, tool_name: str, description: str) -> str:
    effect, risk = mcp_actions.tool_authority(server, tool_name)
    text = " ".join(mcp_actions.printable(description).split())[:200]
    return f"  mcp.{name}.{tool_name}  {effect}/{risk}  {text}"


def _changes(old: McpServerPin | None, new: McpServerPin) -> dict[str, list[str]]:
    before = {tool.name: tool.digest for tool in old.tools} if old else {}
    after = {tool.name: tool.digest for tool in new.tools}
    return {
        "added": sorted(set(after) - set(before)),
        "removed": sorted(set(before) - set(after)),
        "changed": sorted(n for n in set(after) & set(before) if after[n] != before[n]),
    }


def _mcp_pin(args: argparse.Namespace) -> int:
    path = Path(args.config)
    config = load_config(path)
    lock = path.resolve().parent / mcp_actions.LOCK_NAME
    old = mcp_actions.load_catalog(lock)
    root = path.resolve().parent
    new, problems = asyncio.run(
        mcp_actions.pin_servers(config, old, _connector(), root=root, names=args.server)
    )
    mcp_actions.save_catalog(lock, new)
    report: dict[str, Any] = {}
    for name in sorted(config.mcp):
        pin = new.servers.get(name)
        before = old.servers.get(name)
        if pin is None or pin is before:
            continue
        server = config.mcp[name]
        report[name] = {
            "tools": [
                {
                    "name": tool.name,
                    "effect": mcp_actions.tool_authority(server, tool.name)[0],
                    "risk": mcp_actions.tool_authority(server, tool.name)[1],
                    "description": " ".join(mcp_actions.printable(tool.description).split())[:200],
                }
                for tool in pin.tools
            ],
            **_changes(before, pin),
        }
    if args.json:
        _json({"servers": report, "problems": problems, "lock": str(lock)})
    else:
        for name, entry in report.items():
            print(f"{name}: {len(entry['tools'])} tool(s)")
            for tool in new.servers[name].tools:
                print(_describe_tool(name, config.mcp[name], tool.name, tool.description))
            for label in ("added", "removed", "changed"):
                if entry[label]:
                    print(f"  {label}: {', '.join(entry[label])}")
        for problem in problems:
            _say(f"Problem: {problem}")
        _say(f"Saved {lock.name}.")
    return FAILED if problems else OK


def _mcp_list(args: argparse.Namespace) -> int:
    path = Path(args.config)
    config = load_config(path)
    catalog = mcp_actions.load_catalog(path.resolve().parent / mcp_actions.LOCK_NAME)
    out: dict[str, Any] = {}
    for name, server in sorted(config.mcp.items()):
        pin = catalog.servers.get(name)
        if pin is None:
            status = "not pinned"
        elif pin.transport != transport_digest(server):
            status = "changed since pinned"
        else:
            status = "pinned"
        tools = [
            {"name": tool.name, "exposed": mcp_actions.is_exposed(server, tool.name)}
            for tool in (pin.tools if pin else [])
        ]
        out[name] = {"status": status, "tools": tools}
    if args.json:
        _json(out)
    else:
        for name, entry in out.items():
            print(f"{name}: {entry['status']}")
            for tool in entry["tools"]:
                print(f"  {'exposed' if tool['exposed'] else 'hidden '}  {tool['name']}")
    return OK


def _mcp_ready() -> tuple[bool, str]:
    from autobot_flow.adapters.mcp_sdk import sdk_status

    return sdk_status()


def _run_command(args: argparse.Namespace) -> int:
    if args.command == "doctor":
        providers = available()
        ready, hint = _mcp_ready()
        if args.json:
            _json([*providers, {"name": "mcp", "kind": "extra", "ready": ready, "hint": hint}])
        else:
            for provider in providers:
                mark = "ready  " if provider.ready else "not set"
                print(f"{mark}  {provider.name}: {provider.hint}")
            print(f"mcp: {hint}")
        return OK
    if args.command == "mcp":
        return _mcp_pin(args) if args.mcp_command == "pin" else _mcp_list(args)
    if args.command == "init":
        folder = Path(args.folder)
        paths = write_starter(folder, args.model)
        if args.json:
            _json([str(path) for path in paths])
        else:
            print("Created " + ", ".join(path.relative_to(folder).as_posix() for path in paths))
            _say("Next: autobot-flow simulate, then autobot-flow run")
        return OK
    if args.command == "serve":
        from autobot_flow.service import main as service

        if args.probe:
            return service.probe(args.probe)
        state_dir = service.state_dir_option(args, os.environ)
        workflow = Workflow.from_file(args.config, state_dir=state_dir)
        return service.serve_command(args, workflow, os.environ)
    workflow = Workflow.from_file(args.config, on_event=_event)
    if args.command in ("run", "resume"):
        from autobot_flow.service.lock import StateLock

        if StateLock.held_elsewhere(workflow.state_dir):
            raise ValueError(
                "a service is running on this state directory; use its API, or stop it first"
            )
    if args.command == "plan":
        return _plan_command(workflow, args)
    if args.command == "show":
        plan = workflow.load_plan()
        if args.json:
            _json(plan)
        else:
            _show_plan(plan)
        return OK
    if args.command == "simulate":
        report = workflow.simulate()
        if args.json:
            _json(report)
        else:
            print(f"Simulation: {report.status} (no models or tool functions were called)")
            for title, lines in (
                ("Finished steps", report.order),
                ("Tools used", report.tools),
                ("Would ask you first", report.approvals),
                ("Blocked by a rule", report.blocked),
                ("Warnings", report.warnings),
                ("Errors", [f"{name}: {text}" for name, text in report.errors.items()]),
            ):
                if lines:
                    print(f"{title}:\n  " + "\n  ".join(lines))
        return OK if report.status == "completed" else FAILED
    if args.command == "run":
        return _finish(workflow, workflow.run(_inputs(args)), args)
    if args.command == "resume":
        return _finish(workflow, workflow.resume(args.run_id), args)
    if args.command == "status":
        runs, waiting = workflow.runs(), workflow.waiting()
        if args.json:
            summary = [{"id": r.id, "created": r.created, "status": r.status} for r in runs]
            _json({"runs": summary, "waiting": waiting})
        else:
            for record in runs:
                print(f"{record.id}  {record.created}  {record.status}")
            for item in waiting:
                _show_item(item)
        return OK
    answer = args.text if args.command == "answer" else args.command
    item = workflow.answer(args.item_id, answer)
    if args.json:
        _json(item)
    else:
        print(f"Saved. Continue with: autobot-flow resume {item.run}")
    return OK


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command. Exit codes: 0 done, 1 failed, 2 invalid use, 3 waiting for you.

    ``serve`` returns 0 after a clean stop, 1 if it fails, 2 for a refused setting."""
    args = _parser().parse_args(argv)
    try:
        return _run_command(args)
    except KeyboardInterrupt:
        _say("\nStopped. Use 'autobot-flow status' to find the run, then resume it.")
        return FAILED
    except ModelError as exc:
        _say(f"Model error: {exc}")
        return FAILED
    except (EOFError, FlowError, KeyError, OSError, TypeError, ValueError) as exc:
        _say(f"Error: {exc.args[0] if isinstance(exc, KeyError) else exc}")
        return USAGE
