# Other agent frameworks

autobot-flow works with other agent frameworks in two directions.

- **Use their parts.** A LangChain chat model becomes one of autobot-flow's models, and a LangChain tool becomes one of its tools. autobot-flow's own loop stays in charge, and the foreign object is only a function behind its gate.
- **Let their agents use yours.** An agent that runs in LangChain or the OpenAI Agents SDK can call tools you choose. The same LangChain tools are what LangGraph agents accept, but no LangGraph agent has been run (LangGraph itself is untested). Each call is checked against your rules and saved before it runs.

**Support level: contract-tested with fakes**, and also tested offline against the real libraries (below). Not tested with any real model provider or service.

| Integration | Direction | Tested against the real library (offline) |
|---|---|---|
| LangChain chat model as a model | use their parts | `langchain-core` 1.8.5 on 2026-12-01 |
| LangChain tool as a tool | use their parts | `langchain-core` 1.8.5 on 2026-12-01 |
| Tools for LangChain and LangGraph agents | let their agents use yours | `langchain-core` 1.8.5 on 2026-12-01 (LangGraph itself was not installed) |
| Tools for OpenAI Agents SDK agents | let their agents use yours | `openai-agents` 0.26.2 on 2026-12-01 (construction and the handler; no agent run) |

"Offline" means the tests use the libraries' own fake models and classes with sockets blocked. Run them with `make check-frameworks`.

## Install

Each framework is an optional extra. The base install never imports one.

```sh
pip install "autobot-flow[langchain]"       # langchain-core>=1.0,<2
pip install "autobot-flow[openai-agents]"   # openai-agents>=0.26,<0.27
```

If an extra is missing, the adapter raises `FrameworkMissing` (an `ImportError`) that names the command to run.

## Use a LangChain chat model

Build the chat model yourself, with your own keys, and pass it in Python. There is no `provider:model` string for it, because autobot-flow never reads framework credentials.

```python
from autobot_flow import Workflow
from autobot_flow.adapters.frameworks.langchain_model import LangChainModel

model = LangChainModel(my_chat_model)  # a langchain_core BaseChatModel you built
workflow = Workflow.from_file("autobot.yaml", models={"default": model})
```

- The object must be a chat model. Agents, graphs and models with tools bound are refused at construction, because their own tools would skip autobot-flow's rules.
- The name is `langchain:` plus the model's name. Pass `name="provider:model"` to choose one.
- A reply with tool calls is an error. autobot-flow uses its own JSON text format, and `json_output` is ignored.
- Token counts are used only when the model reports them as integers. Cost is `None` unless you pass a price (USD per million tokens). autobot-flow ships no price table. A token or USD limit fails the run closed when usage or cost isn't reported.
- LangChain models retry inside themselves. Those retries aren't counted in the `model_calls` limit. Set `max_retries=0` on the model, or accept that the limit counts logical calls.

```python
from decimal import Decimal

from autobot_flow.adapters.frameworks.langchain_model import LangChainModel, Price

priced = LangChainModel(my_chat_model, price=Price(Decimal("3"), Decimal("15")))
```

## Use a LangChain tool

```python
from autobot_flow import Workflow
from autobot_flow.actions.langchain_tools import from_langchain_tool

lookup = from_langchain_tool(my_langchain_tool, prefix="lc_")
workflow = Workflow.from_file("autobot.yaml", tools=[lookup])
```

- A wrapped tool is a **high-risk change** by default. Only your code, at this call, can mark it `effect="read"` or `risk="low"`. The tool's own metadata, tags and read-only hints are never read.
- It follows the same rules, approvals, records and simulation as a Python `@tool`. In a simulation the foreign tool is never called.
- The tool must have an argument schema (a dict, or a Pydantic model). Only the JSON Schema subset autobot-flow supports is accepted, with local `#/$defs/...` references only.
- A tool built with `handle_tool_error` or `handle_validation_error` is rejected for a change, because those options turn errors into ordinary text and would hide an unknown result. They are allowed for `effect="read"`.
- A foreign error is never treated as "nothing changed". A failed change asks you whether it happened, as for any tool.
- Use `prefix` to keep names apart and to write rules such as `lc_*`.

## Let a LangChain or LangGraph agent use your tools

`workflow.toolbox([...])` returns a governed toolbox. You must list the tool names to expose; there is no "everything". The adapters turn the toolbox into framework tools.

```python
from autobot_flow import Workflow, tool
from autobot_flow.adapters.frameworks.langchain_outbound import langchain_tools


@tool(effect="change")
def add_note(order: str, text: str) -> str:
    """Add a note to an order."""
    return "noted"


workflow = Workflow.from_file("autobot.yaml", tools=[add_note])
box = workflow.toolbox(["add_note"])
tools = langchain_tools(box)  # give these to a LangChain or LangGraph agent
```

```python
from autobot_flow.adapters.frameworks.openai_agents_outbound import function_tools

sdk_tools = function_tools(box)  # give these to an OpenAI Agents SDK agent
```

How it works:

- Only calls that go through the toolbox are checked. Each one goes through the same code the runner uses: check the arguments, apply the rules (deny, then ask, then allow), ask for approval, count the action, **save the call**, run the tool, save the result.
- The adapters get only a two-method object. They never see the store, the rules or a tool's function, and the framework's own context, user or "approved" flags are ignored.
- Tool results come back as text, including `Error:` and `Blocked:` messages. Nothing is raised to the framework for a rule outcome.
- Calls run one at a time. A tool can't call back into the toolbox.
- The toolbox creates an ordinary run in your `.autobot-flow/runs.db`. It shows up in `status` and its approvals show up in `waiting`. Resuming it calls no model.

### Approvals

A foreign agent can't wait for a person, so nothing blocks. When the answer is "ask", nothing runs, and the call returns text such as "Approval needed. Ask a person to answer item `ab12cd34`, then call this tool again with the same arguments."

```python
for item in box.pending():
    print(item.id, item.prompt)
box.answer(item_id, "approve")  # or workflow.answer(item_id, "approve")
```

Then the agent calls the tool again with the same arguments, and it runs once. The same request made again after it finished is a new invocation and needs its own approval. If a change fails, the toolbox does not repeat it. It asks whether the change happened (answer `done` or `retry`).

### Try it offline

`GovernedToolbox.simulated(...)` uses a temporary database and replaces every tool function with a fake that returns `{"simulated": true}`. The real rules still apply. Approvals are not answered unless you pass `auto_approve=True`, which exists only on the simulated toolbox.

```python
from autobot_flow.app.toolbox import GovernedToolbox

box = GovernedToolbox.simulated(workflow.config, workflow.tools, ["add_note"], auto_approve=True)
# run your agent with a fake model, then:
print(box.approvals)  # the tools it would have asked about
box.close()
```

## What is not controlled

- what a foreign tool does inside its call isn't controlled. autobot-flow governs the one call, not what happens inside it.
- Whatever else the foreign agent does: its own tools, its own model calls and their cost, its memory, its handoffs and sub-agents. If it can reach the network or files by another path, autobot-flow can't stop it or detect it.
- A framework's own retry of a failed call is treated as a new request. An identical unfinished call asks instead of repeating.
- LangChain model retries inside the model aren't counted in the `model_calls` limit.

This is the governed, trusted-code level, for tools only. It is not a sandbox and not a security boundary against hostile code.

Not built: MCP through these adapters (see [MCP tools](MCP)), CrewAI, LlamaIndex, Pydantic AI, Google ADK, Microsoft Agent Framework, running a whole foreign agent as a workflow step, streaming and tracing.
