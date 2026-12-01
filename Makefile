.PHONY: check check-frameworks prepush

check:
	uv run ruff format --check . && uv run ruff check . && uv run mypy --strict src && uv run lint-imports && env -u PYTEST_ADDOPTS -u PYTEST_PLUGINS uv run pytest --cov && uv run python scripts/check_private_terms.py

# Real optional libraries, offline (sockets blocked). Not part of make check and never needed for
# coverage: those tests are skipped when the libraries aren't installed.
check-frameworks:
	uv run --locked --extra langchain --extra openai-agents pytest -m framework tests/frameworks -q -p no:cacheprovider

# Run before every push, on a clean tree. The branches or tags to push come from REFS (space
# separated full refs or short names, e.g. make prepush REFS="main refs/tags/v0.1.0"); the default
# is the current branch. REFS is taken literally (also from the command line) and exported to the
# script as data; it is never part of a shell command line. Push exactly the IDs it prints:
#   git push origin <object-id>:<full-destination-ref>
override REFS := $(value REFS)
export REFS

# The real gitleaks tests run first (REFS removed from their environment); if they fail,
# nothing is scanned and nothing passes.
prepush:
	@env -u REFS -u PYTEST_ADDOPTS -u PYTEST_PLUGINS uv run pytest -q -m gitleaks -p no:cacheprovider
	@uv run python scripts/prepush.py
