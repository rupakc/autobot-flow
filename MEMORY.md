# Memory: decisions that are safe to publish

- Name: distribution and CLI `autobot-flow`, import `autobot_flow`. MIT license, owner Rupak
  Chakraborty.
- Python 3.11+. Base dependencies: `pydantic>=2.7,<3`, `PyYAML>=6,<7`, `jsonschema>=4.21,<5`.
  Test tools live in the `dev` dependency group.
- Version scheme: semantic versioning, pre-1.0 (current release 0.9.0). Published on PyPI
  (`pip install autobot-flow`) since 0.3.0. The owner approves each release.
- Packages: `spec`, `kernel`, `authority`, `store`, `effects`, `actions`, `compiler`, `harness`,
  `app`, `adapters`, `retrieval`, `sandbox`, `evals`, `service`, `testing`, with import rules
  enforced by import-linter. (`kernel`, `effects` and `testing` are reserved and currently empty.)
- Coverage gate: at least 95% branch coverage overall.
- Secret scanning: gitleaks, pinned to a release and checked against a saved SHA-256 per platform
  (`scripts/fetch_gitleaks.py`).
- Private-term scanning: `scripts/check_private_terms.py`. The list is kept outside the repo;
  forks cannot read the CI secret, so there the check reports `not_run`.
- Work happens on `main` in small commits; each push is scanned first and CI is watched afterwards.
