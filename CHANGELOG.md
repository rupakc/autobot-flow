# Changelog

All notable changes are recorded here. The project follows semantic versioning; APIs may change
before 1.0.

## Unreleased

## 0.3.0 - 2026-12-01

- **Added:** MCP tools (optional extra `autobot-flow[mcp]`). List MCP servers in the config, pin
  their tools with `autobot-flow mcp pin`, and agents use them as `mcp.<server>.<tool>` under the
  same rules, approvals, records and simulation. Tested with a fake connection and a local stdio
  test server built with the official SDK, not with any third-party server.
- **Note:** the `mcp` extra needs `pydantic>=2.12`, so installing it can raise your pydantic version.
  The base install is unchanged.

## 0.2.1 - 2026-12-01

- **Fixed:** a `reviewer` model passed only from Python is now used for the AI review. Before, the
  `default` model was used instead.
- **Docs:** added an interactive website, developer docs, a wiki and a comparison with links to its
  sources.

## 0.2.0 - 2026-12-01

Two more ways to connect a model.

- **Models:** added `perplexity` (the Agent API, `PERPLEXITY_API_KEY`) and `opencode` (the `opencode`
  command, with every tool denied). Both are tested with a fake server or fake command only.

## 0.1.0 - 2026-12-01

The first working release. Describe a workflow in plain text, then plan, simulate and run it with a
team of AI agents.

- **Planning:** a model turns your goal into agents and steps. It can ask you questions first. The
  plan is checked, and the model gets up to three tries to fix any problems. You can review and edit
  the saved plan.
- **Simulation:** try a plan without calling models or tool functions. See the order of the steps,
  which tools would be used, and what would need your approval or be blocked.
- **Runs:** independent steps run in parallel. Progress is saved, so you can resume after a pause or
  failure. Interrupted changes are never repeated automatically.
- **Your choice of autonomy:** `supervised`, `semi-autonomous`, `fully-autonomous` or your own label,
  with rules for each tool. If no rule matches, you are asked.
- **Tools:** use Python functions with the `@tool` decorator. They work the same way with every model.
- **Models:** connect to AI providers, local OpenAI-compatible servers and coding agents. See
  `docs/models.md` for the list and how each one was tested.
- **AI review** against your own criteria, and limits on time, model calls, tool calls, tokens and cost.
- A command-line tool, a Python API, and a working example from `autobot-flow init`.
