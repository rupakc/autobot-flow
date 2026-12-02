# Algorithms

autobot-flow builds on well-known ideas, such as checking dependencies and logging before acting. The difference is how it combines them. You can try all six on the [project site](https://rupakc.github.io/autobot-flow/#how).

## 1. Strictest rule wins

Every matching rule is checked, so their order doesn't matter. Deny beats ask, and ask beats allow. If no rule matches, it asks. `approval: never` only works if every matching rule says it, and `risk: low` can't override `risk: high`.

```text
if any rule says deny:         block
if any rule says ask:          ask
if no rule matches:            ask
if it's a read:                run
if any approval is always:     ask
if every approval is never:    run
risk = high if any rule says high
       else low if any rule says low
       else the tool's own risk
run or ask, based on the autonomy level and risk
```

**Why:** adding a broad `allow` can't override a `deny` or `ask` rule. Adding an `allow` can still let more calls run, so check your rules with a simulation. [Code](https://github.com/rupakc/autobot-flow/blob/main/src/autobot_flow/authority/policy.py)

## 2. Record first, never repeat blindly

Each call is identified by its run, step and place in the conversation. It's saved before the tool starts, and its result is saved afterwards.

```text
if the call has a saved result:    use it
if a change started earlier:       ask what happened; if done, don't run it again
check the rules; ask for approval if needed
save the call, unless another process already has
run the tool
save the result
```

If a read started earlier but has no saved result, it can run again. If a change did, `retry` runs it again without another approval, unless the rules block it.

| When the program stops | Automatic retry without duplicate protection | autobot-flow, if you answer correctly |
|---|---|---|
| Before the call is saved | Runs once | Runs once |
| After it's saved, before the change | Runs once | Asks, then runs once |
| After the change, before its result is saved | **Runs twice** | Asks, and doesn't run it again |
| After the result is saved | Uses the result | Uses the result |

**The downside:** sometimes you need to check a change that never happened. This also doesn't guarantee that a change happens exactly once. See [Runs and recovery](Runs-and-Recovery). [Code](https://github.com/rupakc/autobot-flow/blob/main/src/autobot_flow/app/runner.py)

## 3. Plan, check and fix

```text
up to 4 times (1 plan and 3 fixes):
    ask the model for questions or a plan
    if it has new questions:    ask the user and stop
    check the plan
    if it's valid:              return it
    send the problems back to the model
stop with an error
```

The checks look at the plan's format, repeated names, tools, models, agents, steps, the final result and loops. To find loops, it removes every step that's ready, then repeats. Any steps left over are in a loop or waiting for one.

**Limits:** the checks show that a plan can be run, not that it's a good plan. You still need to review it. [Planner code](https://github.com/rupakc/autobot-flow/blob/main/src/autobot_flow/compiler/planner.py), [plan checks](https://github.com/rupakc/autobot-flow/blob/main/src/autobot_flow/spec/flow.py)

## 4. Start each step as soon as it's ready

```text
repeat:
    start each step whose earlier steps are all done
    skip each step that needs a failed or skipped step
    stop if nothing is running and there's nothing left to skip
    wait for any running step to finish or pause
```

It doesn't work in fixed rounds, so one slow step doesn't delay steps that don't need it. If a step fails or needs you, other steps can keep going. There's currently no limit on how many steps run at once, so check the plan if your model has strict rate limits. [Code](https://github.com/rupakc/autobot-flow/blob/main/src/autobot_flow/app/runner.py)

## 5. Rehearse with the real runner

The simulator gives the real runner fake models, fake tool functions and a temporary database. It tries tools with example values made from their argument types. It lists anything that needs approval, approves it only in the simulation, and continues.

**Why:** simulations and real runs share the same step order, rules and saving code. This helps keep them consistent. See [what it can't tell you](Simulation#what-it-cant-tell-you). [Code](https://github.com/rupakc/autobot-flow/blob/main/src/autobot_flow/app/simulate.py)

## 6. Continue saved conversations

Agents use [the same three JSON messages](Models#one-format-for-every-model) with every model. The conversation is saved after each reply. If the program stops after a reply is saved, it continues from that reply without calling the model again. The reply's place in the conversation helps find its saved tool call or question.

**Limits:** if the program stops before a reply is saved, it calls the model again. You may be charged twice, and the new reply may be different. [Code](https://github.com/rupakc/autobot-flow/blob/main/src/autobot_flow/harness/agent.py)

The sandbox, document search and hill climbing are covered on their own pages: [Sandbox](Sandbox), [Document search](Retrieval) and [Evals](Evals).

## How the site demos are checked

The site's demos use a small JavaScript copy of the rules and plan checks. Automated tests run the [same cases](https://github.com/rupakc/autobot-flow/blob/main/site/cases.json) in Python and JavaScript. The demos only include part of each feature. For example, `*` is the only wildcard they support.
