# Deployment

`autobot-flow serve` runs a saved plan as a long-lived service. It accepts runs over a small JSON API, drives them with the same engine as `autobot-flow run`, keeps every run in the same SQLite file, and resumes unfinished runs after a restart. A container image and two example files are included.

## What this is, and what it isn't

- **One service per state directory.** State is one SQLite file. A second service on the same directory refuses to start (exit code 2). There is no scaling out and no Postgres.
- **No TLS and no sandbox.** The service speaks plain HTTP. Put it behind your own proxy or on a private network. Tools run as normal Python code with the container's permissions. See [Security and limits](Security-and-Limits).
- **It runs a plan a person already made.** `serve` never plans. It needs `autobot.yaml` and a saved, matching `autobot.plan.json`.
- **Requests carry inputs only.** No request field, header or query value can change rules, autonomy, budgets, tools or models. They always come from the workflow file and the config stored with the run.
- **No cloud templates.** Nothing here is specific to a provider. Anything that can run a container (or plain Python) and give it a local disk and environment variables can host it.
- **Python and the package only.** The service uses the standard library and the three base dependencies. Model providers must be API providers; coding-agent commands aren't in the image.

## Quick start with Python only

```
autobot-flow plan
export AUTOBOT_FLOW_SERVICE_TOKEN="$(openssl rand -hex 16)"
autobot-flow serve
```

By default it listens on `127.0.0.1:8080` and keeps its state in `.autobot-flow/` next to the workflow file. Submit a run, then read it:

```
curl -s -X POST http://127.0.0.1:8080/v1/runs \
  -H "Authorization: Bearer $AUTOBOT_FLOW_SERVICE_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: my-first-run" \
  -d '{"inputs": {}}'
curl -s http://127.0.0.1:8080/v1/runs/RUN_ID -H "Authorization: Bearer $AUTOBOT_FLOW_SERVICE_TOKEN"
```

The response to a submit says `"status": "running"`: a queued run and a running run are the same stored state. Repeating a submit with the same `Idempotency-Key` and the same inputs returns the same run; the same key with different inputs is refused. Once the run is `completed`, the run detail includes its `output`.

Before you start the service, `autobot-flow serve --check` shows what it would do and exits without binding a port or taking the lock.

## Unattended runs and `ask`

Nobody sits at a terminal when a service runs, so an `ask` decision can't be answered on the spot. The service handles it the way a local run does, and adds nothing to it:

- **It holds.** When a rule, the autonomy label or a missing rule says `ask`, the item is saved, that step pauses, independent steps carry on, and the run ends `waiting`. The held item stays in SQLite and survives restarts. No worker is blocked while it waits.
- **Nothing in the service can answer it.** No timer, retry, default, environment variable, header or setting approves or denies an item. Held items don't expire, either way. They wait until a person decides. A test checks that the only place in the service package that answers an item is the operator route.
- **Two token scopes.** The submit token (`AUTOBOT_FLOW_SERVICE_TOKEN`) can start runs and read results. It sees that an item is waiting, but not its details, and it sees a failed step's status but not its error text. The operator token (`AUTOBOT_FLOW_OPERATOR_TOKEN`) can also read item details and step error text, answer items and resume failed runs. The two must differ and be at least 20 characters. Each can come from the environment or from a file named by the same variable plus `_FILE`. The operator token is optional: without it, the API can't answer anything, and a person answers on the same state directory with `autobot-flow approve ITEM_ID`.
- **Every API answer is recorded.** The journal table in `runs.db` records that the operator scope answered (the scope name, never the token), the item, its kind and the choice. Answers given with `autobot-flow approve` and similar commands are not part of that journal; they are saved on the item as usual. Free-text answers are recorded by length only. Tokens are never recorded.
- **It's visible.** `GET /v1/items` lists held items. `/readyz` reports a `held_items` count (it never fails readiness because of it). A submit response includes warnings naming tools that will always be held. `serve --check` and `GET /v1/info` list each tool as `runs`, `depends`, `holds` or `blocked`, worked out from the rules alone. Use `serve --require-no-holds` if nobody is expected to answer: it refuses to start when any tool would always be held.
- **After an answer, the run resumes.** Once the last open item of a run is answered, the service resumes the run. The same rules apply, so a rule that now blocks still blocks.
- **Fully-autonomous needs a flag.** If the workflow file says `autonomy: fully-autonomous`, `serve` refuses to start unless you pass `--allow-fully-autonomous`. The flag only confirms the file; the service never changes the file's setting. Even then, an action that no rule covers is still held.
- **Unknown outcomes stay unknown.** If the service stops after a change started and before its result was saved, the run holds an `uncertain` item. The service never marks it done and never retries it. A person answers `done` or `retry`.

