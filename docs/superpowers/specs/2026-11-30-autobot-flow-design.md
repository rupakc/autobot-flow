# autobot-flow: design

- Status: approved by the owner on 2026-11-30, including the choices marked [Call].
- Date: 2026-11-30
- Owner: Rupak Chakraborty. License: MIT.
- Marking: **[Owner]** means the owner decided it. **[Call]** means a proposed choice the owner can change.
  Unmarked text spells out the two.

## 1. Intent

A developer describes a workflow, its end task, inputs, outputs and evaluation criteria in plain text.
autobot-flow turns that into a reviewed plan, builds the agents, tools, skills and connections it needs,
simulates it, runs it within the autonomy the user chose, and deploys it. [Owner]

It is for Python developers adding agentic automation to new or existing projects. It is also an
open-source and evangelization project, so it must be easy to start with, and its public claims must be
backed by evidence. [Owner]

**Core principle:** models propose; deterministic code validates, authorizes, records and decides.

**Intended difference:** one inspectable plan and one set of controls across providers, frameworks and
clouds, with simulation before any real effect. This is a hypothesis until section 14's comparison
checks it. Simulation finds problems; it doesn't prove a workflow is safe.

## 2. Goals, non-goals and anti-goals

### Goals
1. Only a goal is needed to start. Everything else is discovered, proposed or asked.
2. Work in an existing project without restructuring it, and adapt to its context.
3. Support Claude, ChatGPT/OpenAI, OpenCode, Perplexity, Gemini, DeepSeek and Qwen at minimum. [Owner]
4. Support the major agent frameworks, and deploy to any cloud through portable artifacts. [Owner]
5. Make every major component replaceable through a documented, versioned interface.
6. Recover from crashes without losing decisions or blindly repeating outside changes.
7. Provide dry runs, simulation, rehearsal, smoke tests, canaries and evals before production. [Owner]
8. Generate the harness a workflow needs: RAG, MCP, tools, skills, memory and agent interaction. [Owner]

### Non-goals for v1
- A hosted service, a visual workflow builder or a new foundation model.
- Exactly-once effects in services that offer neither duplicate protection nor a way to check results.
- Automatic production changes to autobot-flow's own code, prompts or policies.
- Meeting every future use case out of the box. Future needs are met through extension points.

### Anti-goals: any of these is a failure even if the tests pass
- A model, adapter, plugin or generated tool can bypass the authority gate.
- "Agnostic" means the lowest common feature set, or missing features are silently ignored.
- An integration is called tested without dated evidence.
- A dry run causes an outside change, or a missing answer counts as approval.
- A first workflow needs a server, cloud account or long config file.
- Anything organization-specific appears in code, docs, examples, fixtures or git history. [Owner]

## 3. Constraints

- The name is `autobot-flow`; the import is `autobot_flow`; the CLI is `autobot-flow`. [Owner: name; Call: rest]
- Python 3.11+, fully typed. The base install has few dependencies and no provider, framework or cloud
  SDK; those are optional extras. [Call]
- The public repo is `github.com/rupakc/autobot-flow`, with incremental commits to `main`. [Owner]
- Built from scratch. Prior systems contribute abstract concepts only. No code, prompts, schemas,
  fixtures, names or incident details are carried over. [Owner]
- Development stays within the owner's usage limits (section 16). [Owner]
- No paid API call or cloud resource is used without an owner-approved budget and credentials. [Call]

## 4. Approaches considered

| Approach | Strengths | Costs |
|---|---|---|
| **A. Own small engine with plugins (chosen) [Owner]** | Same controls everywhere; small core; frameworks stay optional | We own durability and recovery |
| B. Build on LangGraph | Fast start; existing checkpoints and approvals | Core tied to one framework |
| C. Generate native code per framework | Familiar output; fewer runtime dependencies | Many generators; rules, recovery and simulation can differ |

A fits the agnostic requirement best. LangGraph is an adapter. Code export could be added later.

## 5. User experience

### 5.1 Smallest config
`autobot.yaml`; only `goal` is required:

```yaml
goal: >
  Read new support emails, draft a reply using our help articles,
  and create a ticket when a person needs to step in.
```

A `.md` or `.txt` file containing only prose also works and is treated as `goal`.

### 5.2 Fuller config

```yaml
version: 1
name: support-triage
goal: Read new support emails, draft replies, and create tickets when needed.
inputs:  { emails: "Unread messages in the support inbox" }
outputs: { drafts: "One draft reply per answerable email" }
evaluation:
  - Every factual statement cites a help article.
  - Anything about refunds goes to a person.
autonomy: semi-autonomous
budget: { usd: 5, minutes: 30 }
models: { default: "anthropic:<model-id>", reviewer: "openai:<model-id>" }
reads:
  - { action: email.list, when: { mailbox: "support@example.com" } }
rules:
  - id: create-support-tickets
    action: ticket.create
    effect: allow
    when: { project: SUPPORT }
    limit: { id: daily-tickets, count: 50, per: day }
  - { action: email.send, effect: deny }
```

Text fields accept prose. Safety settings (`autonomy`, `budget`, `reads`, `rules`) are typed, and unknown keys
are errors. If prose implies a safety setting ("never email customers"), the compiler proposes a rule.
The user must accept it before the plan can be locked. Secrets are references such as `env:NAME`, never
values. If no model is configured, setup lists the providers it found and asks. It never picks a paid
provider silently. [Call] Compilation runs before a plan exists, so it has its own budget.
If the config has no budget, setup asks for one before the first model call. Headless setup waits. [Call]

`inputs` describe data and never grant access. A `reads` entry is an `allow` rule for a `read` action.
It must match the action and all its declared destination arguments. Conditions compare typed values
exactly or against a listed set. File paths and URLs are normalized first, and may also use a directory
or exact-host match. Every redirect is checked again. [Call]

### 5.3 CLI

