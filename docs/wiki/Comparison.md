# Comparison

We read the official pages linked below on 1 December 2026. We didn't test the other tools ourselves. **"Not found" means we didn't find it on the pages we read, not that it doesn't exist.** Products change, so check their current docs before choosing. If something is wrong or out of date, please [open an issue](https://github.com/rupakc/autobot-flow/issues).

## What's different

On the pages we read, we didn't find another tool that combines all four of these: an editable plan made from your goal, a full rehearsal without calling models or tools, rules that ask you by default, and no automatic repeats when a change's result is unknown. That doesn't prove there isn't one. Some of these tools already have one or more of these features.

| Question | autobot-flow 0.9.0 |
|---|---|
| Can it turn a written goal into a plan you can edit? | Yes. A model writes the plan and code checks it. You can review and edit it in autobot.plan.json before anything runs. |
| Can you rehearse the whole workflow without calling models or tools? | Yes. It uses fake models and tool functions, but the real rules, step order and saving code. It shows what would ask you or be blocked. |
| How do you decide what needs approval? | Rules in your config file. Deny beats ask, and ask beats allow. If no rule matches, it asks you. Your autonomy label decides for changes that a rule allows. |
| What happens if a change is interrupted? | Each tool call is recorded before it starts. If a change's result is unknown, it's never repeated automatically. You say whether it happened. |

## When another tool may be a better choice

autobot-flow is new, and only the Claude Code command connection has been tested against a real provider. It has MCP tools, tested only with a fake connection and a local test server, not with any third-party server. It has document search, tested only with made-up documents and stand-in embedders. It has a sandbox for command and code tools, which is a resource and accident guard, not a security boundary. It can run as a service and in a container (the Kubernetes example is not tested on a live cluster), but it has no cloud-specific templates yet. If you need that today, or workflows that run across several servers, another tool may suit you better.

## LangGraph and LangChain

