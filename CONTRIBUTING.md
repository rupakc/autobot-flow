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
   names (`scripts/check_private_terms.py`). It never prints file, archive-member or ref names.
2. secrets: every blob, commit and tag object, every tree's file names and the ref names are cut
   into overlapping text chunks (48 KiB with 12 KiB overlap, so a secret under 8 KiB lies wholly
   inside one chunk; a longer one can be missed). Each chunk is written under five neutral names
   (`.txt`, `.php`, `.tf`, `.yaml` and `nuget.config` in its own folder) and scanned by one run of the
   pinned gitleaks. Only five default rules have a path condition and these names satisfy four of
   them; the fifth, `pkcs12-file`, looks at the name only, so any path ending in `.p12` or `.pfx`
   (any case) fails the check. Every chunk file has a neutral first line and ends with a filler line
   and its own fake token, different in all five copies. gitleaks must report exactly one finding for each fake token, so every
   chunk was read to its end under every name, and nothing else; its byte count must equal the
   size of the files written. In gitleaks 8.30.1 that count excludes files skipped by type, so it
   cannot prove content was read; the tokens do.

`gitleaks:allow` comments are ignored and matches are redacted. gitleaks always runs with a fixed
config written by the script (the default rules), never with a file from the repository. A pushed
commit that has a `.gitleaksignore`, or a `.gitleaks.toml` other than
`extend = { useDefault = true }`, is rejected too. The history is not scanned
with `gitleaks git`: it hides renames and `-U0` context and counts commits differently from Git.
At the end the refs are resolved again; any that moved fail the check. Only the IDs that were
scanned are printed. Push exactly those, because a later check cannot cover a ref that moves
afterwards:

    git push origin <object-id>:<full-destination-ref>

For an annotated tag use the tag object's ID. The script never pushes. Refs that were not listed
(other branches, tags) are not scanned, so do not push them. The first run downloads a pinned
gitleaks release into `.tools/` and checks its SHA-256 before the file gets its real name. Temporary
failures (timeouts, dropped or unreachable connections, failed name lookups, truncated bodies, HTTP
408, 429, 5xx and the expired-link 618) are tried up to four times in total, always from the original
release URL. Other HTTP errors, certificate errors, local file errors, a download over 64 MiB, a
redirect away from https and a wrong checksum stop at once. One 90-second deadline covers name
lookups, connections, redirects, reading and waits; later data is never used. Each connection starts
with at most the time left as its socket timeout, and each receive gets a new one. A name lookup
ignores that timeout, and connecting to several addresses or a TLS handshake uses the value set at
the start. They may continue in a background thread, but the script stops waiting for it at
the deadline and drops its result. Checking and unpacking the file come after the deadline. The tests that use it fail (they never skip)
if it cannot be obtained, also in `make check` and CI. `make check` and `make prepush` run pytest
without `PYTEST_ADDOPTS` or `PYTEST_PLUGINS` so a leftover setting cannot skip tests.

### Reviewed findings

`.gitleaks-reviewed.toml` lists confirmed false positives. Each entry names a full blob ID, one rule ID,
the exact number of distinct findings in that blob and a reason; no values, paths, patterns or
wildcards. The file is read from the commits being pushed, never from the working tree or index. It
must be a regular file (mode 100644), and all the refs in one run must have the same file or all lack
it. Without the file there are no exceptions.

A plain finding's position gives the exact text it matched, so the copies from overlapping chunks and
the five names count once. gitleaks also decodes text (base64, hex, percent and unicode escapes), and
it gives every finding inside one encoded block the position of the whole block. Its redacted report
cannot tell those apart, and two chunks can each report a different one. So **no entry can excuse a
blob and rule that has a decoded finding**, a position repeated in one file, or a match that starts
in the line the scan adds before each chunk. Change the file instead; if it is already in pushed
history, ask the owner.

**Inspect the whole match, not only the first value.** One match can hold several secrets: two NuGet
passwords on one line are one finding, because the rule matches from the first to the last. Some
alarms come from the five names: the Terraform rule (`hashicorp-tf-password`) also reads Python. It
flags a variable called `password` that is set, with `=`, to the double-quoted word `changeme1`, or
to a similar value of 8 to 20 characters. Build such test values from pieces when the test runs
instead of adding an entry.

An entry applies only if blob, rule and count all match; otherwise every finding of that blob
and rule blocks, and so do other rules in the same blob. An entry whose blob is reachable but no
longer has exactly that many findings is a stale entry and fails the check. Entries never apply to
commit or tag objects, file or ref names or the fake tokens, never skip scanning a blob, and have no
effect if the blob is not reachable from the scanned refs. The file must be well formed (no
duplicates, unknown fields, bad IDs, counts below 1 or empty reasons). **The owner or controller must
review every new entry.** The scan prints how many reviewed findings it used, nothing else.

### Upgrading gitleaks

1. Read the new release's `config/gitleaks.toml`; compute its SHA-256 and list the rules with a
   `path` condition (`tomllib.load(...)`, `[r["id"] for r in rules if "path" in r]`).
2. If the path rules changed, change `NAMES` in `scripts/prepush.py` so a name satisfies each of them
   (or refuse the path like `.p12`), and add a test with the exact rule ID.
3. Update `VERSION`, `CHECKSUMS` (from the release's `checksums.txt`) and the `REVIEWED` block in
   `scripts/fetch_gitleaks.py` together. `test_reviewed_defaults_travel_with_the_pinned_version`
   fails if `VERSION` and `REVIEWED["version"]` differ. That test is offline: it proves only that the
   two were edited together, not that the hash is right; step 1 is the review.

## What the scanners do not catch

- Private terms: base64, hex, percent, escape and entity encodings are not decoded; neither are
  terms split by other characters, other ciphers, or text inside images. Objects not reachable from
  the scanned refs (reflog, stash) are not scanned.
- Secrets: a match that spans more than the 12 KiB overlap (or any secret over 8 KiB) can be missed;
  compressed archives and images are refused, not opened; obfuscated secrets are not found. A run that is killed with SIGKILL leaves its private temporary folder behind; SIGINT
  and SIGTERM remove it.
- Build output (`check_private_terms.py --path dist/`): this mode opens zip, whl, jar, egg, tar,
  gz, tgz, bz2, tbz, tbz2, xz, txz, lzma and tlz, and reads Latin-1, Windows-1252, UTF-16 and
  UTF-32 text. These archive suffixes and headers fail the scan instead: 7z, rar, zst, tzst, lz4,
  lz, lzo, z, br, cab, cpio, deb, rpm and ar. Any other format is not detected.
- Limits (reaching one fails the scan): 64 MiB per file version or archive expansion, 1 GiB read in
  one term scan, 128 MiB of object data in one secret scan (it is written five times), 900 seconds, 10,000 archive members, 5 nested archive levels, 1,000,000 paths in history.

## Continuous integration

Pull requests never receive the term list. They show a job named `private-terms-not-run`, which says
the scan did not run; it is not a pass. The real scan (`private-terms-main`, in
`.github/workflows/private-terms.yml`) runs only on pushes to `main` and fails if the secret is
missing. Do not make either job a required check on pull requests: a skipped or not-run job must
never stand in for the real scan.
