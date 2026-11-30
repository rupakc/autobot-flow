.PHONY: check prepush

check:
	uv run ruff format --check . && uv run ruff check . && uv run mypy --strict src && uv run lint-imports && uv run pytest --cov && uv run python scripts/check_private_terms.py

# Run before every push. REFS is the refs you are about to push (default: the current branch),
# for example: make prepush REFS="main v0.1.0"
REFS ?= $(shell git symbolic-ref --short -q HEAD)

prepush:
	@test -n "$(strip $(REFS))" || { echo "prepush: no ref to scan (detached HEAD?); pass REFS=..."; exit 1; }
	@test -z "$$(git status --porcelain --untracked-files=all)" || { echo "prepush: the working tree is not clean"; exit 1; }
	uv run python scripts/check_private_terms.py --require-terms --history --commit-messages $(addprefix --ref ,$(REFS))
	@GITLEAKS="$$(uv run python scripts/fetch_gitleaks.py)" && \
		"$$GITLEAKS" git --redact --no-banner --config .gitleaks.toml --log-opts="$(REFS)" .
