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

The repository holds only UTF-8 text: every file version must be valid UTF-8 without control
characters (tab, LF, FF and CR excepted). Anything else (images, archives, UTF-16, Latin-1) is an
error that blocks both scanners; there is no allowlist yet.

Commit everything, then run `make prepush` (or `make prepush REFS="main refs/tags/v0.1.0"`). `REFS`
lists the branches or tags to push, as full refs or short names; a short name that matches both a
branch and a tag is refused as ambiguous. It is taken literally, never as shell text. The default
is the current branch. The history must be complete and local (no shallow clone, grafts, partial
clone or alternates), and the working tree must be clean.

`make prepush` first runs the real-gitleaks tests (`pytest -m gitleaks`) and stops if they fail.
Then `scripts/prepush.py` resolves each ref once and gives the same object IDs to every scan:

1. private terms: working tree, every file version, path, commit, author and tag message, and ref
   names (`scripts/check_private_terms.py`);
2. secrets, history: `gitleaks git` over the resolved commits with real paths (so path-based rules
   apply). gitleaks' `N commits scanned` line must equal `git rev-list --count`. This proves the
   expected commits were walked; it does not prove file content was read.
3. secrets, objects: every blob, commit and tag object is cut into overlapping text chunks (48 KiB
   with 12 KiB overlap, so any secret under 8 KiB lies wholly inside one chunk), each with a neutral
   name and first line and a unique fake token on its last line. gitleaks must report exactly one
   finding per fake token (so the whole chunk was read) and nothing else, and its `scanned ~N bytes`
   figure must equal the size of the chunks written. In gitleaks 8.30.1 that figure is the total
   size of the files it treated as scannable; files it skips by type are left out, so a skip makes
   the figure too small. The fake tokens are what prove the content was read.

Both gitleaks scans ignore `gitleaks:allow` comments and redact matches. `.gitleaksignore` and any
`.gitleaks.toml` other than `extend = { useDefault = true }` are rejected. At the end the refs are
resolved again; any that moved fail the check. Only the IDs that were scanned are printed. Push
exactly those, because a later check cannot cover a ref that moves afterwards:

    git push origin <object-id>:<full-destination-ref>

For an annotated tag use the tag object's ID. The script never pushes. Refs that were not listed
(other branches, tags) are not scanned, so do not push them.

The first run downloads a pinned gitleaks release into `.tools/` and checks its SHA-256. The tests
that use it fail (they never skip) if it cannot be obtained, also in `make check` and CI.

## What the scanners do not catch

- Private terms: base64, hex, percent, escape and entity encodings are not decoded; neither are
  terms split by other characters, other ciphers, or text inside images. Objects not reachable from
  the scanned refs (reflog, stash) are not scanned.
- Secrets: a secret longer than 8 KiB can span chunks; compressed archives and images are refused,
  not opened. A run that is killed with SIGKILL leaves its private temporary folder behind; SIGINT
  and SIGTERM remove it.
- Build output (`check_private_terms.py --path dist/`): this mode opens zip, whl, jar, egg, tar,
  gz, tgz, bz2, tbz, tbz2, xz, txz, lzma and tlz, and reads Latin-1, Windows-1252, UTF-16 and
  UTF-32 text. These archive suffixes and headers fail the scan instead: 7z, rar, zst, tzst, lz4,
  lz, lzo, z, br, cab, cpio, deb, rpm and ar. Any other format is not detected.
- Limits (reaching one fails the scan): 64 MiB per file version or archive expansion, 1 GiB read in
  one run, 900 seconds, 10,000 archive members, 5 nested archive levels, 1,000,000 paths in history.

## Continuous integration

Pull requests never receive the term list. They show a job named `private-terms-not-run`, which says
the scan did not run; it is not a pass. The real scan (`private-terms-main`, in
`.github/workflows/private-terms.yml`) runs only on pushes to `main` and fails if the secret is
missing. Do not make either job a required check on pull requests: a skipped or not-run job must
never stand in for the real scan.
