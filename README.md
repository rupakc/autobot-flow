# autobot-flow

**Status: pre-release (`0.1.0.dev0`). Nothing here is ready to use yet.**

autobot-flow is meant to turn a plain-text workflow description into a reviewed plan, then build,
simulate and run it with deterministic checks on every real-world effect. That is the goal, not
what exists today. The design lives in `docs/superpowers/specs/`.

## What works today

- An importable, typed Python package: `autobot_flow.__version__`.
- Empty packages for the planned layers (`spec`, `kernel`, `authority`, `store`, `effects`,
  `actions`, `app`, `testing`), with import rules between them enforced in CI.
- Development checks: formatting, linting, strict typing, import rules, tests with branch
  coverage, and a scanner that keeps organization-specific terms and secrets out of the repository.

There is no command-line tool, no workflow engine and no release on PyPI.

## Develop

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```
uv sync
make check
```

Before any push, commit everything and run `make prepush` (see `CONTRIBUTING.md`).

## Project files

- `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `CHANGELOG.md`
- `AGENTS.md`: shared rules for people and coding agents

## License

MIT. Copyright (c) 2026 Rupak Chakraborty.
