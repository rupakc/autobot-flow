# Configuration

```yaml
goal: >
  Read new support emails, draft a reply using our help articles,
  and create a ticket when a person needs to step in.
inputs:
  mailbox: Which mailbox to read
outputs:
  summary: What was done for each email
evaluation:
  - Every factual statement cites a help article.
models:
  default: openai:MODEL_NAME
  planner: anthropic:MODEL_NAME
  reviewer: gemini:MODEL_NAME
tools: [support_tools.py]
autonomy: careful
labels:
  careful: {low: run, high: ask}
reads:
  - {action: read_*}
rules:
  - {action: create_ticket, effect: allow, when: {project: SUPPORT}}
  - {action: delete_*, effect: deny}
budget: {model_calls: 50, minutes: 10}
```

| Setting | Default | What it does |
|---|---|---|
| `version` | `1` | The config format. Only version 1 works. |
| `name` | Folder name | The workflow's name. |
| `goal` | Required | What you want done. |
| `inputs` | None | Input names and descriptions. Each run must include all of them, and no others. |
| `outputs` | None | Tells the final step what to return. The format isn't checked. |
| `evaluation` | None | What the AI reviewer checks. |
| `models` | None | Names your models. You need `default`. `planner` and `reviewer` are optional. Plans can use any name in this list. |
| `tools` | None | Python files, relative to the config file. |
| `autonomy` | `semi-autonomous` | A built-in level or one from `labels`. |
| `labels` | None | Your own levels. Set `low` and `high` to `run` or `ask`. You can't change the built-in ones. |
| `rules` | None | Rules for any tool. |
| `reads` | None | Rules that only apply to tools marked as reads. |
| `knowledge` | None | Local document sources for the built-in `retrieve` tool. See [Document search](Retrieval). |
| `sandbox` | Defaults | Limits for command and code tools. See [Sandbox](Sandbox). |
| `budget` | No limits | See below. |

You can also use a `.md` or `.txt` file that contains only the goal. It can't name a model, so pass one using the [Python API](Python-API).

## Usage limits

| Limit | What it counts |
|---|---|
| `model_calls` | Model calls, including the final review. Planning isn't included. |
| `actions` | Tool calls that start. Blocked and denied calls aren't included. |
| `tokens` | Input and output tokens. The model must report both. |
| `usd` | Cost. The model must report it. Put quotes around decimals, such as `"0.50"`. Without quotes, you get an `E_TYPE` error. |
| `minutes` | Time since the run was started or last resumed. This limit starts again each time you resume. |

The other limits cover the whole run. Calls already in progress can go slightly over a limit.

## MCP servers

The optional `mcp` setting lists MCP servers (a command or a URL). Pin their tools with `autobot-flow mcp pin`. Secrets are named with `env_from` and `headers_from`, never written in the file. Changing a server or its `expose` list makes the plan stale; changing only `facts`, `timeout` or `rules` doesn't. See [MCP tools](MCP).

## Changing the config

If you change the goal, inputs, outputs, evaluation or list of tool files, make a new plan. You can change models, rules, autonomy and limits without one, as long as the plan's model names still exist.

A resumed run keeps the goal, plan, rules, autonomy and configured models it started with. It uses your **current tool code**. If you passed tools or models in Python, pass them again when you resume.

## Reserved settings (rejected for now)

`scenarios`, `verification.allow_model_checks`, `amendments: ask` and `on_expired: stop` give an `E_UNAVAILABLE` error. Unsupported rule settings, such as `limit`, also give an error instead of being ignored.
