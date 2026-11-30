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

Commit all changes, then run `make prepush` (or `make prepush REFS="main v0.1.0"`; refs are passed
as data and the default is the current branch). It needs a clean working tree and fails if the term
list, gitleaks, git or a ref is missing. It runs `scripts/prepush.py`, which:

- scans the full history of each ref (every file version, path, commit, author and tag message,
  and the ref names) for private terms, and
- writes every file version, commit and tag object reachable from the refs to a private temporary
  folder under its object ID and scans them with the pinned gitleaks (`gitleaks:allow` comments are
  ignored, all matches are redacted, and no ignore file or allowlist is accepted).

The first run downloads a pinned gitleaks release into `.tools/` and checks its SHA-256.

## What the scanners do not catch

- Private terms: base64, hex, percent, escape and entity encodings are not decoded; terms split
  by other characters, other ciphers, text inside images or PDFs, and archive formats other than
  zip, tar, gzip, bzip2, xz and lzma (these fail the scan instead). Objects not reachable from the
  scanned refs (reflog, stash) are not scanned.
- Secrets: compressed archives and images are not opened by the secret scan.
- Limits (reaching one fails the scan): 64 MiB per file version or archive expansion, 1 GiB read in
  one run, 900 seconds, 10,000 archive members, 5 nested archive levels.

## Continuous integration

Pull requests never receive the term list. They show a job named `private-terms-not-run`, which says
the scan did not run; it is not a pass. The real scan (`private-terms-main`, in
`.github/workflows/private-terms.yml`) runs only on pushes to `main` and fails if the secret is
missing. Do not make either job a required check on pull requests: a skipped or not-run job must
never stand in for the real scan.