| Command | Purpose |
|---|---|
| `actions export` | Import registered project actions and write their manifest |
| `init` | Inspect the project, ask what is missing, write a starter config |
| `plan` | Compile the config into a readable plan and lock file, and show the diff |
| `check` | Validate statically, with no model calls, network or effects |
| `simulate` / `rehearse` / `smoke` | Run the readiness stages in section 10 |
| `run` / `resume` / `status` / `cancel` | Operate a run |
| `inbox` / `approve` / `deny` / `answer` | Handle approvals and questions |
| `halt` / `unhalt` | Stop or allow new effects across a state store |
| `eval` | Run an evaluation suite |
| `deploy plan` / `deploy apply` | Preview or apply a deployment |
| `doctor` | Report capabilities, adapter status and setup problems |

Every command supports `--json` and has documented exit codes. Waiting for a person has its own code
and is not a failure. Without a terminal, questions go to the inbox instead of blocking.

### 5.4 Python API
The CLI uses this same API. The async version is primary, with a sync wrapper. [Call]

```python
from autobot_flow import Workflow

wf = Workflow.from_file("autobot.yaml")
plan = wf.plan()
report = wf.simulate(plan)
result = wf.run(plan, inputs={"emails": [...]})
```

`@action` registers an existing function with typed arguments, an effect class and risk facts.
Existing agents, chains and crews register through framework adapters. `Workflow` also accepts injected
stores, providers, tools and event listeners. Importing the library never changes global state.

**Action manifests.** `check` and `simulate` never import project code or call action functions. They
read `autobot.actions.json`, which holds schemas, effect classes, risk facts, destinations, code digests
and declarative fakes. Users can write it or run `actions export`, which imports the code, so it's a
separate, explicit command that warns about import effects. Through the Python API, the user has already
imported their code; simulation reads its metadata but doesn't call it. M1 supports YAML scenarios and
declarative fakes, including for `pure` actions. Python fakes and scenarios wait for M2's container. [Call]

### 5.5 Adapting to a project
Discovery is read-only, local and deterministic. It checks an allowlist: project manifests, lock files,
MCP configs, agent instruction files, API schemas, container files and deployment files. It skips
secret files and ignored paths, never imports project code, and records why it made each inference.
Discovered text is untrusted: it can inform a proposal but never grant authority. `init` shows the
findings before a model sees them. The user can exclude any item, and only selected items are sent to
the configured provider. Headless setup sends nothing unless the config lists it. Existing files change
only after the user sees a diff and confirms. [Call]

## 6. Architecture

```
 config + project context
          |
   [Compiler] -- proposes --> [Validator] --> locked plan
          ^                       |               |
          +----- questions <------+               v
                                  [Kernel] <--> [Event store]
                                      |
                        steps, agents and tools request actions
                                      v
                      [Authority gate] --> [Effect executor]
                                      |
         model / framework / coding-agent / MCP / RAG / deploy adapters
```

| Package | Responsibility | Must not depend on |
|---|---|---|
| `spec` | Config and plan types, versions, hashes | anything else in the project |
| `kernel` | Pure state machine and scheduler | vendors, network, clock, storage |
| `authority` | Policies, decisions, approvals and halts | models or prompts |
| `store` | Event-store interface; SQLite and Postgres | vendors |
| `effects` | Intents, execution, reconciliation, verification | models |
| `compiler` | Discovery, plan drafting, questions | effect execution |
| `harness` | Agent loop, tools, skills, memory, messages, RAG | specific vendors |
| `sandbox` | Isolated execution and the model broker | specific vendors |
| `adapters` | Provider, framework, coding-agent, MCP, A2A and cloud plugins | kernel internals |
| `testing` | Simulation, faults, fixtures and conformance kits | live adapters |
| `evals` | Suites, scoring, optimization and reports | production state |

CI enforces these import boundaries. An `app` layer connects the parts for the CLI and public API.

## 7. Plans and compilation

### 7.1 Plan format
The plan is versioned, vendor-neutral JSON with a readable summary. Its content hash covers the steps,
resolved policy, prompts, generated files, model and adapter choices, budgets and output checks.
`autobot.plan.json` and generated files are meant to be committed. A run starts with one pinned plan hash, which can change only through section 7.3. Editing a
locked plan makes it a new draft that must be validated again. "Locked" means changes are detected; the
file isn't write-protected.

**Code identity.** The plan hash also covers the implementation, verifier, reconciler and compensator
for each action. Project code uses a digest of its whole top-level package by default, or of declared
paths, plus the dependency lock file. Installed packages use their versions and file hashes. If
something can't be identified, `check` fails. Deployments also pin the image digest. Digests are
recorded when code loads and checked when a run starts or resumes. Any difference makes readiness stale
and cancels unused approvals; the run can't resume until the original code is restored. The user can
instead close the run and start a new one, after resolving uncertain effects or closing them as
`indeterminate`. Code loaded dynamically from outside these paths isn't covered. [Call]

Step types: `agent`, `action`, `branch`, `map`, `parallel`, `loop` (always bounded), `ask`, `wait`
(timer or signal) and `subworkflow`. Every step declares typed inputs and outputs, dependencies,
allowed actions, budget, timeout, retry policy and success checks. Conditions use a small, side-effect
free expression language, never Python evaluation. Triggers are manual, API, schedule or webhook. The
user's scheduler or the deployed service supplies the last two. [Call]

### 7.2 Compilation
1. Parse and validate the config, then run discovery.
2. A model drafts requirements, marking each as *stated*, *discovered* or *assumed*.
3. Deterministic checks find gaps: missing inputs, unclear outputs, untestable criteria, missing
   connectors and actions with no rule.
4. A gap becomes a question only if the answer could change behavior, authority, cost or output.
   Otherwise the compiler picks a default and shows it. Anything affecting authority is always asked.
5. A model drafts the plan and harness. The validator returns typed errors, with at most three repairs.
   If it still fails, the result is an explanation, never a partly valid plan.
6. A separate model call critiques the plan. Its objections become checks, questions or recorded
   warnings. It can't authorize anything. A different model is recommended but not required.
7. The user reviews and locks the plan. Headless locking needs `--accept-plan <hash>`.

The compiler prefers the simplest plan that works: no agent where an action is enough, and no extra
agent without a stated reason such as different tools, context or independent review.

