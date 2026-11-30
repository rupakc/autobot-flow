---
name: egm-cycle
description: Use when planning or finishing a milestone, to run the Elephant-Goldfish review cycle on a plan and then on the built code.
---

# Elephant-Goldfish cycle

The "elephant" remembers the whole project; the "goldfish" reads one document fresh.

1. **Plan without product code.** Write the milestone plan, acceptance checks and failure cases.
2. **Goldfish review.** Spawn the `goldfish-reviewer` agent with only the plan file path. Give it no
   other context. Fix every blocker and major gap, then use a new reviewer. Stop when no blockers
   remain. After three rounds, bring the remaining blockers to the owner.
3. **Build with tests first.** Fan out only independent tasks with fixed interfaces, in separate
   worktrees, and at most two agents at once.
4. **Drift check.** Run `drift-checker`. Record any approved change to the design.
5. **Safety and diff review.** Run `safety-reviewer` and an independent review of the diff. Fix
   findings, then run `make check` again.
6. **Ship small.** Commit, run `make prepush`, push, watch CI to the end, fix failures, and update
   the progress notes. Ask the owner before the first public push or any release.

Check usage before each agent batch. Start no new work at 75% of the 5-hour window or 60% of the
week.
