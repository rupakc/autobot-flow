# autobot-flow

[![PyPI version](https://img.shields.io/pypi/v/autobot-flow.svg)](https://pypi.org/project/autobot-flow/)
[![Python versions](https://img.shields.io/pypi/pyversions/autobot-flow.svg)](https://pypi.org/project/autobot-flow/)
[![CI](https://github.com/rupakc/autobot-flow/actions/workflows/ci.yml/badge.svg)](https://github.com/rupakc/autobot-flow/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Describe a workflow in plain text. A team of AI agents plans it and runs it.**

You write a goal. autobot-flow works out which agents and steps it needs, lets you try the plan
without calling a model, and then runs it. Steps that don't depend on each other run in parallel.
Progress is saved, so a run can pause for your approval and continue later. It can also run as a
service (`autobot-flow serve`, standard library only) that holds anything needing a person.

**[Try the interactive demos](https://rupakc.github.io/autobot-flow/)** |
[Developer docs](https://rupakc.github.io/autobot-flow/docs.html) |
[Wiki](https://github.com/rupakc/autobot-flow/wiki) |
[Comparison](https://github.com/rupakc/autobot-flow/wiki/Comparison)

> This is an early release (0.9.0). Config files and the Python API may change before 1.0.

## Install

You need Python 3.11 or newer.

```
pip install autobot-flow
```

The base install depends only on `pydantic`, `PyYAML` and `jsonschema` — no provider, framework or
cloud SDK, and no telemetry. Optional features live behind extras:

| Extra | Install | Adds |
|---|---|---|
| `mcp` | `pip install "autobot-flow[mcp]"` | tools from MCP servers |
| `retrieval-local` | `pip install "autobot-flow[retrieval-local]"` | local embeddings for document search |
| `langchain` | `pip install "autobot-flow[langchain]"` | LangChain chat models and tools |
| `openai-agents` | `pip install "autobot-flow[openai-agents]"` | a governed toolbox for the OpenAI Agents SDK |

Every [release](https://github.com/rupakc/autobot-flow/releases) also attaches a built wheel if you
prefer to pin to one.

## Try it in two minutes

```
mkdir demo && cd demo
autobot-flow doctor                              # see which models are ready to use
autobot-flow init --model claude-code:sonnet     # or another ready model
autobot-flow simulate                            # free: calls no models and runs no tool functions
autobot-flow run                                 # the real run: calls your model
```

The example reads meeting notes, finds the decisions and action items in parallel, writes
`brief.md`, and asks an AI reviewer to check the result. It includes a ready-made plan. To have the
model make a new one, run `autobot-flow plan`.

## Use it in your own project

**1. Describe the workflow** in `autobot.yaml`. Only `goal` is required to load the file, but you
need a model before you can make a plan.

```yaml
goal: >
  Read new support emails, draft a reply using our help articles,
  and create a ticket when a person needs to step in.
inputs:
  mailbox: Which mailbox to read
evaluation:
  - Every factual statement cites a help article.
models:
  default: openai:MODEL_NAME     # used by agents unless the plan chooses another key
  planner: anthropic:MODEL_NAME  # optional: makes the plan
  reviewer: gemini:MODEL_NAME    # optional: checks the result
tools: [support_tools.py]
rules:
  - {action: create_ticket, effect: allow, when: {project: SUPPORT}}
  - {action: delete_*, effect: deny}
budget: {model_calls: 50, minutes: 10}
```

**2. Add tools.** Any Python function with type hints can be one:

```python
from autobot_flow import ToolError, tool


@tool(effect="read")
def read_emails(mailbox: str) -> list[dict[str, str]]:
    """Return the unread emails in a mailbox."""
    ...


@tool(effect="change", risk="low")
def create_ticket(project: str, title: str) -> str:
    """Create a ticket and return its ID."""
    if not title:
        raise ToolError("A title is required")  # only use this if nothing was changed
    ...
```

Without options, `@tool` treats a function as a high-risk change.

**3. Plan, simulate and run:**

```
autobot-flow plan                          # may ask you questions first
autobot-flow simulate
autobot-flow run --input mailbox=support
```

`plan` saves `autobot.plan.json`. Review it, edit it if needed, and add it to version control. If
you change the goal, inputs, outputs, evaluation or tool file list, run `plan` again.

### Python

```python
from autobot_flow import Workflow

workflow = Workflow.from_file("autobot.yaml")
result = workflow.run({"mailbox": "support"})

while result.status == "waiting":
    for item in result.waiting:
        choice = {"approval": "approve or deny", "uncertain": "done or retry"}.get(item.kind, "")
        workflow.answer(item.id, input(f"{item.prompt} {item.details} {choice}> "))
    result = workflow.resume(result.run_id)

print(result.status, result.output, result.errors)
```

In async code, use `aplan`, `asimulate`, `arun` and `aresume`. You can also pass decorated functions
with `tools=[...]`, or your own model objects with `models={...}`.

## You choose the autonomy

Your rules are checked first. `deny` beats `ask`, and `ask` beats `allow`. **If no rule matches, you
are asked.** For changes that a rule allows, the label decides:

| Label | Low-risk change | High-risk change |
|---|---|---|
| `supervised` | asks | asks |
| `semi-autonomous` (default) | runs | asks |
| `fully-autonomous` | runs | runs |

Rules can match names with `*`, and exact argument values with `when`. `approval: always` always
asks, and `approval: never` skips the label. `risk: low` or `risk: high` replaces the tool's own
risk. If matching rules disagree, the stricter one wins. Reads run when a rule or a `reads` entry
allows them. You can also define your own labels:

```yaml
autonomy: careful
labels:
  careful: {low: run, high: ask}
```

If a run needs you and can't ask in the terminal, it saves its progress and stops. Later:

```
autobot-flow status
autobot-flow approve ITEM_ID     # or: deny ITEM_ID, or: answer ITEM_ID "text"
autobot-flow resume RUN_ID
```

If a change was interrupted or failed with an unexpected error, autobot-flow **never repeats it by
itself**. It asks whether the change happened: answer `done` if it did, or `retry` if it didn't.

## Run as a service

`autobot-flow serve` runs the saved plan behind a small HTTP API (standard library only, no new
dependency). Callers submit runs, poll status, and answer anything a run holds for a person, over the
same rules, approvals and records as the CLI.

```
autobot-flow serve --check                 # show what would be held for a person, then exit
autobot-flow serve                          # bind 127.0.0.1:8080; prints a bearer token
autobot-flow serve --require-no-holds       # refuse to start if any tool would always need a person
```

It binds `127.0.0.1:8080` by default and prints a bearer token the client must send; `--no-auth`
drops tokens for loopback-only use. A fully-autonomous plan must be confirmed with
`--allow-fully-autonomous`. For containers and Kubernetes, see the `Dockerfile`, `deploy/compose.yaml`
and `deploy/kubernetes.yaml`, and the [Deployment wiki page](https://github.com/rupakc/autobot-flow/wiki/Deployment).

## Models

See [docs/models.md](docs/models.md) for the supported providers and coding agents, setup steps, and
which ones have been tested live. Agents use the same simple JSON format for tools with every model,
so you can mix models in one workflow.

## Good to know

- Your `@tool` functions are ordinary Python code. They run with your permissions, not in a sandbox
  (command and code tools can run under limits — see [Sandbox](#sandbox) — but that is a resource and
  accident guard, not a security boundary). Planning and simulation import your tool files, but
  simulation doesn't call the tool functions.
- Simulation checks the plan's structure, rules and order. It can't tell you whether a model will do
  good work, or whether your tools work.
- The AI review is an opinion, not proof. A run can be `completed` even if a check failed, so read
  the review.
- Inputs, conversations and tool results are sent to the models you choose. They're also saved
  unencrypted in `.autobot-flow/runs.db`.
- Calls already in progress can go slightly over a budget limit. Token and cost limits only work
  with models that report them.

## MCP tools

Optional: `pip install "autobot-flow[mcp]"`. Use tools from MCP servers under the same rules,
approvals, records and simulation. Pin a server's tools for review with `autobot-flow mcp pin` and
see what's pinned with `autobot-flow mcp list`. See the
[MCP wiki page](https://github.com/rupakc/autobot-flow/wiki/MCP). Tested with a fake connection and
with a local stdio test server built with the official SDK, on 2026-12-01 and `mcp` 2.3.0. Not tested
with any third-party server.

## Document search

Agents can search Markdown, text, reStructuredText and HTML files in your workflow folder and cite
the passages they find, through one built-in `retrieve` tool. It follows the same rules, records and
simulation as every other tool. The default search is word matching (BM25, written in pure Python)
and needs no new dependency or network. It is not semantic search. Optional `dense` and `hybrid`
retrievers can use a local model (`pip install "autobot-flow[retrieval-local]"`) or a remote
embedding endpoint that you turn on with `allow_remote: true`. Nothing leaves your machine unless
you configure a remote backend, but passages that agents read go to the model provider. Retrieval
doesn't guarantee a correct answer. See the
[Document search wiki page](https://github.com/rupakc/autobot-flow/wiki/Retrieval). Tested with
made-up documents, scripted models and stand-ins for the remote and local embedders, not with a real
embedding server or the real `fastembed` library.

## Sandbox

Command tools and code tools (`command_tool`, `code_tool`) run as child processes under time, CPU,
file-size, open-file and output limits (and memory on Linux), with a throwaway working directory, a
scrubbed environment and confined path arguments. Limits the system can't enforce are reported as
not enforced (`autobot-flow sandbox` shows them). The default is a resource and accident guard, not a
security boundary. An optional Docker/Podman backend reduces risk but doesn't guarantee isolation.
See the [Sandbox wiki page](https://github.com/rupakc/autobot-flow/wiki/Sandbox).

## Evals and hill climbing

Write test cases in a separate `autobot.evals.yaml` and score the saved plan with
`autobot-flow eval` (deterministic checks, exact fractions, dev/validation/holdout splits, and
simulation with fake models and tools). `autobot-flow improve` runs a bounded, recorded, resumable
greedy hill climb over plan text you list as tunable (agent instructions, a step's task, or an agent's
model from options you give). The proposer can never change rules, tools, budgets, graders or the
tunable list. Hill climbing is a local search: it can stop at a local optimum and miss better plans.
A run that fails scores 0, which is a known limitation (a provider error counts against a
candidate). `improve` only writes a proposal; `autobot-flow adopt SESSION` is the one command that
replaces the saved plan. See the [Evals wiki page](https://github.com/rupakc/autobot-flow/wiki/Evals).

## Other agent frameworks

Optional: `pip install "autobot-flow[langchain]"` or `"autobot-flow[openai-agents]"`. Use a LangChain chat
model or tool in autobot-flow, or let LangChain, LangGraph and OpenAI Agents SDK agents call chosen
autobot-flow tools through a governed toolbox, so each call still passes the rules and is recorded. Tested
with fakes and offline against langchain-core 1.8.5 and openai-agents 0.26.2, not with a live provider.
LangChain tools whose schemas use JSON Schema keywords outside the supported subset (such as `pattern` or
`oneOf`) are rejected when wrapped. See the [Frameworks wiki page](https://github.com/rupakc/autobot-flow/wiki/Frameworks).

## What's next

The six planned features — MCP tools, document search, the sandbox, evals and hill climbing, the
HTTP service, and the LangChain and OpenAI Agents adapters — have all shipped. Next up: adapters for
more frameworks (CrewAI, LlamaIndex, Pydantic AI), cloud-specific templates, a Postgres store, and
more testing against live providers. See the
[Roadmap](https://github.com/rupakc/autobot-flow/wiki/Roadmap) and the [CHANGELOG](CHANGELOG.md), or
the [full design](docs/superpowers/specs/2026-11-30-autobot-flow-design.md) for the original vision.

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md). Run `uv sync`, then `make check`.

## License

MIT. Copyright (c) 2026 Rupak Chakraborty.
