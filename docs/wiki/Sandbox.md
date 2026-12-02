# Sandboxed command and code tools

A **command tool** runs a fixed command with the model's argument values filled in. A **code tool** runs a short program the model writes. Both run as child processes with resource limits, a throwaway working directory, a scrubbed environment, confined path arguments and a kill-on-limit rule. Every call still goes through your rules first, and it is saved before anything starts.

## What it is, and what it is not

> **The default sandbox is a resource and accident guard, not a security boundary.**
> Using only the Python standard library it can limit wall-clock time, CPU time, address space (Linux only), written file size, open files and captured output. It runs the command in a new temporary directory with a minimal environment, rejects path arguments outside folders you named, and kills the whole process group when a limit is hit.
> It does **not** stop a process from reading or writing any file your account can reach, using the network, signalling other processes of your account, escaping its process group, or exploiting the operating system. Hostile or model-written code needs a real isolation backend (a container runtime you install). Even then, containers reduce risk and do not guarantee isolation.
> Limits that the operating system cannot enforce are reported as **not enforced**, in the run record, in `autobot-flow sandbox` and in simulation output. They are never silently skipped.

Ordinary `@tool` functions are **not** sandboxed. They run in your process and stay trusted code.

## Declare a tool

```python
from autobot_flow.actions.command_tools import code_tool, command_tool


@command_tool(
    argv=["pytest", "-q", "{target}"],
    paths={"target": "read"},          # must stay inside the profile's read_roots
    effect="read",
    profile="tests",
    success_codes=(0, 1),              # pytest exits 1 when tests fail: the command still worked
)
def run_tests(target: str) -> None:
    """Run the tests under one folder."""


@code_tool(language="python", profile="untrusted-code")
def run_python(code: str) -> None:
    """Run a short Python program and return what it prints."""
```

The function body never runs. The signature and docstring give the arguments, the schema and the description, exactly as for `@tool`.

- `argv` is a list. There is no shell. `{name}` is replaced inside one element by the argument's text. The program (`argv[0]`) is fixed text and can't hold a placeholder.
- A value that starts with `-` is refused unless the parameter is listed in `allow_dash`. Put `--` before user-controlled values where the program supports it.
- A value may not contain a NUL byte. `paths` values are resolved through symlinks and must stay inside the profile's roots.
- A command tool is a high-risk change by default. A code tool is always a high-risk change and always `untrusted`. A profile never changes a tool's effect or risk, and never turns a `block` or `ask` into `allow`.
- A code tool writes the code to `main.py` in the working directory and runs `<this Python> -I main.py`.

## Configure limits

```yaml
sandbox:
  default: tests
  max_parallel: 2
  profiles:
    tests:
      timeout_seconds: 120
      cpu_seconds: 90
      memory_mb: null
      read_roots: [src, tests]
      on_unenforced: warn
    untrusted-code:
      timeout_seconds: 10
      memory_mb: 256
      isolation: container
      container_image: "python:3.12-slim"
      network: block
  tools:
    run_python: untrusted-code
```

Precedence: `sandbox.tools[tool]`, then the tool's own `profile`, then `sandbox.default`, then the built-in `standard` profile. The workflow file owns the policy; tool code is only a hint. A workflow with no `sandbox:` section still limits its command tools with `standard`.

### Profile settings

Every number is an integer. A `null` removes a soft limit. `timeout_seconds` and `output_kb` always apply, and the ceilings are checked when the config is read.

| Setting | Default | Meaning |
|---|---|---|
| `timeout_seconds` | 60 | Wall-clock limit (at most 3600). Enforced everywhere. |
| `cpu_seconds` | 30 | CPU time (`RLIMIT_CPU`, at most 3600). |
| `memory_mb` | 512 | Address space (`RLIMIT_AS`) on Linux; the memory flag for a container (at most 65536). |
| `max_file_mb` | 50 | Largest file the process may write (at most 10240). |
| `open_files` | 256 | Open file descriptors (at most 65536). |
| `max_processes` | `null` | Per-user process count (`RLIMIT_NPROC`, at most 32768). It counts your whole account, so low values break things; off by default. |
| `output_kb` | 256 | Cap for stdout and for stderr, each (at most 10240). |
| `env_allow` | `[PATH, LANG, LC_ALL, TZ]` | The only parent variables passed on. Names containing key, token, secret, password, credential or auth are refused. |
| `read_roots` | `[]` | Folders that `read` path arguments may point into. Empty means no path argument is accepted. |
| `write_roots` | `[]` | Folders that `write` path arguments may point into. |
| `network` | `allow` | `block` is accepted only with `isolation: container`. |
| `isolation` | `none` | `none` is the standard-library guard. `container` needs Docker or Podman. |
| `container_image` | none | Required with `isolation: container`. You choose it and pull it. |
| `on_unenforced` | `warn` | `warn` runs the call and records what was not enforced, in the events and in `autobot-flow sandbox`. `refuse` stops the call (and refuses to load the workflow) when this system can't apply a limit the profile asks for. |
| `accept_weak_isolation` | `false` | Lets an `untrusted` tool (model-written code) run on `isolation: none`. See below. |