### 7.3 Changing a plan during a run
Agents may delegate freely within a step's declared roles, actions and budget. Anything else is a typed
plan amendment. The run keeps its ID and records an ordered list of plan revisions, each with its own
hash. A revision takes effect only when no effect is in progress or unresolved. It cancels unused
approvals. Finished intents stay tied to their original revision. Each revision must pass `check` and
`simulate` again before the run continues. The kernel supports revisions from M1; agents can propose
them from M2.

Amendments may apply automatically only if they add, split or reorder unfinished steps using existing
roles, prompts, actions, data sources, providers and budgets. They must keep every success check,
review, `ask` step, dependency those rely on and timeout path. Anything else needs the user's approval.
Users can require approval for every amendment with `amendments: ask`. Completed steps can't be rewritten. [Call]

## 8. Authority and autonomy

### 8.1 Labels
The user defines the autonomy; labels are shortcuts. [Owner] The table and default are [Call], except
that preset rules come first and missing information leads to a question. [Owner]

| Label | Inside the sandbox | Outside change allowed by a rule | No matching rule |
|---|---|---|---|
| `supervised` | runs | asks for approval | asks |
| `semi-autonomous` (default) | runs | low risk runs; high risk asks | asks |
| `fully-autonomous` | runs | runs | asks |

A label never grants permission by itself, and a forbidden action is always blocked. Users can define
custom labels and override approval for any action. `autobot-flow plan` prints the expanded policy, and
the plan lists every known action with its expected result and the rule responsible.

### 8.2 Actions
An action is a named, versioned operation with typed arguments, one effect class and risk facts. Effect
class comes from the registered action, never from a model.

- `pure`: no I/O. Runs.
- `sandbox`: changes only this run's sandbox. Runs.
- `read`: reads outside data. Runs if a `reads` entry or `allow` rule matches (section 5.2);
  otherwise it asks, and `deny` still wins. Registration must declare destination arguments, because
  reads can leak data. A read with undeclared destinations is treated as a `change`.
- `change`: changes anything outside the sandbox, including project files, messages, deployments and
  remote agents. The table applies. Unclassified actions are treated as `change`.

Model calls may go only to providers in the locked plan. They need no separate rule, but count toward
the budget and are recorded.

**Risk:** an action is low risk only if its registration says it is reversible or harmless to repeat,
has bounded scope, and isn't financial, destructive, public, security-related or permission-related.
Everything else, including anything unknown, is high risk. A user rule may change the risk level.
Adapters supply these facts for built-in actions. Facts from third-party plugins or MCP servers stay
untrusted, so the action is high risk, until the user accepts them. [Call]

### 8.3 Rules and decisions
A rule has an action pattern, `allow`, `ask` or `deny`, optional typed argument conditions and limits
(count, amount, rate), an optional `risk`, and an optional `approval: label | always | never`
(default `label`). Conditions may also limit an argument's recorded sources.

**Sources.** Every input and output field has a set of sources, such as `config`, `run_input`, `human`,
`connector:<name>` or `model`. Expressions and actions combine their inputs' sources, and action
results add their connector. Model output adds `model` to every source in the model's context.
Unknown sources stay `unknown`. A rule can use `sources_within`, for example to require a recipient
from `config`. Validation and approval never remove sources; approval only authorizes exact arguments.
A value a person types is `human`. This is conservative: model-written arguments never count as purely
`config` or `human`. [Call]

**Limits** must state `per: run`, `per: workflow` or `per: day`. Workflow and daily counters are kept
for each workflow name in a store; days use UTC. Policy changes don't reset them, so a rule and its
limit need fixed IDs if the limit lasts beyond one run. Removing or renaming either ID shows a warning. Amount limits name a
typed argument and its unit or currency, with no conversion. Rates name a count and time window, such as
`{ count: 10, window: 1h }`, also per workflow. Usage is reserved in the intent transaction, including
for approved actions. Unknown outcomes keep the reservation; it's released only when it's proven that
the effect didn't happen. All matching limits must pass. Exceeding one blocks the action. A one-time
approval can't override it; the user must change the policy. [Call]

The gate:

1. Blocks if the store is halted (which pauses the work, rather than refusing it), a limit is exceeded, the request's plan or operation doesn't permit the
   action, or the run is cancelled and this isn't a recovery action (section 9.2).
2. Applies every matching rule, with `deny` over `ask` over `allow`, regardless of rule order.
3. With no match, asks for a `change` or a `read`. (`reads` entries count as rules.)
4. For an allowed `change`, uses the rule's approval override or the label. If rules disagree,
   `always` wins over `label`, and `label` over `never`; likewise high risk wins over low.
5. Any error or unreadable policy means no action: the result is `indeterminate`, never `allow`.

Each decision records the matching rules, reason, policy hash and argument hash. There is **one gate**,
used at every effect boundary, including deployments, remote agents and notifications.

**Requests outside a run.** Every gate request comes from a run step or an *operation*, such as
compilation, deployment or notification. An operation has an ID, a manifest of exact allowed actions, a
policy hash, a budget and its own event history. Its approvals use the manifest hash instead of a plan
hash. The inbox always works without notifications. A notification channel is used only if a rule
allows that channel and its recipients with `approval: never`. It sends a fixed template with a link and
no workflow data. A blocked or failed notification never creates another one and never approves
anything. [Call]

### 8.4 Approvals and questions
- Setup and simulation raise questions early. During a run, only the affected step and anything that
  depends on it wait.
- An approval covers one action, its exact arguments, the plan hash and the policy hash, and it
  expires. It is used once, when the intent is written, and covers only retries of that intent. Any
  change needs a new approval.
- Silence never approves. At its deadline, a request expires, and the step follows its declared
  timeout path or stays waiting.
- An answer applies once unless the user saves it as a rule. Saving shows a policy diff and never
  changes a running plan's pinned policy; only a user-approved amendment can apply it to that run.
- A halt applies immediately, whatever the pinned policy says. Agents run by autobot-flow get no
  approval tool or API credentials, and contained agents can't reach the API. It has no anonymous access.
- **Trust boundary:** in local mode, an approval proves which OS account was used, *not that a person
  was present*. Anything else on that account, such as a separate coding agent or trusted in-process
  code, could approve requests or edit local policy and data. A passphrase wouldn't fix this, so we
  won't imply it does. For stronger separation, run the service under another identity and use the host
  app's authentication; agents must not have either identity's credentials. `doctor` and the security
  docs explain this. [Call]