What this does not do: it doesn't make unattended runs safe on its own. A model can still misuse a tool that a rule allows, and injected text can still steer an allowed action. Use narrow `when` rules and `approval: always` for dangerous actions, which then hold. See [Autonomy and rules](Autonomy-and-Rules).

## The container

The repository's `Dockerfile` builds the package from the source tree. The image holds no workflow and no secret.

```
docker build -t autobot-flow:local .
```

- It builds in two stages from `python:3.12-slim`. Set another base with `--build-arg PYTHON_IMAGE=...`; pinning it by digest is advised.
- It runs as user ID 10001, not root. `/data` is the state directory and the only writable path; keep it on a local disk, not a network filesystem.
- It listens on `0.0.0.0:8080` inside the container. Because that isn't loopback, `serve` exits with code 2 unless `AUTOBOT_FLOW_SERVICE_TOKEN` (or the `_FILE` form) is set.
- The health check runs `python -m autobot_flow serve --probe http://127.0.0.1:8080`, which asks `/healthz`; no `curl` is needed.
- It stops on SIGTERM and waits up to 30 seconds (`--drain-seconds`) for running steps. Give the container more than that: `docker stop --time 40`. Docker's default of 10 seconds ends a long step with SIGKILL.

Mount your workflow folder (`autobot.yaml`, `autobot.plan.json`, tool files) read-only at `/workflow`, or copy it in a derived image:

```
docker run -d --name autobot-flow --read-only --tmpfs /tmp \
  -p 127.0.0.1:8080:8080 \
  -v autobot-data:/data \
  -v "$PWD/workflow:/workflow:ro" \
  -e AUTOBOT_FLOW_SERVICE_TOKEN \
  -e AUTOBOT_FLOW_OPERATOR_TOKEN \
  autobot-flow:local
```

```
FROM autobot-flow:local
USER root
COPY workflow /workflow
RUN pip install --no-cache-dir -r /workflow/requirements.txt   # only if your tools need packages
USER 10001
```

(The base image runs as user 10001, so a derived image that installs packages switches to `USER root` for that line and back to `USER 10001` after it. That derived build was run with a small package.) Model keys come from the environment in the same way as tokens, for example `-e OPENAI_API_KEY`. Never put a token or key in an image layer or an `ENV` line.

| Variable | Meaning |
|---|---|
| `AUTOBOT_FLOW_SERVICE_TOKEN`, `AUTOBOT_FLOW_SERVICE_TOKEN_FILE` | The submit token (or a path to a file holding it) |
| `AUTOBOT_FLOW_OPERATOR_TOKEN`, `AUTOBOT_FLOW_OPERATOR_TOKEN_FILE` | The optional operator token (or a file) |
| `AUTOBOT_FLOW_HOST`, `AUTOBOT_FLOW_PORT` | Where to listen (flags `--host` and `--port` win) |
| `AUTOBOT_FLOW_STATE_DIR` | Where `runs.db` lives (flag `--state-dir` wins) |
| `AUTOBOT_FLOW_BASE_URL`, `AUTOBOT_FLOW_API_KEY` | For the `openai-compatible` model provider (see [Models](Models)) |

## Examples: Compose and Kubernetes

- `deploy/compose.yaml` is an example Compose file: one service, a read-only root file system, a named volume on `/data`, the tokens passed through from your shell, a 40 second stop grace period.
- `deploy/kubernetes.yaml` is an example set of manifests: one replica with the `Recreate` strategy, a PersistentVolumeClaim, tokens from a Secret, the probes on `/healthz` and `/readyz`, a 40 second termination grace period, and a non-root security context.

Verification status. The Kubernetes example is not tested on a live cluster: only its syntax and policy are checked, by `scripts/check_deploy_files.py` in the test suite. The Compose example has been run: `docker compose config` accepted it, and one `up` and `down` (with an override that swapped in the locally built image and a workflow folder) reached a healthy container that answered `/healthz` and `/v1/info`. Treat both as starting points.

## Restart and recovery

