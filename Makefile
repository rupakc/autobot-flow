.PHONY: check prepush

check:
	uv run ruff format --check . && uv run ruff check . && uv run mypy --strict src && uv run lint-imports && uv run pytest --cov && uv run python scripts/check_private_terms.py

# Run before every push, on a clean tree. The refs to push come from the REFS variable (space
# separated, e.g. make prepush REFS="main v0.1.0"); the default is the current branch.
# REFS is exported to the script as data and is never part of any shell command line.
export REFS

prepush:
	@uv run python scripts/prepush.py
