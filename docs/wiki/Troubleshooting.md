# Troubleshooting

| What you see | What to do |
|---|---|
| `E_NO_PLAN` | Run `autobot-flow plan`. |
| `E_PLAN_STALE` | A setting used to make the plan has changed. Run `autobot-flow plan` again. |
| `E_PLAN` | Fix the problem shown in the plan. If the model couldn't make a valid plan, make the goal clearer, add any missing tools or use another planner. |
| `E_MODEL` | Add the missing name, such as `default`, under `models`. |
| `Model error: ...` | Read the message. Check the `provider:model` name, API key, login or command. `autobot-flow doctor` shows which keys and commands it can find. |
| `E_INPUT` | Add the missing input, or remove the extra one. |
| `E_TOOL` | Check the tool file's path, and that each tool name is unique. |
| `E_RULE` | Check the rule and label settings in [Autonomy and rules](Autonomy-and-Rules). |
| `E_UNAVAILABLE` | Remove the setting. It is reserved and rejected for now. |
| `E_TYPE` | A setting has the wrong type. For `budget.usd`, put quotes around decimals, such as `"0.50"`. |
| `E_YAML` | Check the line shown. Dates and some unusual numbers need quotes. YAML anchors, aliases and tags aren't supported. |
| An event loop is already running | Use the async methods, such as `await workflow.arun(...)`. |
| A token or cost limit can't be used | The model doesn't report that information. Use `model_calls` or `minutes` instead, then start a new run. |
| It reached a limit | Resuming keeps the old limits. If it was a time limit, you can resume because the timer starts again. For any other limit, raise it and start a new run. First, check which changes have already happened. |
| No final answer after 20 turns | Split the step into smaller ones or make its task clearer. Then start a new run, after checking which changes have already happened. |
| Another process is already running this step | Make sure only one `run` or `resume` is active. Let it finish, then use `status`. |
| It asks whether a change happened | Check the other system before you answer. See [Runs and recovery](Runs-and-Recovery). |
| A run still says `running` after a crash | Make sure the old process has stopped. Then run `autobot-flow resume RUN_ID`. |
| `run` or `resume` exits with code 2 saying a service is running | A service holds the lock on that state directory. Use its API, or stop it first. See [Deployment](Deployment). |
| `serve` won't start | A fully autonomous workflow needs `--allow-fully-autonomous`, and `--require-no-holds` refuses a plan with tools that would always be held. `serve --check` shows what would be held. See [Deployment](Deployment). |
| `E_MCP_LOCK` or a stale MCP list | Run `autobot-flow mcp pin` to make or refresh `autobot.mcp.lock.json`. See [MCP tools](MCP). |
| A sandbox limit says "not enforced" | This system can't apply that limit. Run `autobot-flow sandbox` to see which ones. See [Sandbox](Sandbox). |
| `eval` or `improve` gives a poor or odd result | Check `autobot.evals.yaml`, and remember that `--simulate` only checks plumbing and `improve` refuses it. See [Evals](Evals). |
| A message says to install an extra | Install it, such as `pip install "autobot-flow[mcp]"`. The extras are `mcp`, `retrieval-local`, `langchain` and `openai-agents`. |
| A simulation can't make example values | Try simpler argument types, or test that tool separately. |

Still stuck? [Open an issue](https://github.com/rupakc/autobot-flow/issues). Include the version, command, full error message and a small example. Remove any passwords, API keys and private data first.
