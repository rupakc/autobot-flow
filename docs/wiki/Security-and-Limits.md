# Security and limits

## Before you start

- **Plain Python tools are not sandboxed.** `@tool` functions run as normal Python code with your permissions. Rules only control calls that go through autobot-flow. Command and code tools can run in the [sandbox](Sandbox) under limits, but that is a resource and accident guard, not a security boundary.
- **Opening a workflow runs code.** Top-level code in its tool files runs, even for `plan`, `simulate` and `status`. Only open workflows you trust.
- **Your data goes to model providers.** Models get the information they need for their task. This can include inputs, earlier outputs and tool results. The reviewer sees all step outputs, and up to 10,000 characters of each tool result.
- **Saved runs aren't encrypted.** Protect `.autobot-flow/runs.db`. Don't put passwords or API keys in inputs or tool results.
- **Text can mislead agents.** Emails, documents and web pages may contain harmful instructions. Agents are told to treat them only as information, but that doesn't always work. Use narrow rules, and ask before important changes.
- **Coding agents need extra care.** Their own tools don't go through your rules. See [Models](Models#coding-agents).

- **MCP servers run code and write their own descriptions.** Starting a server command runs it with your permissions, and a model reads the server's tool descriptions. See [MCP tools](MCP).

## What it doesn't guarantee

- Models can make mistakes, and an AI review is an opinion. A `completed` run can still have failed checks.
- Checks and simulations can't prove that a workflow is safe or correct.
- A change isn't guaranteed to happen exactly once. See [Runs and recovery](Runs-and-Recovery).
- Calls already in progress can go slightly over a limit. Stopping a run may not stop a normal tool that's already running.
- SQLite is for use on one computer. Running across several servers isn't supported.

- `autobot-flow serve` speaks plain HTTP. TLS is your responsibility: put it behind a reverse proxy or ingress that terminates TLS. The service applies the same rules and records as the command line, and holds anything that needs a person. See [Deployment](Deployment).

## Safer defaults

1. Give each tool only the access it needs, and use test accounts first.
2. Keep new tools as high-risk changes until you've reviewed them.
3. Allow known actions, and let everything else ask.
4. Use `approval: always` for payments, deletions, public posts and permission changes.
5. Use idempotency keys when a service supports them.
6. Set limits that your model supports.

To report a security problem, follow the [security policy](https://github.com/rupakc/autobot-flow/blob/main/SECURITY.md). Don't include private details in a public issue.

## Be careful

- Only list MCP servers you trust. `autobot-flow mcp pin` and every run start your configured commands with your permissions, outside the sandbox.
- Read the tool descriptions that `mcp pin` prints before agents use them. A description can mislead an agent.
- Everything you put in `facts` is your word. A tool declared `read` and `low` is trusted as such; autobot-flow can't check it.
- Narrow `expose` to the tools you need, and write `deny` and `ask` rules for the rest.
- Keep secrets out of the config. Use `env_from` and `headers_from`.
- The pinned list is checked once per connection. A server can change its behavior without changing its description.
- One call runs at a time per server. Resources, prompts, sampling and OAuth aren't supported.
- Test with a test account first. autobot-flow was tested with a fake connection and a local test server only, not with any third-party server.
