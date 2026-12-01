# Extending

## Add a tool

Decorate a Python function with `@tool`. Add its file to `tools` in the config, or pass the function in Python. See [Tools](Tools).

## Add an MCP server

List it under `mcp` in the config and run `autobot-flow mcp pin`. See [MCP tools](MCP).

## Add a model

Any object with a `name` and this async method can be a model:

```python
from autobot_flow import Workflow
from autobot_flow.adapters.base import Completion, ModelError


class MyModel:
    name = "my-company:my-model"

    async def complete(self, messages, *, json_output=False, timeout=300.0):
        try:
            text = await call_my_service(messages, timeout)  # replace with your own code
        except TimeoutError as exc:
            raise ModelError("the service took too long", retryable=True) from exc
        return Completion(text=text, model=self.name)


workflow = Workflow.from_file("autobot.yaml", models={"default": MyModel()})
```

- Each message has a `role` (`system`, `user` or `assistant`) and `content`.
- When `json_output` is true, return one JSON object as text.
- `retryable` gives your own code extra information. The runner doesn't retry the call, so add any retries to your model.
- To use a token limit, include both `input_tokens` and `output_tokens`. To use a cost limit, include `cost_usd` as a `Decimal`.
- Pass the model again when you resume.

## Use it with another framework

There are ready-made adapters for LangChain and the OpenAI Agents SDK. See [Other agent frameworks](Frameworks). For any other framework you can still call it from a tool or model. Anything a foreign framework does inside that call **isn't covered by autobot-flow's rules, records or simulation**. If it can change anything, put it in a tool and mark it as a high-risk change.

## Contribute

Read the [contributing guide](https://github.com/rupakc/autobot-flow/blob/main/CONTRIBUTING.md). Then run:

```sh
uv sync
make check
```

Tests should use fake services and never need real API keys. Only say a connection has been tested with the real service if it has, and include the date and version. Base dependencies are limited to Pydantic, PyYAML and jsonschema.