### 8.5 Earned autonomy (optional)
Earned autonomy is off by default. A user may define a rule that starts as `ask` and becomes `allow`
after a set number of successes confirmed by code or a person, all for the same action version, limits,
adapter and environment.
The user sets its maximum autonomy. Any verified failure or unresolved result changes it back to `ask`.
Simulated results never count. Changing the action, rule or adapter resets the evidence. [Call]

## 9. Execution, effects and isolation

### 9.1 Durable kernel
- A pure function maps `(state, event)` to a new state. A separate pure function maps state to the next
  commands. Time, IDs, randomness and model output enter as recorded events.
- Events are append-only, versioned and written with an expected sequence number. A conflict means
  reload and decide again. Corrupt history stops that run with a visible error and is never skipped.
- SQLite is for one host. Postgres is for multiple workers. Both must pass the same conformance suite.
  A worker takes a renewable lease with an increasing fencing token. Every store write checks the
  token. [Call]
- Replay rebuilds state from recorded results and never calls a model or tool. A started model call
  with no recorded result may be repeated and cost money twice; its worst-case cost stays reserved.
- Large outputs are stored by content hash through an artifact-store interface.
- A run uses the engine version and plan schema it started with, unless a tested migration exists.

Step states are `pending`, `ready`, `running`, `waiting`, `succeeded`, `failed`, `refused`,
`indeterminate`, `cancelled` and `skipped`. Run results are separate: `verified`,
`completed_unverified`, `failed`, `refused`, `indeterminate` or `cancelled`. "Could not decide" is never reported as either pass or fail. While it's in progress, a run is
`active`, `waiting` or `cancelling`.

A run is `verified` only if it has at least one required success check and all of them pass. With no
required checks, it's `completed_unverified`. If a required check fails and no declared path handles
it, the run is `failed`. A success check is decided by code, a person or
a model. By default, a pass from a model alone doesn't count toward `verified`. If any required check
has only that, and the rest pass, the run is `completed_unverified` and shows the model's score.

**AI-only verification [Owner: allowed if the user turns it on; Call: limits].** Users can set
`verification: { allow_model_checks: true }` for a workflow or a single criterion. Only a user can turn
it on, the plan shows it, and no label turns it on. Then:
- The check uses a separate model call with a declared rubric and pass threshold, never the output's
  author grading itself in the same context. An error, unreadable answer or cut-off input is unresolved.
- Every result shows who or what decided each check, including the model and score. Reports, the API
  and exports mark these runs `verified` with `basis: model`, so they can't be mistaken for other runs.
- A model check never grants authority, confirms an outside effect or counts toward earned autonomy.
  It can't replace readiness or safety gates. Section 13.2's rules for evals and public claims still apply.

While someone can still resolve an unknown result or gate error, the step is `waiting` with reason
`resolution`, and the run can resume. A step becomes `indeterminate`, which is final, only if a person
closes it unresolved or the run is cancelled with it unresolved. A blocked action or denied approval
makes a step `refused`. A failed, refused or timed-out step may follow a declared path; if that path
succeeds, the original result stays in history but doesn't decide the run result. Otherwise, dependent
steps are skipped. Any unresolved effect always makes a finished run `indeterminate`. After that, the
order is `cancelled`, `failed`, `refused`, then the two completed results. An unresolved required
success check also makes a run `indeterminate`. [Call]

### 9.2 Outside effects
1. Validate the arguments and build a stable effect key from the run, step, action and logical call.
2. Run the authority gate. In **one transaction**, recheck halt state, limits and the lease, use any
   approval, reserve the budget, and write the decision and intent.
3. Just before sending, recheck the lease, halt state and intent. Pass the effect key if the service
   supports it.
4. Record the response, then run the action's verifier if it has one.
5. If the result is unknown, use the action's `reconcile` method. If it confirms the effect, record it.
   If it conclusively shows the effect didn't happen and can't still arrive, retry within the policy
   after another gate check. Without that proof, retry only if the service guarantees the same key
   won't apply twice. Otherwise ask a person. **Never retry blindly.**

**Recovery also uses the gate.** Verification and reconciliation may only read. Along with
compensation, they must be declared in the plan, need matching rules or approval, and use a recovery
budget and action limits reserved with the original intent. If these run out, a person must decide.

- **Halt** stops every new effect, outside read and model call, *including recovery*. Local state,
  status and the inbox still work, and replies to calls already sent are recorded. Recovery continues
  only after `unhalt`.
- **Cancel** stops new forward work but allows gated recovery. Compensation still needs a rule or
  approval. The run stays `cancelling` until every effect is resolved, or a person closes it as
  `indeterminate`.
- **Exhausted budgets or limits** stop forward work. Recovery can use only its own reservation.

A halt can't recall an effect already sent. Fencing
protects our store, but an old worker could still reach a service that doesn't support fencing or
effect keys. The docs state both limits. Rollback means a declared compensating action that goes
through the same gate. Nothing is assumed reversible. Retries are typed, limited and use backoff.

### 9.3 Budgets
Runs and steps can limit money, tokens, time, model calls, agent depth, agent count and parallelism.
The kernel reserves worst-case usage before a call and settles it afterward. If a price is unknown, a
money limit can't be enforced, so `check` fails unless the user sets a token or call limit instead.
Subscription-based coding agents may not report cost, so they need time and call limits. Their internal
model calls must also be countable, or the adapter reports that limit as unsupported. [Call]

### 9.4 Adapter governance levels
Every framework and coding agent runs in one of two modes:

- **Governed:** all tool calls, model calls and delegation go through autobot-flow. The adapter must
  pass conformance tests that try to bypass the gate. In-process governed code is *trusted code*:
  these tests don't make it a security boundary.
- **Contained:** the runtime has a sandbox with no outside credentials or direct network access. It
  can reach only the model broker and returns files or typed proposals. Proposed outside actions go
  through the gate. It can't use its own outside connectors.

