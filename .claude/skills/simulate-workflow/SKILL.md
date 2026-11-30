---
name: simulate-workflow
description: Use when you need to check a workflow plan by simulation before any real effect. Pre-release stub.
---

# Simulate a workflow

Status: the simulation tooling (`autobot_flow.testing`) does not exist yet, so this skill cannot
run a simulation today. When it is added, update this file with the exact commands.

Principles that already apply:

- Simulate before any real effect. Use fakes for every external system; never call a live service
  or spend money in a simulation.
- Include failure cases, not only the happy path: refused approvals, timeouts, duplicate requests
  and partial failures.
- Simulation finds problems; it does not prove a workflow is safe. Say so in any report.
- Record the plan hash, the inputs and the outcome, so a run can be reproduced.
