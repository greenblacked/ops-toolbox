# MikroTik script tests (RouterOS 7.25.3)

[Ops Toolbox](../../README.md) / **MikroTik script tests (RouterOS 7.25.3)**

Integration tests that run **real RouterOS CHR 7.25.3** in QEMU inside Docker and
exercise every `*.lua` in the package — `../core/` and `../features/` alike.
Two services run side by side:

- `chr` — Alpine + QEMU + the official CHR 7.25.3 disk (talks to host on
  `127.0.0.1:8728` for ad‑hoc inspection).
- `tester` — Python + `RouterOS-api` + `pytest`. Talks to `chr` on the Docker
  network and runs the test suite. **No host Python is required.**

## Contents

- [When it runs in CI](#when-it-runs-in-ci)
- [Requirements](#requirements)
- [Run](#run)
- [What is tested](#what-is-tested)
- [Environment](#environment)
- [Troubleshooting](#troubleshooting)
- [Release checks and version bumps](#release-checks-and-version-bumps)
- [Comparing a candidate with the pin](#comparing-a-candidate-with-the-pin)
- [License](#license)
- [See also](#see-also)
- [Credits](#credits)

## When it runs in CI

Nightly at 03:37 UTC, on demand, and on any pull request touching `mikrotik/`,
`run-tests.sh`, or `.github/workflows/chr.yml`. The path filter is the point:
booting a router costs minutes, and it should cost them only where a real
router is the one thing that can answer the question. A nightly run cannot
answer it for a change under review, because by the time it fires the change
has usually merged.

## Requirements

- Docker (with the `compose` v2 plugin). Tested on Docker Desktop on macOS and
  on Docker Engine on Linux.
- On Apple Silicon: CHR is x86_64, so the `chr` service is pinned to
  `linux/amd64` and runs through Rosetta + QEMU TCG. First boot can take
  several minutes. The effective ceiling is the healthcheck's, 20 minutes;
  `run.sh --wait-timeout` defaults to 1800 s and never binds first.
- Hardware acceleration needs no edit. `run.sh` layers `docker-compose.kvm.yml`
  on automatically when `/dev/kvm` is present and readable and writable, which
  is ~10x faster and is what Linux CI gets. The device is kept out of
  `docker-compose.yml` because compose fails hard on a device that does not
  exist, which would break every macOS and Docker Desktop developer. Set
  `CHR_KVM=0` to force it off.

## Run

From anywhere in the repo:

```bash
./mikrotik/tests/run.sh
```

The suite only permits Docker service `chr:8728` with the explicit lab flag,
a matching CHR/x86_64 identity and QEMU NIC MAC, the expected version, and
no existing scripts or test backup files. It checks these conditions **before
its first write**. Reused or manually populated VMs fail closed; discard the
Docker volume and start a fresh lab. Do not point the tester at a physical
router or a production CHR instance.

The CHR Dockerfile also refuses to build without a valid SHA-256 digest,
even when invoked outside the wrapper.

That builds both images, brings `chr` up, waits for the API healthcheck,
runs `pytest` inside `tester`, and tears the stack down. To pass extra args
to pytest:

```bash
./mikrotik/tests/run.sh -k version_matches -vv
```

The checked-in version lives in `routeros-version.env`. To test a candidate
without changing tracked files, override it for one run — and override the
digest with it:

```bash
ROUTEROS_VERSION=7.25.3 \
ROUTEROS_SHA256=<digest of that image> ./mikrotik/tests/run.sh
```

`ROUTEROS_SHA256` falls back to the pinned digest, which belongs to the pinned
version, so overriding the version alone fails the image build on a checksum
mismatch rather than testing the candidate. `routeros_version.py record-hash`
prints the digest for a version. The digest is mandatory and an empty one is
fatal: the CHR image boots as a kernel with this repository mounted, so it is
never downloaded without an integrity check.

`record-hash` refuses to print a digest for a transfer it cannot show was
complete, and names the host and byte count on stderr. Hashing a partial
download is worse than failing to hash one, because the result looks like an
answer: two scheduled checks recorded two different digests for the same
archive before the length was compared. The body must also open with a ZIP
signature, so an error page served under a 200 is refused whatever its
`Content-Type` claims. A host is retried three times with a growing pause, the
way the Dockerfile's `wget --tries=3` retries it, except after a 404 or another
4xx that no retry can change, when the next mirror is tried at once.

`EXPECT_ROUTEROS_VERSION` follows `ROUTEROS_VERSION` automatically, so the
suite proves that the requested image is the image that actually booted.

To keep `chr` running between iterations (e.g. while debugging tests):

```bash
KEEP_CHR=1 ./mikrotik/tests/run.sh
# then iterate quickly:
docker compose --env-file mikrotik/tests/routeros-version.env \
  -f mikrotik/tests/docker-compose.yml run --rm tester -k some_test
# stop when done:
docker compose --env-file mikrotik/tests/routeros-version.env \
  -f mikrotik/tests/docker-compose.yml down -v
```

Manual flow (if you don't want the wrapper):

```bash
cd mikrotik/tests
set -a
. ./routeros-version.env
set +a
export EXPECT_ROUTEROS_VERSION="$ROUTEROS_VERSION"
docker compose build
docker compose up -d --wait --wait-timeout 1800 chr
docker compose run --rm tester
docker compose down -v
```

## What is tested

1. **Version** — `/system resource` `version` starts with the exact requested
   release (a patch suffix is accepted only when the requested version omits it).
2. **Source acceptance** — every `.lua` under `mikrotik/` is added as a
   `/system script` and removed. RouterOS rejects malformed source at `add`
   time, so this catches syntax issues against the live 7.25.3 parser.
3. **Safe execution** — `wan_failover_notify`, `health_check`, and
   `detect_internet` are loaded under their production names and executed.
   `tg_send` is replaced with a **stub** for the test session that records
   the message text but does not call Telegram, so tests do not depend on
   external network reachability.
4. **Backup behaviour** — `backup` is run and its output inspected: the pair it
   writes carries the router's own date and the installed version, and a
   seeded older generation is gone afterwards. The decoy matters — two runs on
   the same day at the same version produce the same filename, so the second
   overwrites the first and deletes nothing, which would pass a naive test
   while proving nothing about retention.
5. **Update-check failure path** — `update_check` is run with
   `UPDATE_CHECK_MAX_WAIT=0`, which skips its poll loop and lands it on the
   timeout path whether or not the CHR can reach MikroTik. The stub's recorded
   message must say the check failed, and must contain no malformed percent
   escape: the text is posted URL-encoded, so a bare `%` is a defect that
   otherwise only shows up as a mangled Telegram message.

Some execution paths remain **expected failures** on RouterOS 7.25.3 because
they reference unquoted globals or locals containing underscores.
MikroTik's [scripting manual](https://help.mikrotik.com/docs/spaces/ROS/pages/47579229/Scripting)
requires variable names containing non-alphanumeric characters to be quoted.
Script installation can succeed even when execution fails. In particular,
the legacy `update_check.lua` retains invalid identifiers; `backup.lua`
has already been migrated to CamelCase globals. Run the tests for exact
current outcomes rather than assuming every historical xfail persists:

| path | result |
| --- | --- |
| `/system script run` | refused at the underscore |
| `:parse` | refused, reported against the parsed string |
| `/system scheduler` | refused, logged as `(scheduler:NAME)` at the underscore |
| `/system script add` | accepted — the source is stored intact |

Two explanations were tested and ruled out. **QEMU** is not it: the failure is
identical with `/dev/kvm` handed to the container, same tests, same column. Nor
is it **permissions**, though that masked it for one round — a script added
through the API carries no policy, an on-event script runs with the
intersection of its own policy and the scheduler entry's, and empty intersects
to empty. Fixing that turned "not enough permissions" into the parse refusal
underneath.

The tests are kept rather than deleted, and their expected-failure markers
are strict: a formerly failing case that unexpectedly passes now fails CI
until its source, behavior and compatibility documentation are reviewed. Until then, `add → remove` is the ceiling for these
two scripts, and it is worth being clear about what that does and does not
prove — RouterOS accepts the source; nothing here has run it.

`reboot-and-flush` (reboots the VM), `change_WIFI_pw` (touches wireless
profiles), and `tg_send` itself are intentionally **not executed** — only their
`add → remove` parse step runs. `update_check` is executed only on its timeout
path; the branch that reports an available upgrade needs an update server
saying so, which is not something a test can arrange.

## Environment

| Variable | Default | Meaning |
| --- | --- | --- |
| `ROUTEROS_VERSION` | value in `routeros-version.env` | CHR version to download and image tag |
| `ROUTEROS_SHA256` | value in `routeros-version.env` | SHA-256 of that image. Mandatory; an empty or malformed value exits `1` |
| `CHR_KVM` | `1` | Set `0` to refuse hardware acceleration even where `/dev/kvm` is usable |
| `ROUTEROS_HOST` | `chr` (in tester), `127.0.0.1` (host) | API host |
| `ROUTEROS_PORT` | `8728` | API port |
| `ROUTEROS_USER` | `admin` | API user |
| `ROUTEROS_PASSWORD` | empty | API password (default CHR has none) |
| `ROUTEROS_WAIT_SEC` | `180` | API readiness budget after `chr` is healthy |
| `EXPECT_ROUTEROS_VERSION` | `ROUTEROS_VERSION` | Version expected from `/system/resource` |
| `KEEP_CHR` | `0` | If `1`, `run.sh` leaves CHR running on exit |
| `CHR_MEM_MB` | `512` | RAM passed to QEMU (`-m`) |
| `CHR_JUNIT_DIR` | empty | Set by `compare.sh`: a writable directory for the run phase and the pytest report |
| `CHR_UPGRADE_DIR` | empty | Set by `compare.sh`: a directory holding the candidate npk; `run.sh` then runs the upgrade check instead of pytest |

## Troubleshooting

- **`Ports already in use on 127.0.0.1: 8728…`** — another local process is
  listening; stop it or change the host port mapping in `docker-compose.yml`.
- **Healthcheck timeout / `up --wait` failed** — under TCG nested emulation
  on Apple Silicon, first boot can be slow. The healthcheck retries for ~20
  minutes; if it still fails, check `docker compose logs chr` for QEMU
  errors. `run.sh` auto-dumps the last 200 log lines on failure.
- **API login fails** — if you previously set a password on the CHR via SSH,
  pass `ROUTEROS_PASSWORD=…` to `run.sh`.
- **macOS Docker Desktop slow** — enable Rosetta in Docker Desktop settings
  (Settings → General → "Use Rosetta for x86/amd64 emulation on Apple Silicon").

## Release checks and version bumps

`routeros_version.py` reads MikroTik's official stable or long-term RSS feed,
validates the release number, and confirms that the matching CHR VDI archive is
available. Its `check` command does not modify files:

```bash
python3 mikrotik/tests/routeros_version.py check
python3 mikrotik/tests/routeros_version.py check --channel long-term
python3 mikrotik/tests/routeros_version.py check --version 7.25.3
```

The `RouterOS version check` GitHub Actions workflow checks the official
stable feed every six hours (01:19, 07:19, 13:19 and 19:19 UTC) and can also
be started manually. Scheduled workflows run from `master`, but both scheduled
and manually requested bumps use `dev` as their baseline. Manual check-only
runs validate the selected ref. Normal bump runs only boot CHR for a newer
release with no version-bump PR (open, merged or closed), no pushed
`deps/routeros-VERSION` branch and no recorded failure issue; ordinary polls do
not start an unnecessary VM. A bump PR that a
maintainer closed without merging therefore stays declined, and the watcher
cannot regenerate it, not even from a manual `workflow_dispatch` with `version`
set, because the existing-PR check skips it. To bring that version back, reopen
the PR (restore its branch first if it was deleted) and rebase or merge `dev`
into it, since it is still based on the old `dev`; or let the next release
supersede it. The next release has a new branch name and is picked up
normally.

The workflow does not open the pull request. A passing candidate is pushed as
`deps/routeros-VERSION` and the run ends green: its step summary and a notice
annotation carry a compare link
(`https://github.com/<owner>/<repo>/compare/dev...deps/routeros-VERSION?expand=1`),
and a person opens the pull request from it. This is deliberate: a pull
request opened with the workflow's `GITHUB_TOKEN` starts no checks, and the
repository setting *Allow GitHub Actions to create and approve pull requests*
can stay off, which is how `release-prepare.yml` works too. The dispatch job
still starts CI, Security and CHR on the branch, but a `workflow_dispatch` run
does not satisfy a required status check, so the pull request's own checks must
pass before it is merged. Until a person opens the pull request, later polls
find the pushed branch and skip the version instead of re-testing and
re-pushing it every six hours, and each of them repeats the notice with the
link. To retest a version whose branch has no pull request, delete the branch.

An incompatible candidate (exit `1` from the
[comparison](#comparing-a-candidate-with-the-pin)) opens a
`RouterOS VERSION CHR compatibility failure` issue with the workflow link and
the comparison summary, labelled `routeros-candidate-failure`. An inconclusive
run that a rerun may clear (`retryable` in `comparison.json`, or no
`comparison.json` at all) files nothing and the next poll tries again. Any other
inconclusive run opens a `RouterOS VERSION CHR comparison inconclusive` issue
with the same label, which is not a compatibility verdict. Only an open issue
with that label and one of those titles, filed by the Actions bot, stops the
retries, so an issue anyone else opens with the same title does not suppress the
bump. Close that issue to allow another scheduled attempt, or run `check_only`
manually to retest without changing files. CHR success is a script/API compatibility result, **not**
a hardware-safe-upgrade verdict for any specific router.

When the workflow finds a newer stable release it compares that candidate with
the pin in Docker first. Only a compatible candidate is
written to `routeros-version.env`, propagated through the documentation, and
proposed in a `deps/routeros-VERSION` pull request. `check_only` runs the same
comparison without creating a branch or pull request. The canonical pin follows the
stable channel; select both `long-term` and `check_only` to compatibility-test a
long-term release without replacing that pin. The workflow rejects a long-term
run that is not check-only instead of silently treating an older release as the
current target.

## Comparing a candidate with the pin

`compare.sh` runs the suite on the pinned version and then on a candidate, each
on its own disposable VM, compares the two by test name, and then checks an
upgrade. The version check workflow calls it, and it runs the same way locally:

```bash
version=<candidate version>
digest="$(python3 mikrotik/tests/routeros_version.py record-hash --version "$version" --print)"
./mikrotik/tests/compare.sh --version "$version" --sha256 "$digest" --output "$(mktemp -d)"
```

It needs Docker with compose v2, git and python3, and a `--output` directory
that is new or empty. `--skip-upgrade` leaves out the upgrade check. A candidate
with the pinned version but another digest is refused.

| Exit | Verdict | Meaning |
| --- | --- | --- |
| `0` | `compatible` | Green baseline, no blocking difference, upgrade passed or not applicable |
| `1` | `regression` | A test fails on the candidate and not on the baseline, even over a red baseline; or, with a completed baseline run, the upgrade lost or changed configuration or ended on the wrong version |
| `1` | `behavior-change` | A known xfail now passes, another outcome differs, or every test the baseline fails passes on a green candidate |
| `2` | `inconclusive` | Evidence is missing or unusable, the runs are not comparable, the baseline is not green, a passing test is now skipped, or the environment failed |
| `3` | | Usage error |

An xfail on both sides is a known limitation, not a regression. A change to or
from `skipped` is listed and is not a behavior change, because the skips in this
suite depend on what the runner reaches and what MikroTik publishes. A test that
passed and is now skipped is lost coverage, so the result is inconclusive. The
exception is the skip for a development channel that offers nothing newer than
the candidate (`skipCategory` `no-newer-release`), which does not block.

The output directory holds these JSON files, which the workflow uploads as the
`chr-comparison-*` artifact and keeps for 90 days. The logs beside them stay on
the runner. No failure message, traceback or log line is copied into them.

| File | Fields |
| --- | --- |
| `baseline.json`, `candidate.json` | `version`, `archiveSha256`, `testedCommit`, `testedTreeDirty`, `testerImageId`, `environment` (accelerator, OS, kernel, Docker, Python, pytest, GitHub run), `startedAt`, `finishedAt`, `state`, `failurePhase` (`build`, `boot`, `api`, `tests`), `reason`, `suiteExitCode`, `tests` (`id`, `outcome`, `durationSeconds`, and `skipCategory` when skipped) |
| `upgrade.json` | `state` (`passed`, `failed`, `environment-failure`, `not-applicable`), `fromVersion`, `toVersion`, `packageSha256`, `phase`, `reason`, `lost`, `changed` |
| `comparison.json` | `verdict`, `exitCode`, `retryable`, `reasons`, `newFailures`, `newPasses`, `unexpectedPasses`, `otherChanges`, `stillFailing`, `knownXfails`, both sides' version, digest and state, `upgrade`, `reproduce` |

`comparison.md` is the same result for people, with a command that reruns the
differing tests on the candidate.

`retryable` is true only for an inconclusive result whose every cause may clear
on a plain rerun: a suite that failed at build or preflight, a candidate package
that did not download, or missing evidence.

### The upgrade check

On a third, fresh baseline VM, `upgrade_check.py` sets an identity, a bridge
with no ports, an address-list entry, a disabled firewall rule, a static DNS
entry, a script and a disabled scheduler. The tester downloads nothing itself:
the host fetches `routeros-<version>.npk`, the tester serves it, and the CHR
pulls it with `/tool fetch`. After a reboot the CHR must report the candidate
version with every seeded item unchanged. A menu the router refuses to print
counts as a lost item. A package that does not arrive, a dropped API connection
while reading back, and a CHR container that stopped are environment failures. A
CHR that does not come back, or comes back on another version, has failed. A
candidate that is not newer than the pin is `not-applicable`.

The check covers only what it seeds. It is not evidence about another
configuration or about hardware.

### Safety limits

- The only target is the compose service `chr`. There is no host option, and
  the [lab guard](#run) runs before the first write.
- Nothing connects to a physical router, and nothing installs firmware anywhere
  but in the disposable VM.
- MikroTik publishes no checksum for the package. TLS, a complete transfer, a
  size floor and the npk magic bytes are what is checked, and `packageSha256`
  records what was installed.

## License

CHR is a MikroTik product; downloads happen at build time directly from
MikroTik. Use per [CHR licensing](https://help.mikrotik.com/docs/display/ROS/Cloud+Hosted+Router).

## See also

- [`../README.md`](../README.md) — RouterOS runbook, policies, and scheduler hints.
- [`../../macos-initial-setup/README.md`](../../macos-initial-setup/README.md#development-docker-checks) — **macOS** setup scripts: Docker-based `bash`/`shellcheck` checks (separate from this CHR test stack).
- [Repository root `README.md`](../../README.md#testing) — overview of both Docker test paths.

## Credits

The QEMU‑in‑Docker pattern (Alpine + official VDI → qcow2 + user networking)
follows [tikoci/restraml](https://github.com/tikoci/restraml).

### Release evidence for Orbit

A successful scheduled stable candidate writes `evidence/<version>.json` in its bump PR.
The file contains only test counts, CHR architecture, the tested source commit, workflow run
and attempt, UTC timestamp and the archive digest observed by the candidate run. The digest
is a reproducibility pin, not a separately authenticated vendor signature. The file becomes
trusted input for Orbit only after review and merge to dev and verification of the successful
upstream workflow. It is not a physical-device compatibility certificate.
