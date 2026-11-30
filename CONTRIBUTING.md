# Contributing

The project is pre-release and the owner is still deciding how outside contributions work. Issues
and small, focused pull requests are welcome.

## Setup

```
uv sync
make check
```

`make check` runs formatting, linting, strict typing, import-boundary checks, tests with at least
95% branch coverage, and the private-term scan. Windows runs the same commands directly.

## Rules

- Write tests first and watch them fail for the expected reason.
- Commits use Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:` and so on).
- Keep the base dependencies to `pydantic`, `PyYAML` and `jsonschema`. Anything else needs an
  explicit decision.
- Nothing specific to a private organization belongs in code, docs, fixtures, filenames or commit
  messages. The scanner reads a list kept outside the repository, set through
  `AUTOBOT_FLOW_PRIVATE_TERMS_FILE`, `AUTOBOT_FLOW_PRIVATE_TERMS` or `~/.autobot-flow-private/terms.txt`.
  Contributors without that list can still run `make check`; the scan then reports `not_run`.

## Before a push (maintainers)

Commit all changes, then run `make prepush` (or `make prepush REFS="main v0.1.0"`). It needs a clean
working tree, scans the full history of every ref, and fails if the term list, gitleaks or a ref is
missing. The first run downloads a pinned gitleaks release into `.tools/` and checks its SHA-256.
