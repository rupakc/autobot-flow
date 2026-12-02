# Models

autobot-flow talks to a model by a name like `provider:model`. Only the first colon splits the name, so
`openai-compatible:ft:org:name` uses the model `ft:org:name`. You always choose the model name yourself,
except that the local commands accept `default` (the command's own default model).

| Provider | Needs | Status |
|---|---|---|
| `anthropic` | `ANTHROPIC_API_KEY` | tested with a fake server |
| `openai` | `OPENAI_API_KEY` | tested with a fake server |
| `gemini` | `GEMINI_API_KEY` | tested with a fake server |
| `deepseek` | `DEEPSEEK_API_KEY` | tested with a fake server |
| `qwen` | `DASHSCOPE_API_KEY` and `AUTOBOT_FLOW_BASE_URL` (your workspace's compatible-mode URL) | tested with a fake server |
| `openai-compatible` | `AUTOBOT_FLOW_BASE_URL`; `AUTOBOT_FLOW_API_KEY` is optional | tested with a fake server |
| `perplexity` | `PERPLEXITY_API_KEY` | tested with a fake server |
| `claude-code` | the `claude` command, logged in | live-tested 2026-12-01 with Claude Code 2.1.332 |
| `codex` | the `codex` command, logged in | tested with a fake command |
| `gemini-cli` | the `gemini` command, logged in | tested with a fake command |
| `qwen-code` | the `qwen` command, logged in | tested with a fake command |
| `LangChainModel` (Python object) | `autobot-flow[langchain]` and a LangChain chat model you create | tested with fakes; offline against langchain-core 1.8.5 on 2026-12-01 |
| `opencode` | the `opencode` command, with a model you have set up (`opencode:default` uses its own default) | tested with a fake command |

## Setup

An API:

```sh
export OPENAI_API_KEY=...        # your key
# autobot.yaml: models: {default: "openai:<model-name>"}
```

A local server (Ollama, llama.cpp, vLLM and similar; use the base URL up to and including `/v1`):

```sh
export AUTOBOT_FLOW_BASE_URL=http://localhost:11434/v1
# AUTOBOT_FLOW_API_KEY only if the server wants one
# autobot.yaml: models: {default: "openai-compatible:<model-name>"}
```

Claude Code (uses your normal `claude` login, no API key):

```sh
# autobot.yaml: models: {default: "claude-code:default"}      (or claude-code:<model>)
```

From Python: `from autobot_flow.adapters.registry import create_model, available`. Then
`create_model("openai:<model-name>")` returns a model, and `available()` lists each provider with
`ready` and a `hint`. It only looks at environment variables and installed commands.

## How each one is called

- API calls use only the standard library. The key is sent only in the header the provider documents
  (`x-api-key` for Anthropic, `Authorization: Bearer` for the rest). Redirects to another host are
  refused. HTTP 408, 409, 429, 5xx and connection errors are retried twice; `Retry-After` is
  respected up to 30 seconds. Empty, refused and cut-off replies are errors. Token counts are read when
  the reply has them; cost is always `None` for API providers.
- Anthropic: `POST https://api.anthropic.com/v1/messages`, `anthropic-version: 2026-10-21`. System
  messages go in the top-level `system` field. `max_tokens` is required by the API and is set to 16000
  (a ceiling; a reply that reaches it is an error). No JSON mode is used (the documented one needs a
  schema), so the prompt must ask for JSON.
- Perplexity: `POST https://api.perplexity.ai/v1/agent` (the Agent API; the Sonar chat-completions
  API is not used), `Authorization: Bearer`. The model name is Perplexity's `provider/model` form, for
  example `perplexity:openai/<model-name>`. The body is `model`, `input` (a list of
  `{"type": "message", "role", "content"}` items holding the whole conversation, assistant replies
  included), `instructions` (system messages joined, as with Anthropic) and `store: false` (so the
  conversation is not kept for later retrieval). The text is the `output_text` parts of the `message`
  items in `output`. `usage.input_tokens`, `usage.output_tokens` and `usage.cost.total_cost` (USD) fill
  the `Completion`, so this is the one API provider that reports a cost. A `status` other than
  `completed` is an error (`incomplete` is reported as cut off, `failed` shows `error.message`), as
  are a `refusal` part and an empty reply. No JSON mode is used: the only one documented needs a
  JSON schema, so the prompt must ask for JSON. No `max_output_tokens` is sent.
  **Web search and tools:** no `tools` are sent. The quickstart says web search is opt-in, so the
  model answers from what it knows, like the other providers, and nothing in the run can change data.
  The Output Control page's examples show search results without a `tools` field, so if a real call
  shows searches, that needs a live check. To add search later, send `tools: [{"type": "web_search"}]`.
- `json_output` uses `response_format: {"type": "json_object"}` for `openai`, `deepseek` and `qwen`
  (all three document it and require the word JSON in the prompt). `gemini` and
  `openai-compatible` rely on the prompt only: JSON mode is not confirmed for them.
- Commands get one labeled text prompt on stdin, run with no shell in a new empty temporary folder,
  and the whole process tree is stopped on timeout or cancel. They must only return text:

| Command | Options used | Why |
|---|---|---|
| `claude` | `-p --output-format json --tools "" --safe-mode --no-session-persistence` (+ `--model`) | no tools; `--safe-mode` turns off MCP servers, hooks, plugins and CLAUDE.md and keeps login working |
| `codex` | `exec --json --sandbox read-only --skip-git-repo-check --ephemeral --ignore-user-config --ignore-rules -` (+ `-m`) | tools cannot be turned off; read-only sandbox blocks edits |
| `gemini` | `--approval-mode plan --output-format json -p <fixed sentence>` (+ `-m`) | plan mode is read-only; shell commands are not allowed |
| `qwen` | `--approval-mode plan --safe-mode --output-format json -p <fixed sentence>` (+ `-m`) | plan mode is read-only; `--safe-mode` turns off customizations |
| `opencode` | `run --agent autobot-flow-text --format json` (+ `--model provider/model`), with three environment variables set (see below) | all tools denied by a temporary agent |

OpenCode (checked against release v1.19.6, https://github.com/anomalyco/opencode/tree/v1.19.6; the
repo is the one linked from https://opencode.ai):

- The prompt goes on stdin. `opencode run` reads piped stdin when it is not a terminal and uses it as
  the message when no message words are given, so nothing long goes on the command line. The source
  has no length limit (the model's own limit applies).
- `--model` is `provider/model`. OpenCode splits at the first `/`, so the model part may contain more
  slashes and colons. A name without a slash is refused before OpenCode starts. `opencode:default`
  leaves `--model` out and uses OpenCode's own default model.
- `--format json` prints one JSON object per line: `text` events (`part.text`), `step_finish` events
  (`part.reason`, `part.tokens` with `input`, `output`, `reasoning` and `cache.read`/`cache.write`,
  and `part.cost`), `tool_use` and `error` events. Input tokens are `input` plus both cache counts;
  output tokens are `output` plus `reasoning`; steps are added up. The cost is OpenCode's own
  estimate from published prices, not a bill. A last reason of `length` is reported as cut off,
  `content-filter` as refused, anything but `stop` as an error. A `tool_use` event is an error. An
  `error` event, or a non-zero exit, is an error with OpenCode's message.
- **How tools are turned off.** The environment variable `OPENCODE_CONFIG_CONTENT` carries a small
  inline config for this run only. It defines an agent `autobot-flow-text` whose permissions are
  `{"*": "deny"}` and makes it `default_agent`, and `--agent` selects it. OpenCode hides every tool
  whose last matching rule is a deny of `*` from the model, so edits, shell commands, web fetches and
  MCP tools are not offered. Nothing in the user's own settings or login is read or changed. Order
  of precedence in the source: the user's global and project config, then `OPENCODE_CONFIG`, then
  the inline config. Then an agent's permission rules come after all global rules, so the user's
  `permission` settings (including `OPENCODE_PERMISSION`) cannot outrank them. The other variables are
  `OPENCODE_DISABLE_PROJECT_CONFIG=1` and `OPENCODE_DISABLE_AUTOUPDATE=1`. The run also happens in an
  empty temporary folder.
- **What a fake test cannot show:** the tests check the exact options, the environment variables, the
  config, the stdin prompt, the output reading and the refusal of any `tool_use` event. They cannot
  show that a real OpenCode obeys the config; that is from reading the source of v1.19.6, not from
  running it. Not covered: an administrator's managed config (it outranks the inline config by
  design), a same-named agent in the user's own config, and MCP servers or plugins from the user's
  config still starting (their tools stay hidden from the model). A live check should run it once with
  a user config that allows `bash`, and see that no `tool_use` event appears.

Claude Code reports `total_cost_usd` even on a subscription, so the cost in a `Completion` from
`claude-code` may be an estimate and not money you were charged. Other commands report no cost.

## Limits

- Live tests: only `claude-code` has been tested against the real command. Everything else was
  tested against a local fake server or a fake command written from the docs below, not against the
  real service.
- `perplexity`: the Sonar chat-completions API is not used. Its migration page says support ended on
  2026-09-27 and that requests are being moved onto the Agent API. The Agent API docs do not list
  `incomplete_details` values, refusal shapes, or the error codes (401, 429, 5xx), so those are
  handled generically. Model names and web search behaviour were not checked against a real account.
- `opencode`: see the OpenCode notes above. The `--agent` option falls back to the default agent with
  a warning if the name is unknown, which is why the same agent is also set as `default_agent`.
- `qwen`: the Alibaba docs give a workspace-specific base URL, so you must supply it. The docs were
  inconsistent about which region a URL belongs to; check yours in the console.
- `gemini` (OpenAI-compatible endpoint): JSON mode, usage fields and error format are not documented
  on the page checked. Usage is read if present.
- `gemini-cli` and `qwen-code`: the docs do not list token fields, so token counts are `None`. For
  `qwen`, the docs list `plan` as a value of `--approval-mode` and call plan mode read-only, but do
  not show the flag selecting it in headless mode. Treat that as unconfirmed. Gemini plan mode can
  still write `.md` plan files and fetch web pages.
- `codex`: the docs do not define "read-only" in detail, so the command may still read files.
- Message role order: none of the pages say a provider rejects any order, so messages are sent as
  given (Anthropic: system messages are merged into `system`).
- Only the OpenAI-compatible chat format is used; the `DEEPSEEK_API_KEY` and `DASHSCOPE_API_KEY`
  names are the ones autobot-flow reads (DashScope's docs use `DASHSCOPE_API_KEY`).
- Windows: a `.cmd` launcher is run by name with only fixed options and a model name limited to
  letters, digits and `. _ : / @ + -`. The prompt never goes on the command line. The Windows
  process-tree stop (`taskkill /T /F`) is not exercised by the automated tests.

## Sources checked (2026-12-01)

- Anthropic Messages API: https://platform.claude.com/docs/en/api/messages and
  https://platform.claude.com/docs/en/api/errors (for the `x-api-key` and `anthropic-version`
  headers)
- OpenAI Chat Completions: https://developers.openai.com/api/reference/resources/chat
- Gemini OpenAI compatibility: https://aistudio.google.com/docs/openai
- DeepSeek JSON mode: https://api-docs.deepseek.com/guides/json_mode
- Qwen / Alibaba Model Studio: https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope
  and https://www.alibabacloud.com/help/en/model-studio/json-mode
- Perplexity Agent API: https://docs.perplexity.ai/api-reference/agent-post.md,
  https://docs.perplexity.ai/docs/agent-api/quickstart,
  https://docs.perplexity.ai/docs/agent-api/migrate-from-sonar.md and
  https://docs.perplexity.ai/docs/agent-api/output-control.md
- Codex: https://learn.chatgpt.com/docs/non-interactive-mode and
  https://learn.chatgpt.com/docs/developer-commands?surface=cli
- Gemini CLI: https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/headless.md,
  .../docs/cli/cli-reference.md and .../docs/cli/plan-mode.md
- Qwen Code: https://qwenlm.github.io/qwen-code-docs/en/users/features/headless/ and
  https://qwenlm.github.io/qwen-code-docs/en/users/features/approval-mode/
- OpenCode: https://opencode.ai/docs/cli/, /docs/config/ and /docs/permissions/, and the source of
  release v1.19.6 (published 2026-11-17): `packages/opencode/src/cli/cmd/run.ts`, `config/config.ts`,
  `agent/agent.ts`, `permission/index.ts` and `session/llm/request.ts`
- Claude Code: `claude --help` (2.1.332) and two live calls on 2026-12-01
