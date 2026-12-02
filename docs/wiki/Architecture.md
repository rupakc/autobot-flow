# Architecture

```mermaid
flowchart LR
    G[Goal and config] --> P[Planner model]
    P --> C[Plan checks]
    C -- up to 3 fixes --> P
    C --> F[Plan you can edit]
    F --> S[Simulation]
    F --> R[Runner]
    S -. uses with fake models and tools .-> R
    R --> A[Agents]
    A --> M[Models]
    A --> X[Rules]
    X --> T[Tools]
    R <--> D[(SQLite)]
    R --> V[AI review]
    A -. optional .-> K[Document search and sandbox]
    A -. optional .-> MCP[MCP servers]
    SV[HTTP service] --> R
    E[Evals] --> R
```

**Models suggest what to do. Ordinary code checks, controls and records it.** This reduces how much you need to trust a model. But models still choose tool arguments and write the results, so checks and approvals don't guarantee good work.

## What happens in a run

1. `Workflow` loads the config, rules and tools. `run` also checks that the plan is valid and up to date.
2. `RunStore` saves the config, plan and inputs.
3. `Runner` starts each step when everything it's waiting for is done.
4. Each agent gets its task, the workflow goal, your inputs and planning answers, and the outputs of the steps it waits for. If it's the result step, it also gets the expected outputs. It can only use the tools in its plan.
5. For each tool call, the runner checks the arguments, then your rules. If needed, it asks you. Before the tool runs, it checks the limit on tool calls and saves the call. Afterwards, it saves the result.
6. After all steps finish, the reviewer checks the result if you set `evaluation`. The result and review are saved.

## Parts of the code

| Part | Job |
|---|---|
| [`spec`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/spec) | Reads and checks configs, plans and values. It doesn't import any other part of the project. |
| [`authority`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/authority) | Applies your rules. It only imports `spec` from the project. |
| [`compiler`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/compiler) | Asks a model for a plan and sends problems back to be fixed. |
| [`harness`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/harness) | Runs an agent's conversation and reads its JSON replies. |
| [`actions`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/actions) | Turns Python functions into tools. |
| [`adapters`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/adapters) | Connects to APIs and coding agents. |
| [`store`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/store) | Saves runs in SQLite. |
| [`service`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/service) | Runs the saved plan as an HTTP service with a SQLite-backed queue. Only the command line imports it. |
| [`retrieval`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/retrieval) | Searches documents for the built-in `retrieve` tool. See [Document search](Retrieval). |
| [`sandbox`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/sandbox) | Runs command and code tools as child processes under limits. See [Sandbox](Sandbox). |
| [`evals`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/evals) | Scores plans against cases and searches for better ones. See [Evals](Evals). |
| [`adapters/frameworks`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/adapters/frameworks) | Connects LangChain and the OpenAI Agents SDK. See [Other agent frameworks](Frameworks). |
| [`app`](https://github.com/rupakc/autobot-flow/tree/main/src/autobot_flow/app) | Includes the runner, simulator, Python API and command-line tool. |

`kernel`, `effects` and `testing` are reserved folders that are currently empty. Import rules are checked automatically.

## Design choices

| Choice | Benefit | Downside |
|---|---|---|
| A plan file | You can review, edit and compare it | Some config changes need a new plan |
| A small engine of our own | The same rules and saved progress with every model | Fewer features than established frameworks |
| JSON text messages | Works the same way with every model | Doesn't use each provider's own tool features |
| SQLite | Nothing else to set up | Made for one computer, not several servers |
| Ask when a result is unknown | No automatic repeats | Someone may need to check |

The [full design](https://github.com/rupakc/autobot-flow/blob/main/docs/superpowers/specs/2026-11-30-autobot-flow-design.md) also covers **features that aren't built yet**. This wiki only covers what's in 0.9.0, except for the [roadmap](Roadmap).
