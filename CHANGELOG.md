# Changelog

All notable changes are recorded here. The project follows semantic versioning; APIs may change
before 1.0.

## [Unreleased]

- **Docs:** install instructions now use PyPI (`pip install autobot-flow`, available since 0.3.0);
  README, wiki and the website were refreshed so every feature, command and roadmap entry matches the
  shipped 0.9.0 code.

## [0.9.0] - 2026-12-02

- **Changed:** the service `submit` scope no longer sees step error strings or the errors map; those are `operate` only (run output and review stay visible to submit).
- **Security:** the CI dependency audit now covers the optional extras (mcp, retrieval-local, langchain, openai-agents).
- **Tests:** the pre-push rule-detection tests use deterministic secret values to remove a rare gitleaks flake.

## [0.8.0] - 2026-12-01

- **Added:** framework adapters. Use LangChain chat models as autobot-flow models (`LangChainModel`) and LangChain tools as gated tools (`from_langchain_tool`, `schema_tool`), behind the same rules, approvals, records and simulation. Wrapped tools default to high-risk changes.
- **Added:** expose autobot-flow tools to LangChain, LangGraph and the OpenAI Agents SDK through a governed toolbox (`Workflow.toolbox([...])`, `GovernedToolbox`), so every foreign tool call still passes the authority gate and is recorded. `GovernedToolbox.simulated(...)` supports offline tests.
- **Added:** optional extras `langchain` and `openai-agents`, lazily imported; the base install still imports no framework. Verified offline against langchain-core 1.8.5 and openai-agents 0.26.2 (`make check-frameworks` and a separate CI job). LangGraph itself and a full OpenAI Agents SDK run were not tested, and nothing was tested with a live provider.
- **Changed:** `Workflow(tools=...)` and `collect` also accept ready-made `Tool` objects; `_StepHost` is now the public `StepHost` (no behavior change).
- **Note:** wrapped tool schemas must use the supported JSON Schema subset. LangChain tools that use `pattern`, `oneOf` and similar keywords are rejected with `E_TOOL` when wrapped (fails closed).

## [0.7.0] - 2026-12-01

- **Added:** `autobot-flow serve`: run a saved plan as a long-lived HTTP service (standard library only). Runs are stored in the same SQLite file as a queue and resume after a restart. Actions that need a person are held, never answered by the service; only the operator route or the command line can answer them. Submit and operator token scopes, idempotent submits, a hold forecast (`serve --check`, `--require-no-holds`), crash-loop quarantine, and one service per state directory.
- **Added:** a multi-stage, non-root Dockerfile, example Compose and Kubernetes files (the Kubernetes example is not tested on a live cluster), and a deployment guide.
- **Changed:** `run` and `resume` refuse (exit code 2) while a service is running on the same state directory.
- **Changed:** the run store gains two additive tables, `submissions` and `journal`; existing databases upgrade in place.

## [0.6.0] - 2026-12-01

- **Added:** evals. Write cases in a separate `autobot.evals.yaml` and score the saved plan with `autobot-flow eval` (deterministic checks, exact fractions, dev/validation/holdout splits, simulation with fake models and tools).
- **Added:** `autobot-flow improve`, a bounded, recorded, resumable greedy hill climb over plan fields the author lists as tunable (agent instructions, a step's task, an agent's model from listed options). The proposer can never change rules, policy, tools, limits or graders. Hill climbing is a local search: it can stop at a local optimum and miss better plans. A run that fails scores 0, so a provider error counts against a candidate; this is a known limitation. Nothing is adopted automatically: `autobot-flow adopt SESSION` is the only command that replaces the saved plan. No new dependency.
- **Note:** evals and the hill climb were tested with scripted and fake models, not with a real provider run.

## [0.5.0] - 2026-12-01

(There is no 0.4.0 — the sandbox and document search shipped together in 0.5.0.)

- **Added:** command tools and code tools (`command_tool`, `code_tool`) that run as child processes under limits, with a throwaway working directory, a scrubbed environment, confined path arguments and a kill-on-limit rule; new `autobot-flow sandbox` report command and `sandbox:` config section. The default sandbox is a resource and accident guard, not a security boundary; limits the system can't enforce are reported as not enforced. Optional Docker/Podman backend for stronger separation (it reduces risk and does not guarantee isolation). Plain `@tool` functions are still not sandboxed. No new dependency.
- **Added:** document search. A `knowledge` config section and a built-in `retrieve` tool let agents search Markdown, text, reStructuredText and HTML files in the workflow folder and cite passages. The default retriever is BM25 word matching with no new dependency (it is not semantic search). Optional `dense` and `hybrid` retrievers use a built-in hashing embedder (not semantic), an opt-in remote OpenAI-compatible endpoint (`allow_remote: true`), or a local model from the new optional extra `autobot-flow[retrieval-local]`. Indexes are built per run, recorded in the run store before anything is written, and checked by SHA-256. `Workflow.indexes(run_id)` lists them.
- **Added:** tools can receive a run context and provide their own simulation fake.
- **Note:** document search was tested with made-up documents, scripted models, and stand-ins for the remote and local embedders, not with a real embedding server or the real `fastembed` library.

## [0.3.0] - 2026-12-01

- **Added:** MCP tools (optional extra `autobot-flow[mcp]`). List MCP servers in the config, pin
  their tools with `autobot-flow mcp pin`, and agents use them as `mcp.<server>.<tool>` under the
  same rules, approvals, records and simulation. Tested with a fake connection and a local stdio
  test server built with the official SDK, not with any third-party server.
- **Note:** the `mcp` extra needs `pydantic>=2.12`, so installing it can raise your pydantic version.
  The base install is unchanged.

## [0.2.1] - 2026-12-01

- **Fixed:** a `reviewer` model passed only from Python is now used for the AI review. Before, the
  `default` model was used instead.
- **Docs:** added an interactive website, developer docs, a wiki and a comparison with links to its
  sources.

## [0.2.0] - 2026-12-01

Two more ways to connect a model.

- **Models:** added `perplexity` (the Agent API, `PERPLEXITY_API_KEY`) and `opencode` (the `opencode`
  command, with every tool denied). Both are tested with a fake server or fake command only.

## [0.1.0] - 2026-12-01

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

[Unreleased]: https://github.com/rupakc/autobot-flow/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/rupakc/autobot-flow/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/rupakc/autobot-flow/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/rupakc/autobot-flow/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/rupakc/autobot-flow/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/rupakc/autobot-flow/compare/v0.3.0...v0.5.0
[0.3.0]: https://github.com/rupakc/autobot-flow/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/rupakc/autobot-flow/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/rupakc/autobot-flow/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/rupakc/autobot-flow/releases/tag/v0.1.0
