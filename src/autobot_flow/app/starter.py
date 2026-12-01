"""The example project that ``autobot-flow init`` creates. It includes a ready-made plan."""

from __future__ import annotations

from pathlib import Path

from autobot_flow.spec.config import load_config
from autobot_flow.spec.flow import AgentSpec, FlowPlan, StepSpec, plan_source

__all__ = ["write_starter"]

_CONFIG = """\
version: 1
name: meeting-brief
goal: >
  Read the meeting notes. Find the decisions, and separately find the action items with their
  owners. Combine them into a short Markdown brief and save it.

outputs:
  brief: A Markdown brief with a Decisions section and an Action items section

evaluation:
  - Every decision and action item comes from the notes.
  - Every action item has an owner, or says the owner is unknown.

# Choose a model. Run "autobot-flow doctor" to see what's ready to use.
models:
  default: MODEL

# supervised, semi-autonomous or fully-autonomous
autonomy: semi-autonomous

tools: [tools.py]

# Anything without a matching rule asks you first.
rules:
  - {action: read_notes, effect: allow}
  - {action: save_brief, effect: allow}

budget: {model_calls: 30}
"""
_TOOLS = '''\
"""Tools for the agents. Each function's docstring and type hints tell agents how to use it."""

from pathlib import Path

from autobot_flow import tool

HERE = Path(__file__).parent


@tool(effect="read")
def read_notes() -> dict[str, str]:
    """Read all the meeting notes. Returns each file name with its text."""
    return {p.name: p.read_text(encoding="utf-8") for p in sorted((HERE / "notes").glob("*.md"))}


@tool(effect="change", risk="low")
def save_brief(markdown: str) -> str:
    """Save the finished Markdown brief as brief.md."""
    (HERE / "brief.md").write_text(markdown, encoding="utf-8")
    return "Saved brief.md"
'''
_NOTES = """\
# Website launch meeting

- We agreed to launch the new website on 14 March.
- We'll keep the current logo for now.
- Maya will finish the pricing page by 7 March.
- Someone needs to test the contact form before launch. We didn't choose who.
- Leo will email customers the day before launch.
"""


def _plan(source: str) -> FlowPlan:
    return FlowPlan(
        summary="Two analysts read the notes in parallel, then a writer saves the brief.",
        agents=[
            AgentSpec(
                name="decision-analyst",
                instructions="Find decisions in meeting notes. Never invent details.",
                tools=["read_notes"],
            ),
            AgentSpec(
                name="action-analyst",
                instructions="Find action items and owners. Say when an owner is unknown.",
                tools=["read_notes"],
            ),
            AgentSpec(
                name="writer",
                instructions="Write clear, short Markdown using only the information given.",
                tools=["save_brief"],
            ),
        ],
        steps=[
            StepSpec(
                id="decisions", agent="decision-analyst", task="Read the notes and list decisions."
            ),
            StepSpec(
                id="actions",
                agent="action-analyst",
                task="Read the notes and list action items with owners and due dates.",
            ),
            StepSpec(
                id="brief",
                agent="writer",
                task="Combine both lists into a brief, save it once, and return its Markdown.",
                after=["decisions", "actions"],
            ),
        ],
        result_step="brief",
        source=source,
    )


def write_starter(folder: Path, model: str) -> list[Path]:
    """Create the example. Raises FileExistsError, and writes nothing, if a file already exists."""
    files = {
        "autobot.yaml": _CONFIG.replace("MODEL", model),
        "tools.py": _TOOLS,
        "notes/launch.md": _NOTES,
    }
    paths = [folder / name for name in (*files, "autobot.plan.json")]
    existing = [path.name for path in paths if path.exists()]
    if existing:
        raise FileExistsError(f"already exists: {', '.join(existing)}")
    for path, text in zip(paths, files.values(), strict=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    plan = _plan(plan_source(load_config(folder / "autobot.yaml")))
    paths[-1].write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return paths