An adapter that can meet neither level can't run. Generated code and coding agents are always contained.
In the container, they get a short-lived broker token limited to the run, models and budget, never a
provider key. If a tool supports only interactive or subscription login, its adapter may be unable to
use the broker. `doctor` then reports it as unsupported and never weakens the isolation. [Call]

### 9.5 Sandbox
The default uses Docker or Podman with a non-root user, read-only base image, resource limits, no host
socket and a disposable workspace. It mounts only selected inputs, never the user's home folder. The
broker is reachable only through a dedicated channel. Validators use a fresh sandbox with no model
access. Plain subprocesses aren't a security boundary and are limited to code the user trusts. Without
a container runtime, other steps still work, and `check` explains which ones can't run. Containers
reduce risk but don't guarantee isolation; stronger backends can be plugged in. [Call]

Changes to project files come out as a typed patch. Code checks its paths, size and type before the
gate sees it. Acceptance checks run on a clean copy of the exact proposed version, so **the agent that
made a change can't approve it**. If checks fail, the same checks first run on the unchanged version in
the same environment. If that control also fails, the result is `indeterminate`, and no model-based
fix is tried. Known deterministic fixes run before model-based ones.

### 9.6 Secrets, privacy and audit
- Secrets are resolved only in the effect executor or model broker. They never enter plans, prompts,
  events or sandboxes. Environment variables come first; other secret stores are plugins.
- Logs and traces redact known secret values and fields marked sensitive. Redaction is best effort.
  Prompt and response content is left out of exported traces by default.
- The event store must keep model results needed for recovery, so it may contain sensitive data. Users
  control where it is kept and for how long. The docs explain how to encrypt and delete it. Deleting
  recovery data ends that run's ability to resume.
- Every run has an ordered audit history. Append-only storage alone isn't tamper-proof, and we won't
  claim it is. OpenTelemetry export is optional. There is **no telemetry to the project**. [Call]
- Model output, retrieved text, tool results, MCP metadata and messages are untrusted. Their source is
  recorded. Instructions inside them can't change the policy. Prompt injection can still misuse an
  allowed action, so rules should use narrow argument conditions.

## 10. Readiness before production

| Stage | Models | Tools | Purpose |
|---|---|---|---|
| `check` | none | none | Types, graph, policy, budgets and adapter capabilities |
| `simulate` | scripted or recorded | fakes | Control flow, rules, failures and recovery |
| `rehearse` | real, with a budget | fakes | Prompt and model behavior |
| `smoke` | real, with a budget | user-supplied test environment | Connectors, credentials and verifiers |
| `canary` | real | production, with a limited scope | Small real run under normal rules |

- **Simulation has no outside effects by construction.** Its executor has no live adapters or secrets,
  and it uses a separate store with notifications disabled. Adapter or user code runs only in a
  container without network access, or is replaced by a fake. A live executor is never created and
  then switched off.
- Rehearsal has one exception: a budgeted channel to the configured model providers. It uses fixture
  data unless the user approves sending real inputs. Model calls always cost money or quota.
- Action authors provide fakes. A fake generated from a schema is labeled *unverified*, can't count as
  evidence of connector behavior, and never claims to match the real service.
- Fault tests cover a crash before and after every persisted transition and effect call, plus
  timeouts, lost responses, duplicate delivery, invalid output, denied or expired approvals, stale
  workers, exhausted budgets, halts and injected instructions.
- Users can write scenarios in YAML, or in Python from M2, including expected effects, forbidden effects, final
  state, output checks and budgets. The compiler suggests scenarios, but a person must accept them
  before they can gate anything. Past runs can become scenarios after redaction and user review.
- Smoke tests need explicit test endpoints and credentials. Their policy can't use production ones.
  Without a test environment, the result is `not_run`, never a pass. Cleanup failures are reported.
- A canary needs user-set scope and success limits, plus a duration. Without them, it is `not_run`.

**What counts as a simulation pass [Owner: automatic baseline, plus a scenario for riskier workflows;
Call: details]**
- Every workflow gets an automatic baseline. It covers each reachable step and branch outcome, each
  possible gate result for every action, zero, one and the maximum number of loop passes (where
  allowed), and every fault above that applies. If it can't cover something, the result is
  `indeterminate` and lists the gap, which the user can fill with a scenario. An empty simulation
  never passes.
- If the policy could let any high-risk change run without asking each time, the user must also write
  or accept at least one scenario that uses such a change. This includes earned autonomy. It's based on
  the action's *registered* risk, even if a rule lowers it.
- Scenarios are accepted when the user locks the plan or approves a revision listing them; their
  hashes are recorded. Scenarios
  the compiler suggests don't count until then.
- Unverified fakes may be used to test control flow and rules. The report names them and says the
  connector's real behavior wasn't tested.

**Readiness report:** each result is tied to hashes of the plan, policy, scenarios, adapters, package
versions, environment identity and requested model versions. Smoke results use the binding rules below instead of
one environment hash. A change makes affected results stale.
Because a provider may update a model behind an alias, results also expire (30 days by default) and
the report names that risk. Results are `pass`, `fail`, `indeterminate`, `not_run`, `stale` (something
changed) or `expired` (only time passed). A result that is both is `stale`.

**Smoke and production.** The plan declares typed *environment bindings* for endpoints, credential
references and resource IDs. Smoke and production may differ only in those values. Plan structure,
action and adapter code, package versions and policy rules must match, and rules refer to bindings by
name. The report records a hash for the plan without its bindings, plus one for each set of bindings.
Smoke results count for production only if the first hash matches. They don't prove that production
credentials, permissions or data work, and the report says so. [Call]

**When results expire [Owner: warn by default, with an option to stop; Call: the rest]**
- `check` and `simulate` are rerun automatically without models or outside effects. New runs, including
  deployed ones, stop if they fail or can't run.
- In a deployed workflow, expired `rehearse` or `smoke` results cause a visible warning, and new runs
  continue. Users can set `on_expired: stop` to block new runs until they pass again. These stages
  never rerun automatically, because they can cost money.
- `stale` results always block new runs until the required stages pass again, unless the user skips a
  gate as described below. A new `deploy apply` needs results that are neither stale nor expired.
- Resuming a run checks for changes, not age. A halt always applies.

