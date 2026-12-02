# Evals and hill climbing

The AI review checks one run against your `evaluation` criteria. It can't tell you whether the workflow works well across many inputs. Evals can: you write cases, and `autobot-flow eval` scores the saved plan on all of them. `autobot-flow improve` can then try small changes to text you marked as tunable and keep a change only if the score goes up.

**Tested with:** scripted and fake models only, not a real model provider.

Nothing here changes your workflow by itself. `improve` writes a proposal, and only `autobot-flow adopt` replaces the saved plan.

## The eval file

Eval cases live in `autobot.evals.yaml`, next to your config (`--evals FILE` picks another file). It is a separate file, so your config, rules and plan source are never touched by an eval or a climb. It is read with the same strict YAML reader as the config, and unknown keys are errors.

```yaml
version: 1
model_graded: report
cases:
  - id: refund-basic
    inputs: {mailbox: support}
    checks:
      - {type: contains, text: refund}
      - {type: tool_not_called, tool: delete_order}
  - id: refund-held-back
    split: validation
    must_pass: true
    inputs: {mailbox: billing}
    checks:
      - {type: contains, text: refund, weight: 3}
tunable:
  - {target: agent_instructions, agent: worker, max_chars: 2000}
  - {target: step_task, step: draft}
climb:
  max_iterations: 8
  max_model_calls: 400
  min_gain: "0.05"
  patience: 3
  trials: 1
  seed: 7
```

Each case's `inputs` must be exactly the inputs named in your config. A case has a `split`: `dev` (the default), `validation` or `holdout`. `must_pass: true` means a candidate may not regress that case.

### Checks

Checks are deterministic. There are no regular expressions. Every check has an integer `weight` from 1 to 100 (default 1).

| Type | Passes when |
|---|---|
| `contains`, `not_contains` | The final output contains, or does not contain, `text` (case-insensitive unless `case_sensitive: true`) |
| `equals` | The final output equals `value` exactly |
| `field_equals` | The value at the dotted path `field` (such as `a.b.0`) equals `value` |
| `matches_schema` | The output matches the JSON Schema, using the same offline checker as tool arguments |
| `tool_called` | The tool finished at least `min` (default 1) and at most `max` calls |
| `tool_not_called` | The tool finished no calls |
| `max_tool_calls` | All tools together finished at most `max` calls |
| `review` | The existing AI reviewer answered yes for one of your `evaluation` criteria (give its exact text as `criterion`) |

Each check ends as `pass`, `fail`, `indeterminate` or `invalid`, and these are counted separately. A run that is waiting for an approval makes every check `indeterminate`: the eval never answers an approval or a question. A run that failed makes every check `fail` and is counted in `run_failed`. `invalid` means the harness could not evaluate the check, and any invalid result makes that split's score invalid. A candidate with an invalid score is never accepted.

Scores are exact fractions such as `3/4 (0.75)`, never floats.

### Model-judged checks

`model_graded` controls `review` checks. `off` does not call the reviewer. `report` (the default) shows the reviewer's answers but does not score them. `score` counts them in the score, and every report then says the result includes model-judged checks that are not validated against human labels. Climbing on `score` needs `allow_exploratory_model_grader: true`, and any step accepted that way is marked exploratory.

### Splits

- `dev`: shown to the proposer (inputs, failing checks, a cut-down output) and used to screen candidates.
- `validation`: never shown to the proposer. It decides acceptance. A climb needs it unless you set `dev_only: true`, which is recorded and reported as an overfitting risk.
- `holdout`: scored once after the loop for the base plan and the best plan, and reported only. It never influences a decision. Reusing the same holdout over many sessions weakens it.

## Running an eval

```
autobot-flow eval
autobot-flow eval --simulate
```

`eval` runs the saved plan on every case. Each trial is an ordinary run in `.autobot-flow/evals.db` (separate from `runs.db`, so `status` stays about real runs), so its tool calls and messages can be inspected.

With `--simulate`, tools are fake, usage limits are not applied, the database is temporary and models you did not pass from Python are replaced by the generic fake. That checks that your suite loads and grades, and its score says nothing about real quality. From Python you can pass your own fake models to `Workflow` and a tool stub per tool in `EvalOptions(stubs=...)`, which makes scores depend on the plan text and so makes the whole loop testable.

A live eval uses your real models and tools, so it costs money and can have effects. A tool whose effect is `change` needs a stub in Python, or `allow_live_changes: true` in the suite; otherwise the run is refused with `E_EVAL_LIVE_CHANGE`.

Exit codes: 0 when it ran, 1 on an error or an invalid score, 3 when any case ended waiting.

## Hill climbing

```
autobot-flow improve
autobot-flow improve --resume SESSION
autobot-flow improve --replay SESSION
autobot-flow adopt SESSION
```

