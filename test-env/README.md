# Test environments

[Ops Toolbox](../README.md) / **Test environments**

Test machinery that does not live inside a script package. Two different kinds
of thing share this folder, and the difference matters:

[`CONTRIBUTING.md`](../CONTRIBUTING.md) describes how to work with all of this
— the suite table, the hand-rolled harness style, and the defects that shaped
what a test here has to assert.

| Path | What it is | Run by `./run-tests.sh`? |
| --- | --- | --- |
| [`static/`](static/) | The repository-wide convention checks (`./run-tests.sh static`) | **yes**, and by CI |
| [`python/`](python/) | The unit tests for the Python helpers (`./run-tests.sh python`) | **yes**, and by CI |
| [`lint/`](lint/) | The linters CI's `Lint` job runs — `bash -n`, ShellCheck, actionlint, Hadolint, PSScriptAnalyzer, yamllint, markdownlint — at CI's pinned versions (`./run-tests.sh lint`) | **yes**, and by CI: the `Lint` job calls it |
| [`lib/`](lib/) | `discover_clis.sh`, the "which tracked files are command-line scripts" rule | sourced by `static/check_conventions.sh`; `static/test_doc_citations.sh` applies the same exclusion rule but reimplements it, and the python suite does not use it |
| [`chef/`](chef/) | A self-contained Chef cookbook sandbox | **no** |
| [`go/`](go/) | A self-contained Go sandbox | **no** |

## Requirements

Different halves of this folder want different things, which is the practical
form of the distinction above.

| Requirement | Needed by | Notes |
| --- | --- | --- |
| **Bash and `git`** | [`static/`](static/) | The whole of it. `run.sh` exits early without `git`, because every check discovers its subjects from the git index. **No Docker, no network.** |
| **`python3`** | [`python/`](python/) | The suite picks `/usr/bin/python3` on macOS deliberately — that is the interpreter the shell scripts call, and it is 3.9. It runs under stdlib `unittest`, so nothing has to be installed. |
| **`python3` 3.9+** | [`static/`](static/) | Required for catalog and RouterOS evidence validation. |
| **`python3` with PyYAML** | [`static/`](static/), optionally | Only for the `.winget` configuration shape check, which prints a `warn` and skips itself when either is missing. |
| **`ruff`** | [`python/`](python/), optionally | Lints the repository if installed; the suite says it skipped the lint if not. |
| **The pinned linters** | [`lint/`](lint/), each optionally | ShellCheck, actionlint and Hadolint at the versions in `.github/ci-tool-checksums.env`; yamllint, PSScriptAnalyzer and markdownlint-cli2 at the versions in `ci.yml`. A missing or differently-versioned tool is a named skip, never a pass; `LINT_FETCH=1` downloads the three release binaries and verifies them against the recorded digests, `LINT_ALLOW_UNPINNED=1` runs whatever version is on PATH with a warning. A run in which no linter ran fails. **No network unless `LINT_FETCH=1`.** |
| **Docker with Compose v2** | [`chef/`](chef/), [`go/`](go/) | Only the sandboxes. Neither is part of `./run-tests.sh` or of CI. |

## Quick start

The suites that run are called through the aggregator at the repository root,
so this is the same command CI uses:

```bash
./run-tests.sh static      # repository-wide conventions: bash + git + python3, no Docker
./run-tests.sh python      # the Python helpers' unit tests, on the host python3
./run-tests.sh lint        # what CI's Lint job runs, with CI's pins; skips name the missing tool
./run-tests.sh --list      # every suite, its package directory and what it needs
```

`static` is the one to run first on an unfamiliar checkout: it discovers its own
subjects from the git index rather than from a list, so it has an opinion about
every tracked script — including one added five minutes ago.

## The suites that run

