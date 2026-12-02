# Contributing

The project is pre-1.0 and the owner is still deciding how outside contributions work. Issues
and small, focused pull requests are welcome.

## Setup

```
uv sync
make check
```

`make check` runs formatting, linting, strict typing, import-boundary checks, tests with at least
95% branch coverage, and the private-term scan. On Windows, run the commands from the `Makefile`
directly.

To run a single test, use `uv run pytest tests/path/to/test_file.py::test_name -v`. The optional
framework adapters are tested separately with `make check-frameworks` (it installs the `langchain`
and `openai-agents` extras); those tests are skipped by `make check` when the libraries aren't
installed.

## Rules

- Write tests first and watch them fail for the expected reason.
- Commits use Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:` and so on).
- Keep the base dependencies to `pydantic`, `PyYAML` and `jsonschema`. Anything else needs an
  explicit decision, and new SDKs go in an optional extra, imported lazily.
- Everything is fully typed; `mypy --strict` and `ruff` must pass.
- Nothing specific to a private organization belongs in code, docs, fixtures, filenames or commit
  messages. The scanner reads a list kept outside the repository, set through
  `AUTOBOT_FLOW_PRIVATE_TERMS_FILE`, `AUTOBOT_FLOW_PRIVATE_TERMS` or `~/.autobot-flow-private/terms.txt`.
  Contributors without that list can still run `make check`; the scan then reports `not_run`.

## Maintainers

Pushing to `main`, the pre-push secret and private-term scans, the reviewed-findings file, upgrading
gitleaks, and the release process are documented in the [maintainer guide](docs/maintainers.md).