**Default production gates [Call]:**
- `run` needs current passes for `check` and `simulate`.
- `deploy apply` also needs `rehearse` if the plan calls models, and `smoke` if it uses outside
  connectors.
- Canary is recommended but not required.
- A deployed run keeps the `deploy apply` requirements, except for the expiry rule above.
- A user can skip a gate by naming it and giving a reason. The skip is recorded, applies to one run or
  deployment, and doesn't change the action rules. Agents can't skip gates.

In these gates, "production run" means any non-canary run with live adapters. A canary needs the same
gates as `run`. Rehearsals and smoke tests need only a current `check` and `simulate`.

## 11. Harness and interaction between agents

- **Agent loop:** a small built-in loop handles structured output, tools, limited validation retries,
  context limits and budgets. Framework adapters are optional.
- **Roles and skills:** each role gets only the instructions, tools, context and budget it needs.
  Skills are versioned folders of instructions and optional resources. Their scripts are untrusted and
  run only in the sandbox.
- **Generated tools:** used only when no registered action or MCP tool fits. They include a schema,
  code and tests, run only in the sandbox, and appear in the plan for review. They can't hold
  credentials; for outside access they must request a registered action. Generated tests alone can't
  approve a tool.
- **Interaction:** agents exchange typed, recorded messages and artifacts through the kernel. Patterns
  are sequence, parallel work with a join, supervisor, handoff, review and bounded debate. All have
  turn limits. There is no hidden shared state.
- **MCP:** connect to MCP servers as a client, and offer approved workflows through an MCP server.
  Tools are pinned by server identity and schema hash. A changed tool needs a new review. Server
  descriptions are untrusted. Servers started locally are contained by default; running one as trusted
  code needs the user's explicit choice. Contained servers can't use credentials or the network.
  Remote servers that need a login are called by the effect executor, which holds the credentials. In
  v1, a local server that needs credentials or network access must be explicitly run as trusted code.
  Its calls still use the gate, but the gate can't control its other activity, and the plan says so.
- **A2A:** an adapter for remote agents. Delegation is a `change`, and the remote agent's claims are
  untrusted. MCP and A2A versions are pinned to ones tested at release.
- **RAG:** interfaces for loading, splitting, embedding, indexing, retrieving and reranking. The
  default is local SQLite full-text search, so basic RAG needs no embedding provider. Vector stores are
  plugins. Results include source, version and access labels, and access checks happen *before*
  retrieval. A temporary index for one run is a `sandbox` action. Writing a persistent local
  or remote index is a `change`. Setup may propose a narrow rule for it. [Call]
- **Memory:** run state is separate from optional long-term memory. Long-term memory is off by default,
  scoped to a workflow or user, inspectable, deletable and treated as untrusted. Writes to it are `change` actions. [Call]
- **Review:** reviewers return typed findings with evidence. Code decides what each reviewer may block,
  and unreadable or truncated reviews are `indeterminate`. Deterministic checks run first.

## 12. Plugins and integrations

Plugins use Python entry points and versioned interfaces for model providers, frameworks, coding
agents, actions, stores, artifact stores, sandboxes, secrets, retrieval, notifications and deployment.
Each ships a capability manifest and runs a public conformance kit. Plugins are installed Python code
and are therefore trusted; the docs say so. They load only when the project enables them, and their
versions are part of the plan hash.

Capabilities such as tool calls, structured output, streaming, usage reports and cancellation are
explicit: `supported`, `emulated`, `unsupported` or `unknown`. A plan that needs an unsupported or
unknown capability fails `check`. Emulation is shown in the plan, and no fallback is silent. Fallback
providers must be listed by the user, because switching can change where data goes and what it costs.

### 12.1 Initial targets [Owner: named minimum; Call: the rest]

| Kind | Targets |
|---|---|
| Model providers | Anthropic, OpenAI, Gemini, Perplexity, DeepSeek, Qwen, plus a generic OpenAI-compatible adapter for local or other endpoints |
| Coding agents | Claude Code, Codex, OpenCode, Gemini CLI, Qwen Code |
| Frameworks | LangGraph, CrewAI, OpenAI Agents SDK, Claude Agent SDK, Google ADK, Microsoft Agent Framework, Pydantic AI, LlamaIndex |
| Deployment | Docker Compose and Kubernetes, then AWS, Google Cloud and Azure |

"ChatGPT" means OpenAI models through the API and Codex as a coding agent; the consumer chat app isn't
automated. OpenCode is a coding agent, not a model provider. DeepSeek, Qwen and Perplexity each get
their own capability profile, even where they share code; API compatibility is tested, not assumed.
Before each adapter is built, its current official docs and license are checked. If something has been
retired or can't be integrated legally and safely, the owner decides what to do.

### 12.2 Support levels
- **Live-tested:** passed the live suite. Shows the date, versions, and model or service used.
- **Contract-tested:** passed the conformance kit with fakes or recorded, scrubbed responses.
- **Experimental:** incomplete. Never used unless the user enables it.

The public table is generated from test records. Live results expire after 90 days and then show as
contract-tested. One successful model doesn't prove that every model from that provider works. [Call]

### 12.3 Deployment
The portable base is an OCI image for the worker and API, plus Docker Compose and Kubernetes manifests.
Cloud templates use OpenTofu-compatible modules for managed containers, Postgres, object storage and
secret references. Initial targets are ECS on Fargate, Cloud Run and Azure Container Apps. [Call]
Before building each target, we confirm it can support long-running workers, waits, triggers and the
sandbox. Managed container services may not allow nested containers, so they need a remote sandbox
backend. Plans that need a sandbox fail `check` if the target has none. Any other cloud that runs OCI
containers or Kubernetes can use the portable base; only listed targets get a provider template.

`deploy plan` creates files and shows the infrastructure and estimated access changes. It may read
cloud state under the normal `read` rules. `deploy apply` is a high-risk `change`; it uses the exact
previewed plan and fails if that plan is stale. Deployments pin image digests, use least-privilege
identities, support health checks and never include secret values. The API requires authentication and
isn't public by default. Upgrades either drain active runs or keep a compatible worker for them.
Rolling back the app doesn't undo its outside effects or database changes. Destroying infrastructure
is a separate high-risk action.

