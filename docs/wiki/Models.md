# Models

Write models as `provider:model`. Only the first colon separates them.

| Type | Providers | Testing |
|---|---|---|
| APIs | `anthropic`, `openai`, `gemini`, `deepseek`, `qwen`, `perplexity` | Fake servers |
| Servers that work like OpenAI's API | `openai-compatible` | Fake server |
| Coding agent | `claude-code` | The real service, on 1 December 2026 with Claude Code 2.1.332 |
| LangChain chat model (`LangChainModel`, Python object) | `autobot-flow[langchain]` | Fakes, and offline against langchain-core 1.8.5 on 1 December 2026 |
| Other coding agents | `codex`, `gemini-cli`, `qwen-code`, `opencode` | Fake commands |

The OpenAI Agents SDK is not a model provider. See [Other agent frameworks](Frameworks).

Coding agents can use `default` as the model name, such as `codex:default`. See the [model setup guide](https://github.com/rupakc/autobot-flow/blob/main/docs/models.md) for keys, commands and how each connection works.

## One format for every model

The model replies with one of these JSON messages each turn:

```json
{"type": "tool", "tool": "read_order", "arguments": {"order_id": "42"}}
{"type": "ask", "question": "Which account should I use?"}
{"type": "final", "output": "Finished"}
```

autobot-flow runs the tools, so each model only needs to send and receive text. If a reply doesn't fit the format, the agent is told what's wrong and can try again. Each step can have up to 20 model replies, including ones that don't fit.

## Coding agents

autobot-flow uses coding agents only to write text. Each connection tries to turn off the agent's own tools, but how well that works depends on the agent and its settings. **A coding agent's own tools don't go through your autobot-flow rules or records.** Before using one, read its section in the [model setup guide](https://github.com/rupakc/autobot-flow/blob/main/docs/models.md).
