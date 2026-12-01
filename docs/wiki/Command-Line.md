# Command line

| Command | What it does |
|---|---|
| `autobot-flow init [FOLDER] --model MODEL` | Create an example |
| `autobot-flow doctor` | Look for model keys and commands, and whether the MCP extra is installed |
| `autobot-flow plan [--answer QUESTION ANSWER]` | Make and save a plan. Repeat `--answer` for each question. |
| `autobot-flow show` | Show the saved plan |
| `autobot-flow simulate` | Rehearse the plan |
| `autobot-flow run [--input NAME=VALUE] [--inputs FILE]` | Start a run. Repeat `--input` for each input, or use a JSON file. |
| `autobot-flow resume RUN_ID` | Continue a run |
| `autobot-flow status` | Show runs and anything waiting for you |
| `autobot-flow approve ITEM_ID` | Approve a tool call |
| `autobot-flow deny ITEM_ID` | Refuse a tool call |
| `autobot-flow mcp pin [--server NAME]` | Start the configured MCP servers, list their tools and save them to the lock file. It never calls a tool. |
| `autobot-flow mcp list` | Show the pinned MCP tools. It never connects. |
| `autobot-flow answer ITEM_ID TEXT` | Answer a question, or use `done` or `retry` for an unclear change |

Put options after the command:

- `--json` prints JSON and doesn't ask questions in the terminal. Progress and error messages go to stderr as text.
- `-c FILE` uses another config file. It doesn't apply to `init` or `doctor`.

`autobot-flow --version` shows the version. You can also run `python -m autobot_flow`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done |
| 1 | Failed or stopped |
| 2 | There's a problem with the command, config, plan or a file |
| 3 | It needs an answer from you |

In a terminal, `plan`, `run` and `resume` ask you right there, unless you use `--json`. Otherwise, or if you press Ctrl-D while `run` or `resume` is asking, they stop with code 3.

In a script, code 3 means someone needs to respond. For `run` or `resume`, use `status`, answer each item, then use `resume`. For `plan`, run it again with `--answer` for each question.