## What each platform enforces

| Limit | Linux | macOS | Windows |
|---|---|---|---|
| Wall-clock timeout, process-group kill | enforced | enforced | enforced via `taskkill /T /F` (not tested on Windows) |
| Output cap | enforced | enforced | enforced |
| Fresh working directory, scrubbed environment, argument path confinement | enforced | enforced | enforced |
| CPU seconds (`RLIMIT_CPU`) | enforced | enforced when the launcher reports it | **not enforced** |
| Address space (`RLIMIT_AS`) | enforced; caps virtual size, not resident memory | **not enforced** | **not enforced** |
| File size, open files | enforced | enforced when the launcher reports it | **not enforced** |
| Process count (`RLIMIT_NPROC`) | enforced when set | enforced when set | **not enforced** |

The launcher tries each limit and reports which ones the operating system accepted. The run record holds what was actually applied, not this table's promise. A limit this system can't apply is listed as **not enforced** on every call.

The default `on_unenforced: warn` means the built-in `standard` profile loads everywhere and shows the gaps (for example memory on macOS) on every call. Set `on_unenforced: refuse` in a profile if you would rather stop than run with a limit missing.

**Tested:** on macOS only, by the author, on 2026-12-01. The Linux memory-limit test runs only on Linux. The Windows behaviours (no `resource` module, `taskkill`) are exercised with an injected platform on a non-Windows machine, not on Windows.

## Model-written code

A code tool is `untrusted`. On `isolation: none` it is **refused** unless the profile sets `accept_weak_isolation: true`. The acknowledgement is recorded with the profile and shown in the approval. It does not make the standard-library sandbox a security boundary. Prefer `isolation: container`.

## When a limit stops a command

Each outcome is either certain or uncertain:

- **Refused before start** (bad argument, path outside the roots, program not found, backend unavailable, a limit that can't be enforced under `refuse`): nothing ran. The agent sees an `Error:` and it is safe to try again.
- **Exited with a code in `success_codes`**: the result `{exit_code, stdout, stderr, truncated}` is returned.
- **Another exit code**: returned as is for a `read` tool or a code in `no_change_codes`; for a `change` tool it is **uncertain**.
- **Killed by a timeout, the output cap or a signal** (including the CPU limit or an out-of-memory kill): **uncertain**.
- **Cancelled** (time budget, Ctrl-C): the process group is killed and the call has no result, so a resume treats it as uncertain.
- **The process group can't be confirmed empty**: uncertain, and the prompt says a process may still be running.

For a `change` tool, an uncertain outcome pauses the step with an `uncertain` question ("did the change happen?"); only `done` or `retry` from you continues it. For a `read` tool, the agent sees an error. **Nothing retries a call after a limit kill.** See [Runs and recovery](Runs-and-Recovery).

## Records

Each call writes a `planned` event before the process starts (backend, profile and its digest, requested limits, limits expected not to be enforced, trust, a digest of the command) and an `outcome` event afterwards (status, exit code or signal, seconds, output sizes, which limits were applied, whether leftover processes were killed, and whether cleanup was confirmed). A resumed run keeps the sandbox settings it started with. The command template is the current tool code.

## Simulation

`autobot-flow simulate` never starts a process, a container or a probe. It runs the real, pure parts (profile choice, the code-tool rule, a file lookup for a container runtime, the list of limits this machine can't enforce) and returns an empty successful result for each call. It lists the gaps as warnings. It can't tell whether a real command would hit a limit.

## See this machine's limits

```sh
autobot-flow sandbox            # or --json
```

It prints each backend's availability, which limits it enforces here, and each command tool's profile and gaps. It starts nothing.

## The container backend

`isolation: container` uses Docker or Podman, found with `shutil.which`. It is an external program you install, never a dependency. autobot-flow never pulls or chooses an image, and never installs a runtime. Each call runs `docker run` (or `podman run`) with `--rm`, `--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges`, a non-root user, a process limit, a memory limit, `--ulimit` flags, a temporary working folder, `--network none` when `network: block`, and read-only or read-write mounts only for the folders your path arguments named. No environment variable is passed in. On a timeout or output flood it kills and removes the container by name, because stopping the client does not stop the container. Limits are passed to the runtime; autobot-flow can't verify that the runtime applied them. A path mounted into the container must already exist.

A container reduces risk and does not guarantee isolation.

**Tested:** a live run with Docker 28.3.2 (Docker Desktop on macOS) and an `ubuntu:22.04` image on 2026-12-01 confirmed that `network: block` leaves the container with no network route and that host home folders are not visible. Podman was not tested, and nothing else about container isolation was tested or is claimed.

## Not covered

No syscall filtering, namespaces or cgroups in the base install; no network filtering without a container; no Windows Job Objects; no macOS memory watchdog; no copying files into or out of a sandbox (the result is stdout, stderr and the exit code). A path check looks at the argument, and a link swapped in after the check isn't caught. The environment name filter is a heuristic against mistakes, not a promise.
