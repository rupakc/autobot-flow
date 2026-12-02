# Tools

A tool is a Python function that agents can use. Its docstring and type hints tell agents how to use it.

```python
from autobot_flow import ToolError, tool


@tool(effect="read")
def read_order(order_id: str) -> dict[str, str]:
    """Return one order."""
    ...


@tool(name="add_order_note", effect="change", risk="low")
async def add_note(order_id: str, text: str) -> str:
    """Add a note to an order."""
    if not text:
        raise ToolError("The note can't be empty")
    ...
```

| Option | Default | Meaning |
|---|---|---|
| `name` | Function name | The name used in plans and rules. Each name must be unique. |
| `effect` | `"change"` | Use `"read"` only if the function never changes anything. |
| `risk` | `"high"` | `"low"` or `"high"`. It affects changes, not reads. |

## How tools work

- Every argument needs a type hint. `*args`, `**kwargs` and positional-only arguments aren't supported.
- Arguments are checked before your rules, so defaults and converted values are included. Extra arguments are rejected.
- Results must be something Pydantic can turn into JSON. Agents see up to 50,000 characters.
- Normal functions run in a separate thread. `async` functions run in autobot-flow's event loop. Tools used by parallel steps can run at the same time, so make sure that's safe.

## Errors

| What happens | Read | Change |
|---|---|---|
| The tool raises `ToolError` | The agent sees the error | The agent sees the error. **Only use this if nothing changed.** |
| The tool raises another error | The agent sees the error | The run waits and asks you what happened |
| The program stops before the result is saved | Resuming can run it again | When you resume, it asks you what happened |

**Stopping a run may not stop a normal tool that's already running in its thread.** This can happen if you reach the time limit. Set timeouts in your tools, and check that the work has stopped before you resume or choose `retry`.

## MCP tools

Tools from MCP servers can be used too, as `mcp.<server>.<tool>`. See [MCP tools](MCP).

## Other kinds of tools

- Command and code tools run as child processes under limits. See [Sandbox](Sandbox).
- The built-in `retrieve` tool searches the documents you list under `knowledge`. See [Document search](Retrieval).
- LangChain tools can be wrapped and used as tools. See [Other agent frameworks](Frameworks).

## Security

`@tool` functions are normal Python code and run with your permissions, not in a sandbox. Command and code tools can run as child processes under limits; see [Sandbox](Sandbox). Stopping a run kills a sandboxed process group. The sandbox is a resource and accident guard, not a security boundary. Every command that opens a workflow also runs the top-level code in its tool files, including `plan`, `simulate` and `status`. Keep changes inside tool functions, and only use files you trust.
