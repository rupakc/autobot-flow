# Autonomy and rules

Rules decide which tool calls are allowed. The autonomy level decides which of the allowed changes still need your approval.

| Level | Allowed low-risk change | Allowed high-risk change |
|---|---|---|
| `supervised` | Asks | Asks |
| `semi-autonomous` (default) | Runs | Asks |
| `fully-autonomous` | Runs | Runs |

**No level allows an action by itself.** If no rule matches, it asks you, even in fully autonomous mode.

## Rule settings

| Setting | Values | Default |
|---|---|---|
| `action` | A tool name. `*`, `?` and `[abc]` work as wildcards. Upper and lower case must match. | Required |
| `effect` | `allow`, `ask` or `deny` | `allow` |
| `when` | Arguments that must match exactly | No conditions |
| `risk` | `low` or `high`. Replaces the tool's own risk. | The tool's risk |
| `approval` | `label` uses the autonomy level. `always` asks. `never` skips the autonomy level. | `label` |

## How it decides

All matching rules are checked, and their order doesn't matter. The first answer below that applies is used:

1. A rule says `deny`: **block**.
2. A rule says `ask`: **ask**.
3. No rule matches: **ask**.
4. It's a read: **run**.
5. A rule says `approval: always`: **ask**.
6. Every matching rule says `approval: never`: **run**.
7. Use the rules' risk, or the tool's own risk if they don't set one. If matching rules set different risks, high wins. The autonomy level then decides whether to **run** or **ask**.

## Example

```yaml
autonomy: fully-autonomous
rules:
  - {action: read_*, effect: allow}
  - {action: issue_refund, effect: allow, approval: always}
  - {action: add_note, effect: allow, when: {project: SUPPORT}}
  - {action: delete_*, effect: deny}
```

Even in fully autonomous mode, it asks before each refund, never deletes anything with a matching tool, and asks before adding notes to other projects. Reads with matching names can run.

**Be careful with conditional `deny` rules.** `when` only matches exact values, so a different spelling of the same path or web address can get past one. It's safer to allow known values and let everything else ask. These rules only control calls made through autobot-flow. They don't limit what your Python code does.

## Custom levels and reads

`labels` in the config adds your own levels. Each sets `low` and `high` to `run` or `ask`, and you can't change the built-in ones. `reads` is a list of rules that only apply to tools marked as reads. See [Configuration](Configuration).

Declaring a local `knowledge` source also lets agents use the built-in `retrieve` tool on that source without a rule. See [Document search](Retrieval).

## MCP tool names

MCP tools are named `mcp.<server>.<tool>`, for example `{action: "mcp.*.delete_*", effect: deny}`. They follow the same order as other tools (deny, then ask, then allow; no match asks). Every MCP tool is a high-risk change unless you vouch for it with `facts`. See [MCP tools](MCP).
