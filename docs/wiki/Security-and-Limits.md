# Security and limits

## Before you start

- **There's no sandbox.** Tools run as normal Python code with your permissions. Rules only control calls that go through autobot-flow.
- **Opening a workflow runs code.** Top-level code in its tool files runs, even for `plan`, `simulate` and `status`. Only open workflows you trust.
- **Your data goes to model providers.** Models get the information they need for their task. This can include inputs, earlier outputs and tool results. The reviewer sees all step outputs, and up to 10,000 characters of each tool result.
- **Saved runs aren't encrypted.** Protect `.autobot-flow/runs.db`. Don't put passwords or API keys in inputs or tool results.
- **Text can mislead agents.** Emails, documents and web pages may contain harmful instructions. Agents are told to treat them only as information, but that doesn't always work. Use narrow rules, and ask before important changes.
- **Coding agents need extra care.** Their own tools don't go through your rules. See [Models](Models#coding-agents).

## What it doesn't guarantee

- Models can make mistakes, and an AI review is an opinion. A `completed` run can still have failed checks.
- Checks and simulations can't prove that a workflow is safe or correct.
- A change isn't guaranteed to happen exactly once. See [Runs and recovery](Runs-and-Recovery).
- Calls already in progress can go slightly over a limit. Stopping a run may not stop a normal tool that's already running.
- SQLite is for use on one computer. Running across several servers isn't supported.

## Safer defaults

1. Give each tool only the access it needs, and use test accounts first.
2. Keep new tools as high-risk changes until you've reviewed them.
3. Allow known actions, and let everything else ask.
4. Use `approval: always` for payments, deletions, public posts and permission changes.
5. Use idempotency keys when a service supports them.
6. Set limits that your model supports.

To report a security problem, follow the [security policy](https://github.com/rupakc/autobot-flow/blob/main/SECURITY.md). Don't include private details in a public issue.
