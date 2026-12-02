# AGENTS.md: shared rules for people and coding agents

`CLAUDE.md` imports this file. Keep the rules here, not there.

## Project

`autobot-flow` (import `autobot_flow`, CLI `autobot-flow`) turns plain-text workflow
descriptions into safe, tested agent workflows. Core principle: models propose; deterministic code
validates, authorizes, records and decides. The design is in `docs/superpowers/specs/`; the plan
is in `docs/superpowers/plans/`. The project is public and pre-1.0 (current release 0.9.0, on PyPI).

## Hard constraints

- Python 3.11+, fully typed. `mypy --strict` and `ruff` must pass.
- Base dependencies are only `pydantic>=2.7,<3`, `PyYAML>=6,<7` and `jsonschema>=4.21,<5`. No
  provider, framework or cloud SDK in the base install, and no telemetry. Test tools go in the
  `dev` dependency group.
- MIT license, owner Rupak Chakraborty. The repository is public: nothing
  organization-specific may appear in code, docs, fixtures, filenames, commit messages or history.
  The private term list lives outside the repo (`~/.autobot-flow-private/terms.txt` or the
  `AUTOBOT_FLOW_PRIVATE_TERMS_FILE` / `AUTOBOT_FLOW_PRIVATE_TERMS` variables). Never open, print,
  copy or commit it. Tests use made-up terms such as `acme-internal` and never the real list.
- Write everything from scratch. Do not copy code, prompts, schemas, fixtures or names from other
  systems.
- Keep the repo-local git identity (a GitHub noreply address). Never add a personal email to a
  file. Contact instructions point to GitHub.
- No local paths under a user's home folder in public files, except generic `~` paths.
- Public claims must be true today. Do not describe features that do not exist.
- Import boundaries (checked by `lint-imports`, including indirect imports): `spec` imports nothing
  else from the project; `kernel` and `authority` import only `spec`; `testing` never imports
  `actions`.

## Commands

- `make check`: format check, lint, strict types, import rules, tests with at least 95% branch
  coverage, private-term scan.
- `make prepush [REFS="main refs/tags/v0.9.0"]` (runs `scripts/prepush.py`): runs the real
  gitleaks tests first; needs a clean tree and complete local history; scans the resolved IDs of
  the listed branches/tags for private terms and for secrets under five file names (see CONTRIBUTING.md;
  reviewed false positives live in `.gitleaks-reviewed.toml`, every entry needs owner review).
  Every file must be UTF-8 text. Never put a ref into a shell command line. Push exactly the
  printed IDs: `git push origin <object-id>:<full-destination-ref>`.

## Workflow: Elephant-Goldfish cycle

Plan the whole milestone up front (the elephant), then build and review it in small, independently
checked steps (the goldfish):

1. Write the milestone plan, acceptance checks and failure cases without product code.
2. A fresh reviewer with no context reads only the document. Fix blockers and major gaps, then use
   a new reviewer until none remain. After three rounds, remaining blockers go to the owner.
3. Build with tests first. Fan out only independent work with fixed interfaces and separate
   worktrees.
4. Compare the code with the design and record any approved change.
5. Run full checks, review the diff independently, fix findings and check again.
6. Commit small, working changes to `main`, scan, push, and update the progress notes.

Commits use Conventional Commits.

## Usage limits and agents

- Check account usage before each agent batch, during long batches and at milestones.
- Stop starting new work at 75% of the 5-hour window or 60% of the week. Other work in the main
  session may continue; independent reviews wait, and nothing needing one is marked complete.
- Run at most two development agents at once, with narrow tasks and short summaries. Check memory
  and CPU first.
- Never use paid extra usage to get past a limit.

## Pushing and releasing

- Scan before every push: run `make prepush` on a clean tree.
- Watch CI after every push to the end, and fix failures before starting the next task.
- Ask the owner before any release (GitHub release or PyPI).
- Never change repository settings, secrets or tags without the owner's approval.

## When unsure

Check primary docs or run a small test. If the answer could change user-visible behavior,
security, cost or public claims and is still unclear, ask the owner. Never invent it.
