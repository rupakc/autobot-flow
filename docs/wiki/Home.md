# autobot-flow

**Describe a workflow in plain text. A team of AI agents plans it and runs it, and you decide what they can do on their own.**

This wiki covers version 0.9.0, an early release. Config files and the Python API may change before 1.0. Install it with `pip install autobot-flow`. To try the interactive demos, visit the [project site](https://rupakc.github.io/autobot-flow/).

## Start here

| I want to... | Read |
|---|---|
| Try it | [Getting started](Getting-Started) |
| Write my own workflow | [Configuration](Configuration) and [Tools](Tools) |
| Control what agents can do | [Autonomy and rules](Autonomy-and-Rules) |
| Understand how it works | [Architecture](Architecture) and [Algorithms](Algorithms) |
| Use MCP tools | [MCP tools](MCP) |
| Use LangChain or OpenAI Agents | [Other agent frameworks](Frameworks) |
| See what's planned | [Roadmap](Roadmap) |
| Let agents search documents | [Document search](Retrieval) |
| Run command or code tools with limits | [Sandbox](Sandbox) |
| Score a workflow and search for a better plan | [Evals](Evals) |
| Handle approvals, crashes and unknown results | [Runs and recovery](Runs-and-Recovery) |
| Run it as a service or in a container | [Deployment](Deployment) |
| Add it to a project | [Python API](Python-API), [Command line](Command-Line) and [Extending](Extending) |
| See how it compares | [Comparison](Comparison) |
| Fix a problem | [Troubleshooting](Troubleshooting) |

## The main idea

Models suggest what to do. Ordinary code checks it, decides whether it's allowed, and records what happens. Four parts work together:

1. A model turns your goal into a **plan you can read and edit**, and code checks it.
2. You can **rehearse the whole plan** without calling models or tool functions.
3. **If no rule covers an action, it asks you**, even in fully autonomous mode.
4. If it's unclear whether a change happened, **it's never repeated automatically**.

## What's ready

**Available:** planning, simulation, parallel runs, pause and resume, autonomy rules, usage limits, AI review, a command-line tool and a Python API. You can use your own Python functions as tools.

**Also available:** MCP tools, as an optional extra (`pip install "autobot-flow[mcp]"`). See [MCP tools](MCP).

**Also available:** document search. Agents can search files in the workflow folder with a built-in `retrieve` tool (word matching by default, optional embedding backends). See [Document search](Retrieval).

**Also available:** a sandbox for command and code tools. They run as child processes under limits, with a throwaway working directory and a scrubbed environment. It is a resource and accident guard, not a security boundary. See [Sandbox](Sandbox).

**Also available:** evals and hill climbing. Score the saved plan against cases in `autobot.evals.yaml`, and search plan text you mark as tunable. The search is a local search that can get stuck, a failed run scores 0, and it only writes a proposal that you adopt yourself. See [Evals](Evals).

**Also available:** a service. `autobot-flow serve` runs the saved plan as an HTTP service with a queue that resumes after a restart. Actions that need a person are held and are never answered by the service. A Dockerfile and example Compose and Kubernetes files are included; the Kubernetes example is not tested on a live cluster. See [Deployment](Deployment).

**Also available:** adapters for LangChain and the OpenAI Agents SDK, as optional extras (`langchain`, `openai-agents`). Use a LangChain chat model or tool in autobot-flow, or let LangChain, LangGraph and OpenAI Agents SDK agents call chosen autobot-flow tools through the same rules and records. Tested with fakes and offline against langchain-core 1.8.5 and openai-agents 0.26.2, not with a live provider. LangChain tools whose schemas use unsupported JSON Schema keywords (such as `pattern` or `oneOf`) are rejected when wrapped. See [Other agent frameworks](Frameworks).

**Not available yet:** adapters for other frameworks (CrewAI, LlamaIndex and others), cloud-specific templates and Postgres. See the [roadmap](Roadmap).

**Tested with real services:** only Claude Code. The other model connections have been tested with fake servers or commands. See [Models](Models).
