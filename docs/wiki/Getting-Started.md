# Getting started

You need Python 3.11 or newer. autobot-flow isn't on PyPI yet, so install it from GitHub:

```sh
pip install https://github.com/rupakc/autobot-flow/releases/download/v0.9.0/autobot_flow-0.9.0-py3-none-any.whl
```

## Try the example

```sh
mkdir demo
cd demo
autobot-flow doctor
autobot-flow init --model claude-code:sonnet
autobot-flow simulate
autobot-flow run
```

| Command | What happens |
|---|---|
| `doctor` | Looks for model API keys and installed commands. It doesn't check that they work. |
| `init` | Creates a config, two tools, meeting notes and a ready-made plan. It won't overwrite files. |
| `simulate` | Rehearses the plan without calling models or tool functions. |
| `run` | Uses your chosen model to run the workflow. This may use your plan's allowance or cost money. |

If `run` needs you, it asks in the terminal. If it can't, it saves its progress and waits. See [Runs and recovery](Runs-and-Recovery).

The example finds decisions and action items in parallel, then combines them and saves `brief.md`. At the end, an AI reviewer checks the result. That's an opinion, not proof.

## Make your own workflow

1. Write `autobot.yaml`. See [Configuration](Configuration).
2. Add [tools](Tools) and [rules](Autonomy-and-Rules).
3. Run `autobot-flow plan`. This uses your model, and it may ask you questions first.
4. Review `autobot.plan.json` and edit it if you need to. Keep it in version control.
5. Run `autobot-flow simulate`. Check the approvals, blocked calls and warnings.
6. Run `autobot-flow run`. Add `--input NAME=VALUE` for each input.

To start safely, use a test account and choose `supervised`. It asks before every change, unless every rule that matches the change has `approval: never`.