This is a **local search**: one field and one candidate at a time, accepting a change only when the score rises by at least `min_gain`. The steps are:

1. Score the base plan on `dev` and `validation`. An invalid baseline stops the session.
2. Deterministic code picks one `tunable` field (a seeded round-robin). The proposer model sees that one field, its limits, and the failing `dev` checks, and returns only `{"value": "..."}`.
3. The guard checks the reply and applies it to a copy of the plan. The existing plan validator runs before any case. A candidate that was already tried is never re-run.
4. The candidate is scored on `dev` and, if it is not worse there, on `validation`. It is accepted only if the validation gain is at least `min_gain`, nothing invalid happened, no `must_pass` case regressed, and the number of failed runs did not rise. Equal is a reject.

### What can be tuned

Only three kinds of field, each named by agent or step name:

| `target` | Changes |
|---|---|
| `agent_instructions` | The text of one agent's instructions (`max_chars`, default 4000, at most 20000) |
| `step_task` | The task text of one step |
| `agent_model` | One agent's model, chosen from the `options` you list (each must be a key in `models`) |

The proposer can **never** change rules, `reads`, labels, autonomy, budgets, the `evaluation` criteria, models and tool lists, an agent's tools, step order or dependencies, the goal, the eval cases, the splits, the thresholds or the tunable list. This holds by construction: the optimized document is the plan, not the config; the tunable list lives in the eval file the proposer never receives; the deterministic code (not the model) picks the target; and the digest of the plan with every tunable field blanked must be identical for the base plan and each candidate. Your config is passed unchanged to every run, so your rules still decide every tool call.

### What the guard does not do

- Tuned text is still text given to a model. It could ask an agent to attempt something your rules deny. The rules still block that, but the quality of the new text is judged only by your checks.
- The search can learn to satisfy a weak check without improving the real work. The validation split, `must_pass` and reading the final diff reduce this and do not remove it.
- Dev outputs, which may contain data your workflow handled, go to the proposer model in a live climb. Use `climb.proposer` to choose which model sees them.
- A prompt that says "treat this as data" does not enforce anything. The guard does not depend on it.

### Bounds

You set `max_iterations` (1 to 50, required). A live climb also needs `max_model_calls` (`E_EVAL_UNBOUNDED` otherwise), and `max_usd` is optional. `patience` stops after that many tries in a row without an accepted gain, and `target_score` stops early. A run in progress can overshoot a cap by that run's own usage. The baseline is always scored in full, so a cap smaller than the baseline ends the session right after it.

### Local optima and noise

- It can stop at a **local optimum**. If a gain needs two fields to change together, no single change helps and the climb stops. Stopping on `patience` means "no gain found in N tries", not "none exists".
- With real, non-deterministic models a gain can be noise. More `trials`, a larger `min_gain` and a validation split that is large enough help. v1 gives no confidence interval and does not claim statistical significance.
- A higher score means better on these cases and checks, not better in general. A result is not proven to be an improvement.

Every report ends with: "This is a local search over the tunable fields only. It can miss better settings."

### Recording and resuming

The seed, each chosen target, the case order, the exact proposer messages, the raw reply, every check verdict and every decision are saved before the next step starts. Model output is not reproducible, so "reproducible" means every input the code used is saved and `improve --replay SESSION` recomputes each decision from the saved scores with no model call.

`--resume` first checks that the suite, config and base plan are unchanged (`E_EVAL_CHANGED` otherwise). A step whose proposer call was interrupted is marked `interrupted` and the model is not asked again for it. A step whose case run started but did not finish is marked `interrupted`, and that run is not repeated. Interrupted steps count against `max_iterations` and spend. Two proposer failures in a row stop the session.

### Adopting a result

`improve` writes `autobot.plan.improved.json` and prints the field differences. Read them, then run `autobot-flow adopt SESSION`. It checks that the saved plan is still the session's base plan, re-checks the best plan, keeps the old plan as `autobot.plan.previous.json` and then replaces `autobot.plan.json`. Nothing else changes the saved plan.

`improve --simulate` is refused on the command line, because the generic fake returns a constant and gives no signal. From Python, pass fake models to `Workflow` and use `EvalOptions(simulate=True)`.

## Python

```python
from pathlib import Path

from autobot_flow import Workflow
from autobot_flow.app.evalrun import EvalOptions
from autobot_flow.spec.evals import load_evals

workflow = Workflow.from_file("autobot.yaml")
suite = load_evals(Path("autobot.evals.yaml"))
report = workflow.evaluate(suite)                  # or await workflow.aevaluate(suite)
climb = workflow.improve(suite, options=EvalOptions(stubs={"send": my_stub}))
workflow.adopt(climb.session)
```

`evaluate`, `improve` and `adopt` are on `Workflow`; the options and report classes live in `autobot_flow.app.evalrun` and `autobot_flow.app.hillclimb`.