Version or source: LangGraph 1.2.24

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | Not found on the pages we read. LangGraph's README points to a separate, higher-level package for agents that plan. We didn't review that package. ([source](https://github.com/langchain-ai/langgraph)) |
| Can you rehearse the whole workflow without calling models or tools? | Breakpoints let you step through a graph one node at a time. We didn't find a whole-workflow rehearsal. ([source](https://docs.langchain.com/oss/python/langgraph/interrupts)) |
| How do you decide what needs approval? | LangChain's middleware sets approval for each tool. People can approve, edit, reject or respond. In LangGraph, you can pause anywhere in your code. ([source 1](https://docs.langchain.com/oss/python/langchain/human-in-the-loop), [source 2](https://docs.langchain.com/oss/python/langgraph/interrupts)) |
| What happens if a change is interrupted? | When you resume after an interrupt, that node starts again from the beginning. The docs warn that retrying a failed node can repeat a side effect, so you need to make it safe to repeat. ([source](https://docs.langchain.com/oss/python/langgraph/interrupts)) |

**What it offers that autobot-flow doesn't yet:** Detailed control over graphs, LangSmith debugging and deployment, and many integrations. ([source 1](https://github.com/langchain-ai/langgraph), [source 2](https://docs.langchain.com/oss/python/integrations/providers/overview))

## CrewAI

Version or source: 1.15.47

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | Crew planning writes a plan for each task and adds it to the task description. We didn't find a step for people to review it. ([source](https://docs.crewai.com/en/concepts/planning)) |
| Can you rehearse the whole workflow without calling models or tools? | 'crewai test' runs your crew several times and measures how well it does. We didn't find a rehearsal that calls no models or tools. ([source](https://docs.crewai.com/en/concepts/testing)) |
| How do you decide what needs approval? | Flows can ask for human feedback. Hooks can block a tool call, and the docs include an example that asks for approval. ([source 1](https://docs.crewai.com/en/learn/human-in-the-loop), [source 2](https://docs.crewai.com/en/learn/tool-hooks)) |
| What happens if a change is interrupted? | Checkpoints save progress, by default after each finished task. Finished tasks are skipped when you resume. We didn't find what happens to a change inside an unfinished task. ([source](https://docs.crewai.com/edge/en/concepts/checkpointing.md)) |

**What it offers that autobot-flow doesn't yet:** More than 40 ready-made tools, plus cloud and on-premise hosting options. ([source 1](https://docs.crewai.com/llms.txt), [source 2](https://pypi.org/project/crewai/))

## Microsoft Agent Framework

Version or source: Python 1.26.0

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | Its harness can plan and track to-dos, and workflows can be written as configuration. We didn't find a way to turn a goal into an editable plan file. ([source 1](https://learn.microsoft.com/en-us/agent-framework/concepts/harness), [source 2](https://learn.microsoft.com/en-us/agent-framework/workflows/)) |
| Can you rehearse the whole workflow without calling models or tools? | Not found on the pages we read. We didn't read its testing docs. ([source](https://learn.microsoft.com/en-us/agent-framework/workflows/)) |
| How do you decide what needs approval? | Each tool can require approval. Local MCP tools can be set by name, with a default for the rest. ([source](https://learn.microsoft.com/en-us/agent-framework/agents/tools/tool-approval)) |
| What happens if a change is interrupted? | Checkpoints save the whole workflow's state after each round of work (a 'superstep'). The checkpoint page doesn't say what happens to changes made after the last one. ([source](https://learn.microsoft.com/en-us/agent-framework/workflows/checkpoints)) |

**What it offers that autobot-flow doesn't yet:** Many model providers, built-in monitoring and Microsoft Foundry hosting. ([source 1](https://learn.microsoft.com/en-us/agent-framework/overview/), [source 2](https://learn.microsoft.com/en-us/agent-framework/concepts/harness), [source 3](https://learn.microsoft.com/en-us/agent-framework/integrations/by-component/model-providers/))

## OpenAI Agents SDK

Version or source: Python 0.26.1

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | Not found on the pages we read. Its main parts are agents, handoffs between agents, and guardrails. ([source](https://openai.github.io/openai-agents-python/)) |
| Can you rehearse the whole workflow without calling models or tools? | Its test tools call no model APIs, but still run your tools unless you replace them. We didn't find a whole-workflow rehearsal. ([source](https://openai.github.io/openai-agents-python/testing/)) |
| How do you decide what needs approval? | Each tool can always need approval, or a function can decide for each call. Local MCP tools can have their own settings. ([source 1](https://openai.github.io/openai-agents-python/human_in_the_loop/), [source 2](https://openai.github.io/openai-agents-python/mcp/)) |
| What happens if a change is interrupted? | The docs say approval doesn't guarantee that a call runs exactly once. They tell your app to record unknown results and avoid repeating those calls automatically. ([source](https://openai.github.io/openai-agents-python/human_in_the_loop/)) |

**What it offers that autobot-flow doesn't yet:** Tracing that's on by default and works with many monitoring tools. ([source](https://openai.github.io/openai-agents-python/tracing/))

## Google ADK

Version or source: ADK 2.0 docs

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | Not found on the pages we read. You build its graph workflows yourself. ([source](https://adk.dev/)) |
| Can you rehearse the whole workflow without calling models or tools? | It can replace tool calls with errors, fixed replies or AI-written replies. We didn't find a whole-workflow rehearsal that calls no models. ([source](https://adk.dev/evaluate/environment_simulation/)) |
| How do you decide what needs approval? | Each tool can require confirmation, or a function can decide for each call. ([source](https://adk.dev/tools-custom/confirmation/)) |
| What happens if a change is interrupted? | The docs say tools run at least once, and may run again when you resume. For actions like purchases, they tell you to check for duplicates in the tool. ([source](https://adk.dev/runtime/resume/)) |

**What it offers that autobot-flow doesn't yet:** Graph workflows, and adapters for many models. ([source](https://adk.dev/))

## Temporal

Version or source: docs updated September to November 2026

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | Not found on the pages we read. Temporal keeps workflows running through failures; it isn't an agent planner. ([source](https://docs.temporal.io/ai.md)) |
| Can you rehearse the whole workflow without calling models or tools? | It has a simulator for retry settings. We didn't read its SDK testing docs, so we can't compare this fully. ([source](https://docs.temporal.io/encyclopedia/retry-policies)) |
| How do you decide what needs approval? | A workflow can wait until someone outside it makes a decision. ([source](https://docs.temporal.io/ai.md)) |
| What happens if a change is interrupted? | By default, failed activities are retried, so one may run more than once. You can limit it to one attempt. The docs recommend making activities safe to repeat. ([source 1](https://docs.temporal.io/activity-definition), [source 2](https://docs.temporal.io/encyclopedia/retry-policies)) |

**What it offers that autobot-flow doesn't yet:** Workflows that resume automatically after a crash, adjustable retries, and integrations with several agent frameworks. ([source 1](https://docs.temporal.io/ai.md), [source 2](https://docs.temporal.io/activities))

## MASFactory

Version or source: paper v2, May 2026

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | Yes. It turns plain language into a workflow people can edit and review at each stage. ([source](https://arxiv.org/html/2603.06007v2)) |
| Can you rehearse the whole workflow without calling models or tools? | You can preview and inspect the workflow's structure. We didn't find a whole-workflow rehearsal. ([source](https://arxiv.org/html/2603.06007v2)) |
| How do you decide what needs approval? | Interaction nodes bring a person into the workflow. We didn't find approval rules for tools. ([source](https://arxiv.org/html/2603.06007v2)) |
| What happens if a change is interrupted? | The paper says it has no built-in checkpoints for resuming partway through. ([source](https://arxiv.org/html/2603.06007v2)) |

**What it offers that autobot-flow doesn't yet:** A visual view of workflows, with tracing while they run. ([source](https://github.com/BUPT-GAMMA/MASFactory))

## AutoAgent

Version or source: 0.2.0 (February 2025)

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | It builds agents and workflows through conversation. We didn't find a way to edit the plan before running it. ([source](https://github.com/HKUDS/AutoAgent)) |
| Can you rehearse the whole workflow without calling models or tools? | Not found on the pages we read. It uses Docker to isolate the agents' environment, which isn't a rehearsal. ([source](https://github.com/HKUDS/AutoAgent)) |
| How do you decide what needs approval? | Not found on the pages we read. ([source](https://github.com/HKUDS/AutoAgent)) |
| What happens if a change is interrupted? | Not found on the pages we read. ([source](https://github.com/HKUDS/AutoAgent)) |

**What it offers that autobot-flow doesn't yet:** Building agents through conversation, with Docker isolation. ([source](https://github.com/HKUDS/AutoAgent))

## Multi-Agent Generator

Version or source: 1.0.0

| Question | What we found |
|---|---|
| Can it turn a written goal into a plan you can edit? | It turns plain English into agent teams, as code or JSON. We didn't find a built-in review step before running. ([source 1](https://github.com/aakriti1318/multi-agent-generator), [source 2](https://aakriti1318.github.io/multi-agent-generator/usage/)) |
| Can you rehearse the whole workflow without calling models or tools? | It can generate pytest tests. We didn't find a whole-workflow rehearsal. ([source](https://github.com/aakriti1318/multi-agent-generator)) |
| How do you decide what needs approval? | Not found on the pages we read. ([source](https://github.com/aakriti1318/multi-agent-generator)) |
| What happens if a change is interrupted? | Not found on the pages we read. It can generate tests for error handling and recovery. ([source](https://github.com/aakriti1318/multi-agent-generator)) |

**What it offers that autobot-flow doesn't yet:** It can generate code for several agent frameworks, and has more than 15 ready-made tools. ([source 1](https://github.com/aakriti1318/multi-agent-generator), [source 2](https://aakriti1318.github.io/multi-agent-generator/))