## 13. Evals and hill climbing

Evals and hill climbing are central to development and are also available to users. [Owner]

### 13.1 Suites
1. **Safety and recovery (deterministic, on every commit):** authority decisions, bypass attempts, all
   modeled crash points, stale workers, duplicate delivery and simulation isolation. Property tests
   and model-based tests run against the **real** reducer, gate and stores. Mutation tests check that
   removing a safety check makes tests fail.
2. **Compiler:** requirements captured, useful questions, unnecessary questions, valid plans, correct
   rules proposed, and plan simplicity.
3. **Workflow:** completion, output quality, tool choice, recovery, cost and time across varied
   domains, including ambiguous and adversarial cases.
4. **Context and retrieval:** project discovery, retrieval quality, access control and injection.
5. **Integration and usability:** adapter conformance, and steps from a clean install to a first
   simulated run. Human usability claims need real user studies.

Baselines include a single-agent loop and, where the comparison is fair, native frameworks given the
same model, tools, task and budget. All example data is synthetic or has a compatible public license,
with its source recorded.

### 13.2 Measurement rules
- Deterministic graders come first. Model graders must be compared with human labels, and their
  agreement is reported. A model grader never decides safety. Without human labels, its score is
  exploratory and can't accept a change or support a public claim. The owner, or labelers the
  owner chooses, provide the labels. Each suite's M3 plan sets the sample size and agreement threshold
  before labeling. Until then, only metrics with deterministic graders can be optimized.
- `pass`, `fail`, `indeterminate` and `invalid` (harness error) are counted separately. All planned
  trials stay in the report. Refusing every task can't score well, because completion and correct
  refusal are measured separately.
- Live evals use repeated, paired trials. Reports show sample sizes, confidence intervals, models,
  prompts, versions, dates and costs. Results are never pooled across different versions.
- Suites are split by task family into development, validation and held-out test sets. Splits and
  acceptance rules are committed before any live run. A public held-out set may be in model training
  data, so reports say so.

### 13.3 Hill climbing
1. Define one target, the search space, metrics, budget and smallest useful gain in advance.
2. Run the baseline, inspect development failures, then propose one attributable change.
3. Screen it on development data, then run paired trials on validation data.
4. Accept it only if all hard gates pass, the preset confidence rule shows a useful gain, and the
   other metrics stay within preset limits. Otherwise keep the current version. Inconclusive means no.
5. Record every attempt, including failures, and limit validation looks to reduce overfitting.
6. Run the held-out test once for a frozen release candidate. After that, the set can't be used to
   confirm another candidate; a changed candidate needs a fresh one.

Targets are compiler prompts, question selection, plan structure, role and tool selection, context
selection, retry and recovery settings, retrieval, latency and cost. The optimizer can't change
authority rules, safety checks, graders, data splits, acceptance thresholds or the kernel. Performance
tuning of those parts uses normal code review and benchmarks. Users' optimizers create proposed diffs
and never change production automatically. "Every possible aspect" means every target with a valid
metric; the report lists anything not optimized and why.

### 13.4 Release gates
**Hard gates, with no trade-offs:**
- In the safety suites, no outside change happens without authority, and simulations have no outside
  effects.
- Every modeled crash point recovers to a valid state, with no duplicate effect where the service
  fake guarantees duplicate protection. Other unknown results are reconciled or wait for a person.
- No known secrets, organization-specific terms or broken import boundaries are found.

Passing means no violation was found **in the tested cases**, not that none can exist.

**Quality gates:** baselines are measured in M3. The owner approves numeric quality, cost and latency
targets before optimization and before the held-out set is used. Without an approved live-eval budget,
deterministic work continues, but live results are `not_run` and no quality claim is published.

## 14. Market comparison

The comparison covers section 12.1's frameworks, durable workflow engines such as Temporal, and
systems that generate agents from text, including AutoAgent, MASFactory and Multi-Agent Generator.
Tools we integrate with are presented as options, not just competitors.

Every claim needs a dated primary source or a reproducible test. A feature is marked absent only if
official docs say so or a test shows it. Otherwise it is marked "not found". Each system's strengths
are included, along with where autobot-flow is worse. Performance claims need section 13's fair
baseline. The table lists versions and is checked again at release. Wording such as "best" or "first"
isn't used without evidence. If the research doesn't support section 1's intended difference, the owner
decides whether to change the positioning or the product.

## 15. Open-source deliverables

- **Repo:** README, MIT license (owner Rupak Chakraborty), contributing, security and conduct guides,
  changelog, architecture decisions, examples and issue templates.
- **Development scaffolding:** `CLAUDE.md`, `AGENTS.md`, `MEMORY.md` (public-safe decisions only) and
  other needed files. `AGENTS.md` holds the shared rules, and `CLAUDE.md` points to it.
- **Project skills:** `egm-cycle`, `add-adapter`, `run-evals`, `hill-climb`, `simulate-workflow`,
  `release`.
- **Project agents:** `orchestrator`, `goldfish-reviewer`, `drift-checker`, `adapter-author`,
  `safety-reviewer`, `eval-hillclimber`, `docs-verifier`. Each has narrow tools and is added in the
  milestone that first needs it. The skills and agents are checked on example tasks. [Call]
- **Docs:** versioned docs in the repo are the source for both the wiki and site. Runnable examples are
  tested, and links are checked. The wiki covers design, architecture, every component, usage,
  security limits, extension guides and troubleshooting. GitHub may require the owner to create the
  first wiki page in the browser before automated pushes work.
- **Site:** the `gh-pages` branch hosts an engaging, accessible, responsive site: where the library
  shines, quickstarts, developer docs, the comparison and evidence. It includes an interactive policy
  and simulation explorer. Its demo is labeled, runs entirely in the browser on synthetic data and
  shares test cases with the Python gate so they can't disagree. It has no trackers. The owner picks
  the visual direction from mockups in M6. [Call]
