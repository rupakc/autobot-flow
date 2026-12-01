# MCP tools

An MCP (Model Context Protocol) server offers tools that agents can use. autobot-flow can list a server's tools once, show them to you, and then treat each one like a Python tool: the same rules, approvals, records and simulation.

**Tested with a fake connection and with a local stdio test server built with the official SDK, on 2026-12-01 and `mcp` 2.3.0. Not tested with any third-party server.**

## Install

MCP is an optional extra. The base install doesn't import `mcp`.

```sh
pip install "autobot-flow[mcp]"
```

The extra pulls in the official `mcp` package, which needs `pydantic>=2.12`. Check it with `autobot-flow doctor`, which has an `mcp:` line.

## Configure a server

Add servers under `mcp` in your config. A server is either a local command or a remote URL.

```yaml
mcp:
  tracker:
    command: [my-tracker-server, --stdio]   # a list; never run through a shell
    env: {TRACKER_REGION: eu}               # literal and not secret
    env_from: [TRACKER_TOKEN]               # names copied from your environment when it starts
    timeout: 60                             # seconds for one call (default 120)
    expose: ["search_*", "get_*", "create_issue"]   # server tool names agents may use (default: all)
    facts:                                  # what YOU vouch for
      search_*: {effect: read, risk: low}
      get_*: {effect: read, risk: low}
  docs:
    url: https://mcp.example.com/mcp
    headers_from: {Authorization: DOCS_AUTH}   # header name -> environment variable name
    expose: ["lookup"]
rules:
  - {action: "mcp.tracker.search_*", effect: allow}
  - {action: "mcp.tracker.create_issue", effect: allow, when: {project: SUPPORT}}
  - {action: "mcp.*.delete_*", effect: deny}
```

- A server name uses lowercase letters, digits, `_` and `-`, and starts with a letter.
- Set exactly one of `command` or `url`. A `url` must be `https`, or `http` only for `localhost`, `127.0.0.1` or `::1`.
- `cwd`, `env` and `env_from` are only for commands. `headers_from` is only for URLs.
- `expose` and `facts` keys are patterns (`*`, `?`, `[abc]`) matched against the server's own tool name.

## Pin what the server offers

```sh
autobot-flow mcp pin            # all servers, or --server NAME
autobot-flow mcp list           # show the pinned tools; never connects
```

`mcp pin` **starts your configured commands** (or connects to your URLs), asks each server for its tool list, and saves it to `autobot.mcp.lock.json` next to your config. It never calls a tool. It prints each tool's name, the effect and risk your config assigns, and the start of its description, so read them before agents do. The lock file holds no secrets. Commit it, and run `mcp pin` again when you want to accept a change.

A workflow that uses `mcp` and has no lock (or a stale one) won't open. Pin first.

## Rules

Agents and rules see the tool as `mcp.<server>.<tool>`, for example `mcp.tracker.create_issue`. Rules work as for any tool: deny beats ask, ask beats allow, and no match asks you. `mcp.*.delete_*` matches a delete tool on every server. See [Autonomy and rules](Autonomy-and-Rules).

## What `facts` means

A server's own claims never lower risk or change authority. By default every MCP tool is a high-risk change. Use `facts` to say otherwise, with `effect: read|change` and `risk: low|high`. **You are vouching for it.** autobot-flow can't check that a tool really only reads, so only declare what you've verified. The server's annotations (such as read-only hints) are shown but never used to decide.

## Unclear results

- If a call fails before anything was sent (the server can't start, the tool is missing or changed), the agent sees the error. Nothing happened.
- If the server answers with an error, crashes, times out or sends a bad reply, the result is unclear. For a **change**, the run waits and asks you whether it happened (`done` or `retry`). For a **read**, the agent sees the error.
- An unclear call is never repeated automatically, and a connection is never retried in the middle of a call. See [Runs and recovery](Runs-and-Recovery).

## Simulation

`autobot-flow simulate` uses the pinned list only. It never starts a server and never calls one. It shows which MCP tools would be used, what would ask you and what your rules would block, and adds a warning per server. It can't tell you whether a server starts, whether your credentials work or what it really returns. See [Simulation](Simulation).

## Secrets

Don't put secrets in the config: it is saved with your plans and runs. Use `env_from` (environment variable names to copy to a local server) and `headers_from` (header name to variable name). Values are read when the connection starts and are not saved in the config, lock file or run records. Text from servers is cut and has configured secret values hidden before it is shown in a question.

## Limits

- One call at a time per server. Parallel steps that use the same server wait their turn.
- The server's tools are checked against the pinned list **once per connection**, not on every call. A server can still change its behavior without changing its description.
- Only listing and calling tools is supported. Resources, prompts, sampling and OAuth aren't, and a server's requests for them are declined.
- autobot-flow can't run as an MCP server.

## Security

- **Starting a command is running code.** `mcp pin` and every run start the commands you list, with your permissions and no sandbox. Only list servers you trust.
- **Descriptions can mislead agents.** A server writes its own tool descriptions, and a model reads them. Read them when you pin, use narrow `expose` lists and rules, and ask before important changes.
- A tool the server adds after you pinned is ignored. One that changed is refused until you review it and pin again.

See [Security and limits](Security-and-Limits).
