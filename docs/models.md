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
| `perplexity` | - | unavailable (see Limits) |
| `claude-code` | the `claude` command, logged in | live-tested 2026-12-01 with Claude Code 2.1.332 |
| `codex` | the `codex` command, logged in | tested with a fake command |
| `gemini-cli` | the `gemini` command, logged in | tested with a fake command |
| `qwen-code` | the `qwen` command, logged in | tested with a fake command |
| `opencode` | - | unavailable (see Limits) |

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

From Python: `create_model("openai:<model-name>")` returns a model; `available()` lists each provider
with `ready` and a `hint`. It only looks at environment variables and installed commands.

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

Claude Code reports `total_cost_usd` even on a subscription, so the cost in a `Completion` from
`claude-code` may be an estimate and not money you were charged. Other commands report no cost.

## Limits

- Live tests: only Claude Code. Everything else was tested against a local fake server or a fake
  command written from the docs below, not against the real service.
- `perplexity`: the Sonar chat-completions page says support ends 2026-09-27, and its replacement
  (Agent API, `/v1/agent`) uses `input`/`output` and is not OpenAI-compatible. Left unavailable.
- `opencode`: the docs I could reach do not document `opencode run` options, stdin, JSON output or a
  way to turn off tools. Left unavailable.
- `qwen`: the Alibaba docs give a workspace-specific base URL, so you must supply it. The docs were
  inconsistent about which region a URL belongs to; check yours in the console.
- `gemini` (OpenAI-compatible endpoint): JSON mode, usage fields and error format are not documented
  on the page I read. Usage is read if present.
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
  process-tree stop (`taskkill /T /F`) was not run here.

## Sources checked (2026-12-01)

- Anthropic Messages API: https://platform.claude.com/docs/en/api/messages and
  https://platform.claude.com/docs/en/api/errors (also the `claude-api` skill's curl examples for
  the `x-api-key` and `anthropic-version` headers)
- OpenAI Chat Completions: https://developers.openai.com/api/reference/resources/chat
- Gemini OpenAI compatibility: https://aistudio.google.com/docs/openai
- DeepSeek JSON mode: https://api-docs.deepseek.com/guides/json_mode
- Qwen / Alibaba Model Studio: https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope
  and https://www.alibabacloud.com/help/en/model-studio/json-mode
- Perplexity: https://docs.perplexity.ai/api-reference/chat-completions-post
- Codex: https://learn.chatgpt.com/docs/non-interactive-mode and
  https://learn.chatgpt.com/docs/developer-commands?surface=cli
- Gemini CLI: https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/headless.md,
  .../docs/cli/cli-reference.md and .../docs/cli/plan-mode.md
- Qwen Code: https://qwenlm.github.io/qwen-code-docs/en/users/features/headless/ and
  https://qwenlm.github.io/qwen-code-docs/en/users/features/approval-mode/
- OpenCode: https://opencode.ai/docs/cli/, /docs/config/ and /docs/permissions/
- Claude Code: `claude --help` (2.1.332) and two live calls on 2026-12-01
