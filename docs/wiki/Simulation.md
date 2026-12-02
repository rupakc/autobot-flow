# Simulation

`autobot-flow simulate` rehearses the saved plan without calling models or tool functions.

| Part | Simulation | Real run |
|---|---|---|
| Plan checks, step order and rules | Real | Real |
| Saving code | Real | Real |
| Database | Temporary | `.autobot-flow/runs.db` |
| Models | Fake | Real |
| Tool functions | Fake | Real |
| Inputs | Example values | Your values |
| Approvals | Listed, then approved only in the simulation | You decide |
| Usage limits | Not applied | Applied |
| AI review | Skipped | Runs if you set `evaluation` |

In each step, the fake agent tries up to 15 of its agent's tools, using example values. A warning tells you about any tools it skipped.

## What the report shows

- `status`: whether the simulation finished
- `order`: the order in which the simulated steps finished
- `tools`: the simulated tool calls
- `approvals`: calls that would ask you
- `blocked`: calls your rules would block
- `warnings`: skipped tools, or tools it couldn't make example values for
- `errors`: steps that failed
- `sandbox`: limits the sandbox can't enforce on this machine

## What it can't tell you

- Which tools a real model will choose, or how good its work will be
- Whether your tools, passwords or services work
- Every possible value. A rule that uses `when` may behave differently with real values.
- How long a real run will take, how much it will cost or the exact order in which parallel steps will finish

With MCP tools, simulation uses the pinned list in `autobot.mcp.lock.json`. It never starts a server or calls one, so it can't show whether a server works. See [MCP tools](MCP).

`autobot-flow eval --simulate` and `autobot-flow serve --check` give related forecasts: the first checks that an eval suite loads and grades, and the second shows what a service would hold. See [Evals](Evals) and [Deployment](Deployment).

Simulation still loads your tool files, so **their top-level code runs**. After a simulation, try the workflow with test accounts before using real ones.
