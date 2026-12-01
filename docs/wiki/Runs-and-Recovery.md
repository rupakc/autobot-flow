# Runs and recovery

Runs are saved in `.autobot-flow/runs.db`, next to your config file. This SQLite file includes settings, inputs, conversations, tool calls, results and approvals. It isn't encrypted. autobot-flow adds a `.gitignore` file so Git doesn't track the folder.

## Run status

| Status | Meaning |
|---|---|
| `running` | It's running, or it stopped before it could update its status. |
| `waiting` | It needs you. |
| `completed` | Every step finished. Read the review too, because the result can still fail a check. |
| `failed` | A step failed, a model call failed or a limit was reached. |

If both errors and questions are left, the status is `failed`. Open questions still appear under `status`.

```sh
autobot-flow status
autobot-flow approve ITEM_ID        # or: deny ITEM_ID
autobot-flow answer ITEM_ID "text"
autobot-flow resume RUN_ID
```

Only run one `resume` at a time for each run. Finished steps keep their saved outputs. Other steps continue from their saved conversations. **A resumed run keeps its original limits**, so raising a limit in the config only affects new runs.

## When the result of a change is unknown

```mermaid
flowchart TD
    A[Allowed or approved] --> B[Save the call]
    B --> C[Run the tool]
    C --> D[Save the result]
    B -. interrupted .-> E{What was it doing?}
    C -. interrupted .-> E
    E -- Reading --> F[Can run again]
    E -- Making a change --> G[Ask what happened]
    G -- done --> H[Continue without running it again]
    G -- retry --> I[Run it again]
```

If a change fails with anything except `ToolError`, it also asks you what happened. Before answering:

1. Make sure the old tool call has stopped.
2. Check the other system.
3. Answer `done` if the change happened, or `retry` if it didn't.

```sh
autobot-flow answer ITEM_ID done    # or: retry
autobot-flow resume RUN_ID
```

After `retry`, the call doesn't need another approval unless your rules block it. If only part of the change happened, fix that in the other system before you answer. After `done`, the agent knows the change happened, but it doesn't get the tool's output.

**This doesn't guarantee that a change happens exactly once.** It prevents automatic repeats when the result is unknown. A wrong answer can repeat or skip a change. An agent can also make a new, similar call later, which goes through your rules again. If a service supports idempotency keys, use them in your tool too. They help the service spot duplicate requests.

**A service follows the same rules.** `autobot-flow serve` uses the same authority and the same records. If nobody is there to answer, a run that needs a person is held, not answered: no timer, default or header can answer it. Only the operator route or the command line can. After a restart, runs continue from the saved records, and a change that was started but not recorded becomes a held `uncertain` item. See [Deployment](Deployment).

**MCP tools follow the same rule.** If a server returns an error, crashes, times out or sends a bad reply, the result of a change is unclear: it's never repeated automatically, and it waits for your `done` or `retry`. See [MCP tools](MCP).
