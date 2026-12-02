# Python API

```python
from autobot_flow import FlowError, ToolError, Workflow, tool
```

`Completion`, `ModelError`, `RunResult`, `SimulationReport` and the other names live in submodules, such as `autobot_flow.adapters.base`.

## Plan, rehearse and run

```python
workflow = Workflow.from_file("autobot.yaml")

answers = {}
draft = workflow.plan(answers)
while draft.questions:
    for question in draft.questions:
        answers[question] = input(f"{question} ")
    draft = workflow.plan(answers)
workflow.save_plan(draft.plan)

report = workflow.simulate()
print(report.status, report.approvals, report.blocked, report.warnings, report.errors)

input("Review autobot.plan.json and the results above, then press Enter to run: ")
result = workflow.run({"mailbox": "support"})
while result.status == "waiting":
    for item in result.waiting:
        print(item.kind, item.prompt, item.details)
        workflow.answer(item.id, input("Your answer: "))
    result = workflow.resume(result.run_id)

print(result.status, result.output, result.review, result.errors, result.usage)
```

`run` and `simulate` load the saved plan, including your edits. You can also pass them a plan directly.

| `item.kind` | Answers you can give |
|---|---|
| `approval` | `approve` or `deny` |
| `uncertain` | `done` or `retry` |
| `question` | Any text that isn't blank |

An answer that isn't allowed raises `ValueError`.

To use a separate reviewer, pass `reviewer` in `models`, or add it to `models` in your config.

## Async code

Use `aplan`, `asimulate`, `arun` and `aresume` with `await`. The normal versions raise `RuntimeError` if an event loop is already running, which is common in notebooks and web apps.

## Options

`Workflow.from_file(path, ...)` accepts these options:

| Option | What it does |
|---|---|
| `tools` | Functions decorated with `@tool`, as well as those in the config |
| `models` | Your own model objects, such as `{"default": my_model}` |
| `on_event` | A function that gets progress updates with `kind`, `step` and `message` |
| `root` | The folder for tools and the plan. By default, this is the config file's folder. |
| `state_dir` | Where saved runs live. By default, this is `.autobot-flow` inside `root`. |
| `mcp_connector` | Your own connector for MCP servers, instead of the default one. See [MCP tools](MCP). |
| `sandbox` | Your own sandbox runtime for command and code tools. See [Sandbox](Sandbox). |

Other useful methods are `load_plan()`, `waiting()` and `runs()`. Pass the same Python tools and models again when you resume. Problems with the config or plan raise `FlowError`.

## More methods

| Method | What it does |
|---|---|
| `evaluate()`, `improve()`, `adopt(session)` | Score the plan, search for a better one and adopt a result. `aevaluate` and `aimprove` are the async versions. See [Evals](Evals). |
| `toolbox(expose, run_id=...)` | A governed toolbox that lets other frameworks call chosen tools under your rules. See [Other agent frameworks](Frameworks). |
| `forecast()` | For each tool a planned agent can use: runs, depends, holds or blocked |
| `sandbox_report()` | What the sandbox can and can't enforce here. See [Sandbox](Sandbox). |
| `indexes(run_id)`, `check_knowledge()` | Document search indexes for a run, and a check of the `knowledge` sources. See [Document search](Retrieval). |
