# Roadmap

We release small updates often. These plans may change, and there are no fixed dates.

## Released

autobot-flow has been on PyPI since 0.3.0 (`pip install autobot-flow`). There is no 0.4.0 —
retrieval and the sandbox shipped together in 0.5.0.

- **0.1.0:** planning, simulation, parallel runs, recovery, autonomy rules, limits, AI review, the command-line tool and the Python API.
- **0.2.0:** Perplexity and OpenCode connections, tested with a fake server and a fake command.
- **0.2.1:** a fix for reviewer models set only in Python, plus the website and wiki.
- **0.3.0:** MCP tools (optional extra `autobot-flow[mcp]`). Tested with a fake connection and a local test server, not with any third-party server. See [MCP tools](MCP).
- **0.5.0:** document search (retrieval) and a sandbox for command and code tools. A built-in `retrieve` tool searches files in the workflow folder; the default is BM25 word matching with no new dependency, with optional embedding backends (`autobot-flow[retrieval-local]` for a local model). Retrieval was tested with made-up documents and stand-in embedders, not a real embedding server. See [Document search](Retrieval). The sandbox runs command and code tools. They run as child processes under limits (time, CPU, file size, open files, output, and memory on Linux), with a throwaway working directory, a scrubbed environment and confined path arguments. It is a resource and accident guard, not a security boundary. Optional Docker/Podman backend. See [Sandbox](Sandbox).
- **0.6.0:** evals and hill climbing. Cases live in a separate `autobot.evals.yaml`; `autobot-flow eval` scores the saved plan and `autobot-flow improve` runs a bounded greedy hill climb over plan fields the author lists as tunable. It never changes rules, tools, limits or graders. It is a local search that can get stuck, a failed run scores 0 (a known limitation), and it only writes a proposal that `adopt` applies. Tested with scripted and fake models, not a real provider. See [Evals](Evals).
- **0.7.0:** a service. `autobot-flow serve` runs the saved plan as an HTTP service built on the standard library, with a SQLite-backed queue that resumes after a restart. An unattended `ask` is held and never answered by the service; only the operator route or the command line can answer. Includes a Dockerfile and example Compose and Kubernetes files (the Kubernetes example is not tested on a live cluster). See [Deployment](Deployment).
- **0.8.0:** adapters for LangChain and the OpenAI Agents SDK (optional extras `langchain`, `openai-agents`). LangChain chat models and tools work inside autobot-flow, and LangChain, LangGraph and OpenAI Agents SDK agents can call chosen autobot-flow tools through a governed toolbox that keeps the rules and records. Tested with fakes and offline against langchain-core 1.8.5 and openai-agents 0.26.2; LangGraph itself was not tested. LangChain tools using unsupported JSON Schema keywords are rejected when wrapped. See [Other agent frameworks](Frameworks).
- **0.9.0:** the service's `submit` scope no longer sees step error strings, and the release checks now also audit the optional extras.

## Later

- Adapters for more agent frameworks (CrewAI, LlamaIndex, Pydantic AI and others)
- Cloud-specific templates and Postgres
- More tests with real model services

See the [changelog](https://github.com/rupakc/autobot-flow/blob/main/CHANGELOG.md) for what's been released. The [full design](https://github.com/rupakc/autobot-flow/blob/main/docs/superpowers/specs/2026-11-30-autobot-flow-design.md) covers the long-term plan.