- **At start,** the service takes an exclusive lock on `service.lock` in the state directory, then claims every run the store shows as unfinished: `running`, or `waiting` with nothing left to answer. A resumed run skips finished steps and doesn't repeat a finished tool call.
- **A change that was started but not recorded** becomes a held `uncertain` item, as in a local run. A read tool that was interrupted runs again.
- **Crash loops are contained.** A run claimed three times in a row with no finish in between is quarantined: it becomes `failed`, a `quarantined` row is journaled, and it isn't claimed again. An operator can bring it back with `POST /v1/runs/{id}/resume`. That still never repeats an uncertain change.
- **`run` and `resume` refuse** (exit code 2) while a service holds the lock on the same state directory. `status`, `approve`, `deny` and `answer` still work, and the service picks the answers up.
- **Stopping.** On SIGTERM or SIGINT the service stops claiming runs, `/readyz` returns 503, it waits up to `--drain-seconds`, then exits with code 0. A step still inside a tool call after that is abandoned with the process, and a started change then becomes a held `uncertain` item on the next start.

## Operations

- **Logs** go to stderr: start and stop, one line per request (method, path without its query string, status), runs held or quarantined, and exception type names. Tokens, headers, bodies, inputs, tool arguments, free-text answers and error messages from tools are not logged.
- **Health.** `GET /healthz` says the process is up. `GET /readyz` returns 200 with `held_items`, or 503 while draining. Neither needs a token.
- **Backups.** Stop the service and copy `runs.db`. It holds inputs and tool results in plain text; protect it.
- **Upgrades.** Stop the service, replace the package or image, start it again. Older databases are upgraded in place. Going back to an older version doesn't undo effects that already happened.

## API reference

JSON in, JSON out. Errors look like `{"error": {"code": "...", "message": "..."}}` without stack traces. Send `Authorization: Bearer TOKEN`. Bodies over 1 MiB are refused.

| Route | Scope | Result |
|---|---|---|
| `GET /healthz` | none | `{"status": "ok"}` |
| `GET /readyz` | none | `{"ready": true, "held_items": N}`, or 503 while draining |
| `GET /v1/info` | submit | version, autonomy, input names, tool forecast, whether answering is on |
| `POST /v1/runs` | submit | body `{"inputs": {...}}`; optional `Idempotency-Key` header; 202 (200 when the key repeats an existing run) with `run_id`, `status`, `active`, `warnings` |
| `GET /v1/runs` | submit | recent runs (`?limit=`, 1 to 200, default 50) |
| `GET /v1/runs/{id}` | submit | status, steps, usage, review, `output` once completed, open items; step error text and the `errors` map are included only for the operate scope |
| `GET /v1/items` | submit | open items (details only for operate) |
| `POST /v1/items/{id}/answer` | operate | body `{"answer": "approve"}`; checked the same way as `autobot-flow approve` |
| `POST /v1/runs/{id}/resume` | operate | puts a `failed` run back in the queue; 409 for any other run |
| `GET /v1/simulation` | submit | runs the simulation (no models or tool functions) and returns the report |

Submit responses can include `output`, which may be sensitive. Treat the submit token as able to read results.

`--no-auth` exists for loopback development only: no tokens, every caller counts as operator, and it refuses any other address.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `serve` exits with code 2 and names `--allow-fully-autonomous` | The workflow says `fully-autonomous`; confirm it with the flag |
| Exit code 2 about a token | A token is shorter than 20 characters, both are equal, only the operator token is set, both a variable and its `_FILE` are set, or a non-loopback address has no submit token |
| Exit code 2 about `--require-no-holds` | A tool in the plan would always be held; add a rule or drop the flag |
| Exit code 2: another service is using this state directory | One service per state directory; stop the other one |
| Exit code 2: no plan, or the plan is stale | Run `autobot-flow plan` and review it again |
| A run stays `waiting` | An item is held: `GET /v1/items`, then answer it with the operator token or `autobot-flow approve ITEM_ID` |
| A run is `failed` and its journal ends with `quarantined` | It was claimed three times without finishing; find out why, then `POST /v1/runs/{id}/resume` |
| `docker stop` ends with code 137 | Use `docker stop --time 40` so the drain period can finish |

## What was actually run

Checked by tests with fake models, fake tools and loopback sockets only: every route and scope, the hold behavior, restart and quarantine, the lock, the stop sequence, and the lint of the container files.

Run for real, on one machine with Docker (Docker 28, `python:3.12-slim` base), using a small local server that imitates an OpenAI-compatible model instead of a real provider: the image build, the non-root user ID, a refused start without a workflow, no token text in `docker history` or `docker image inspect`, the container with a read-only root file system and a volume on `/data`, health, info, simulation and submit requests, a 401 without a token, a held item that the submit token could not answer and the operator token could, a run killed with SIGKILL in the middle of a tool call that came back as a held `uncertain` item, and a `docker stop --time 40` during a 25 second tool call that drained and exited with code 0.

Not run: Kubernetes, Windows, a real model provider, TLS, other container runtimes.