**[`static/`](static/)** — `check_conventions.sh`, `check_pin_age.sh` for the
three pin files Dependabot does not watch, the two RouterOS checks that
need no Docker, `test_run_tests.sh` for the aggregator's own contract,
`test_branch_name.sh` and `check_branch_name.sh` for branch names and titles,
`check_no_attribution.sh` (with `test_no_attribution.sh`) for tool attribution
in the tracked files, and `test_doc_citations.sh` for the documentation ones. It discovers its own subjects from the git index rather
than keeping a list, so a new script is covered by the commit that adds it:
the `--help` and unknown-flag contracts, shebangs, file modes, `.gitattributes`
coverage, Bash 3.2 constructs, the deliberately-duplicated blocks, the
dry-run promise checked against the filesystem, and the rule that a suite must
pin every environment variable the scripts it runs read from the host
(`host_env_vars.awk` derives that set from each script). **No Docker and no
network.**

**[`lint/`](lint/)** — `run.sh`, the local counterpart of the `Lint` job in
`.github/workflows/ci.yml`, and the command that job runs. The seven
invocations are copies of CI's, flag for flag and glob for glob, and the
versions are read from the same two files CI reads rather than from whatever is
on PATH. It exists because those linters had no local entry point at all: a
changelog fragment reached a pull request with a markdownlint violation while
the linter sat installed on the same machine. Every zero-file case is a
failure, a missing tool is a named skip, and a run in which nothing ran fails.
Almost all of it is bash + git; the one exception is the `.winget`
configuration shape check, which shells out to `python3` with PyYAML and
prints a `warn` and skips if either is missing.

**[`python/`](python/)** — `run.sh` runs the helpers' unit tests under stdlib
`unittest` with whichever `python3` it finds (`/usr/bin/python3` on macOS,
because that is the interpreter the shell scripts call), then `ruff check` over
the repository if ruff is installed and says it skipped the lint if not. There
is **no Docker image, no `justfile` and no dev container here** — the modules
under test import nothing outside the standard library, so the sandbox one
would provide buys nothing.

Both are called through [`../run-tests.sh`](../run-tests.sh), which CI calls in
turn, so a green run locally and a green run in CI mean the same thing.

## The sandboxes that do not

`chef/` and `go/` are **local playgrounds for writing Chef cookbooks and Go
code**, kept here because they are useful and self-contained. They are not part
of this repository's test run:

- `./run-tests.sh` has no `chef` or `go` suite. Nothing in
  [`.github/workflows/`](../.github/workflows/) invokes their `run.sh` or their
  `just ci`. Those run when you run them, on your machine, with Docker up.
- What CI *does* cover is the scaffolding as text, through the repository-wide
  lint job: ShellCheck over every tracked `*.sh` (so both `run.sh` files),
  yamllint over the compose and config YAML, markdownlint over the READMEs.
  The `Dockerfile`s are linted by `just lint-env` inside the sandbox and by
  pinned Hadolint over every tracked Dockerfile in repository CI. The
  language/tool runtime checks below remain opt-in.

So a change to `chef/` or `go/` that breaks a converge or a test will not be
caught by opening a pull request. Run `just ci` in the folder you touched.

Both share the same shape: a Docker runner (`run.sh` with
`up`/`down`/`logs`/`ps`/`shell`, `--once`, `--rebuild`), a `justfile` of
shortcuts, a dev container reusing the same image, and two layers of linting —
the target code (Cookstyle, golangci-lint) and the scaffolding itself
(`shellcheck`, `hadolint`, `yamllint`, exposed as `just lint-env` and included
in `just ci`).

### Chef (`chef/`)

Chef Infra cookbook toolchain in one place: [Test Kitchen](https://kitchen.ci/)
with the [kitchen-dokken](https://github.com/test-kitchen/kitchen-dokken)
driver, so converges run in containers on the host's Docker socket, plus
Cookstyle for lint, ChefSpec for unit tests and InSpec for integration. Full
commands, layout table, and cookbook authoring notes:
**[`chef/README.md`](chef/README.md)**.

### Go (`go/`)

Go 1.23 in Docker with **golangci-lint**, **goimports** and **govulncheck**;
module and build caches live in named volumes so rebuilds are fast. Details and
layout table: **[`go/README.md`](go/README.md)**.