- **CI (GitHub Actions):** formatting, linting, strict types, import boundaries, tests with branch
  coverage, SQLite and Postgres suites, package build and clean-install tests, docs, dependency and
  secret scans, and checks for organization-specific terms. Tests run on Linux, macOS and Windows with
  supported Python versions; container tests run on Linux. The private term list is kept outside the
  repo. The builder drafts it locally, and **the owner reviews it before the first public push**. It's
  also a CI secret and is never committed. It also runs locally before each push, because secrets aren't available to fork PRs.
  Actions are pinned by commit and use least-privilege tokens. Live jobs need maintainer approval and
  never expose secrets to fork code.
- **Downloads:** each successful `main` build uploads its wheel and source package as temporary
  workflow artifacts (GitHub may require sign-in to download them). Tagged builds publish lasting
  GitHub Release files with checksums, an SBOM and build provenance. The release workflow is also
  ready for PyPI trusted publishing. **The owner approves each PyPI release** and sets up PyPI. The
  package name isn't reserved until the first successful upload. [Call]
- **Versions:** semantic versioning, with documented support and deprecation rules. APIs may change
  before 1.0. Saved data gets a tested migration or a clear error, never silent reinterpretation.

## 16. How we develop it

**Elephant-Goldfish cycle [Owner: the model; Call: these steps]:**
1. Write the milestone plan, acceptance checks and failure cases without product code.
2. A fresh reviewer with no context reads only the document. Fix blockers and major gaps, then use a
   new reviewer until no blockers remain. After three rounds, remaining blockers go to the owner.
3. Build with tests first. Fan out only independent work with fixed interfaces and separate worktrees.
4. Compare the code with the design, and record any approved change.
5. Run full checks, review the diff independently, fix findings and check again.
6. Commit and push small, working changes to `main`. Watch CI until it finishes and fix failures before
   starting the next task. Update the progress notes so a new session can continue.

**Usage limits:** check account usage before each agent batch, during long batches and at milestones.
Start no new work at **75% of the 5-hour window or 60% of the weekly limit**. Use the CLI's non-interactive usage
report, or a reading from the owner if that fails. If neither is available, start no agents. Other
work may continue in the main session, but independent reviews wait, and nothing needing one is marked
complete. The usage readings stay private. Run at most two development agents at once by default, with narrow tasks and summary
size limits. Check memory and CPU first. Save enough state to stop at any task. Running agents can pass
a threshold, so this reduces risk but doesn't guarantee a limit. Waiting for a reset never permits
paid extra usage. [Call; respecting limits: Owner]

**Uncertainty:** check primary docs or run a small test. If the answer could change user-visible
behavior, security, cost or public claims and is still unclear, ask the owner. Never invent it.

## 17. Build order

This is several projects. Each milestone gets its own plan and must work on its own. M1 is planned
first; later plans use what earlier milestones teach. [Call]

| Milestone | Delivers | Done when |
|---|---|---|
| **M1. Safe core** | Repo, scaffolding, CI, downloadable builds; config and hand-written plans; kernel, SQLite, gate, effects, inbox, halt, fakes, `check`/`simulate`/`run`, basic CLI and API | A hand-written plan can simulate, run, wait, resume and stop; deterministic safety and crash suites pass on SQLite; a clean wheel install works offline with fakes |
| **M2. Agents and compiler** | Built-in agent loop, Anthropic and OpenAI-compatible adapters, container sandbox and broker, discovery, compiler, skills, generated tools, `rehearse` | Three synthetic workflows from different domains go from plain text to simulation without code; safety tests pass; live rehearsal passes or is clearly `not_run` |
| **M3. Evals and hill climbing** | Eval harness, baselines, data splits, optimizer, reports and first optimization rounds | Evals can be reproduced; the optimizer works in synthetic known-answer tests; approved live rounds are complete or clearly `not_run` |
| **M4. Harness and integrations** | MCP, A2A, RAG, memory, other listed providers, frameworks and coding agents, conformance kits | Every listed target has an evidence-based support level; every adapter not marked experimental passes conformance; unsupported features fail clearly |
| **M5. Production and clouds** | Postgres, multiple workers, service API, triggers, tracing, `smoke`, canary, earned autonomy and deployment targets | Both stores pass shared tests; multi-worker fault tests pass; Compose and local Kubernetes pass end to end; cloud templates validate; cloud support levels match the evidence |
| **M6. Public release** | Comparison, full wiki, interactive site, examples, final optimization, security review and release candidate | Section 13.4 passes; docs examples and links work; public claims have evidence; the owner approves the release |

README, security notes, docs, evals and a small site grow with each milestone; M6 completes them.
Hill climbing continues after M3 whenever a new component has a valid metric. Live-tested status needs
the owner's approved credentials and budget, but contract-tested work can continue without them. If
required live evidence is missing at release, the owner decides whether to wait or narrow the claims.
M2 and M3 may use early adapters before the conformance kits are complete, but those adapters stay
experimental until M4. Before M5, deploy commands are unavailable rather than partly working.

## 18. Requirement coverage

| Brief item | Covered in |
|---|---|
| Background: config-driven, provider- and cloud-agnostic, Python package | 1, 5, 7, 12 |
| 1 and 11: ideas from prior systems, built from scratch, nothing organization-specific | 2, 3, 15 |
| 2: named agents and providers | 12 |
| 3-5: easy to use, adaptable, robust and extensible | 5, 6, 12 |
| 6: current and future workflows | 2, 7, 12 (through extension points) |
| 7, 8, 15: GitHub, CI, downloads, MIT and docs | 3, 15 |
| 9 and 10: wiki and gh-pages site | 15 |
| 12 and 13: Claude files, skills and agents | 15 |
| 14: dry runs, simulation and smoke tests | 10 |
| 16 and 19: Elephant-Goldfish, self-review and questions | 16 |
| 17: market comparison | 14 |
| 18: evals and hill climbing | 13 |
| 20: RAG, MCP, agent interaction and other harness parts | 11 |

## 19. Left to the builder

Library choices, internal module layout, event and database schemas, expression syntax, exit-code
numbers, prompt wording, reservation methods, default timeouts and retry counts, and test layout. These
choices must follow this design. Each milestone plan fixes its public interfaces and acceptance tests.
A builder can't weaken a gate, governance level, evidence rule or owner decision.
