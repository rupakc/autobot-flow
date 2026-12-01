# Other agent frameworks

autobot-flow can use a LangChain chat model as one of its models, and a LangChain tool as one of its tools. autobot-flow's own loop stays in charge: the foreign object is only a function behind its gate.

**Support level: contract-tested with fakes.** The tests use stand-in framework modules and a real run store, with no network. Not tested with any real provider or service.

## Install

Each framework is an optional extra. The base install never imports one.

```sh
pip install "autobot-flow[langchain]"
```

If the extra is missing, the adapter raises `FrameworkMissing` (an `ImportError`) that names this command.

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

## Limits

- A foreign tool is **trusted code that may do anything inside its one call**. autobot-flow governs the call, not what happens inside it.
- This is not a sandbox and not a security boundary against hostile code.
