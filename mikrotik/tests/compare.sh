#!/usr/bin/env bash
# Compare a candidate RouterOS CHR with the pinned baseline, then check the upgrade.
set -euo pipefail

usage() {
  cat <<'EOF'
compare.sh - compare a candidate RouterOS CHR with the pinned one

Usage:
  compare.sh --version V --sha256 D --output DIR [--skip-upgrade]

Runs the CHR suite on the version pinned in routeros-version.env and then on
the candidate, each on its own disposable VM, compares the two by test name,
and upgrades a third, fresh baseline VM to the candidate package to check that
its configuration survives. Needs Docker with compose v2, git and python3.
It only ever talks to the lab VM it starts.

Options:
  --version V      candidate RouterOS version
  --sha256 D       SHA-256 of the candidate's chr-V.vdi.zip
  --output DIR     empty or new directory for the JSON evidence and logs
  --skip-upgrade   leave out the upgrade check (not for CI)
  -h, --help       show this help

Writes baseline.json, candidate.json, upgrade.json, comparison.json,
comparison.md and one log per run into DIR.

Exit codes: 0 compatible, 1 regression, behavior change or failed upgrade,
2 inconclusive or wrong environment, 3 usage.
EOF
}

require_value() {
  local option="$1"
  local value="${2:-}"
  if [[ -z "$value" || "$value" == --* ]]; then
    printf "%s requires a value\n" "$option" >&2
    exit 3
  fi
}

VERSION=""
DIGEST=""
OUTPUT=""
SKIP_UPGRADE=0

while (( $# > 0 )); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --version) require_value "$1" "${2:-}"; VERSION="$2"; shift 2 ;;
    --version=*) VERSION="${1#*=}"; require_value --version "$VERSION"; shift ;;
    --sha256) require_value "$1" "${2:-}"; DIGEST="$2"; shift 2 ;;
    --sha256=*) DIGEST="${1#*=}"; require_value --sha256 "$DIGEST"; shift ;;
    --output) require_value "$1" "${2:-}"; OUTPUT="$2"; shift 2 ;;
    --output=*) OUTPUT="${1#*=}"; require_value --output "$OUTPUT"; shift ;;
    --skip-upgrade) SKIP_UPGRADE=1; shift ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; usage >&2; exit 3 ;;
  esac
done

if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]]; then
  echo "--version must be a RouterOS version" >&2
  exit 3
fi
if [[ ! "$DIGEST" =~ ^[0-9a-f]{64}$ ]]; then
  echo "--sha256 must be a SHA-256 digest" >&2
  exit 3
fi
# A colon would split the compose volume argument.
if [[ -z "$OUTPUT" || "$OUTPUT" == *:* ]]; then
  echo "--output must name a directory without ':' in it" >&2
  exit 3
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/../.." && pwd)"

# Exit 1 means "the candidate is incompatible". Anything that stops this script
# early is not that, so it is reported as 2.
FINISHED=0
# Not conditional on the status: Bash 3.2 can report 0 here after a set -u error.
# shellcheck disable=SC2317  # reached through the trap
on_exit() {
  local rc=$?
  if (( FINISHED == 0 )); then
    rc=2
  fi
  exit "$rc"
}
trap on_exit EXIT

for tool in docker git python3; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "$tool is required" >&2
    exit 2
  fi
done

PINNED_VERSION="$(sed -n 's/^ROUTEROS_VERSION=//p' "$HERE/routeros-version.env")"
PINNED_DIGEST="$(sed -n 's/^ROUTEROS_SHA256=//p' "$HERE/routeros-version.env")"
if [[ ! "$PINNED_VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ || ! "$PINNED_DIGEST" =~ ^[0-9a-f]{64}$ ]]; then
  echo "routeros-version.env has no usable baseline version and digest" >&2
  exit 2
fi
if [[ "$VERSION" == "$PINNED_VERSION" && "$DIGEST" != "$PINNED_DIGEST" ]]; then
  echo "the archive for $VERSION differs from the digest recorded for the pin" >&2
  exit 2
fi

# Leftovers from an earlier run must never be read as evidence for this one.
if [[ -e "$OUTPUT" ]] && { [[ ! -d "$OUTPUT" ]] || [[ -n "$(ls -A "$OUTPUT")" ]]; }; then
  echo "--output must be a new or empty directory: $OUTPUT" >&2
  exit 2
fi
mkdir -p "$OUTPUT"
OUTPUT="$(cd "$OUTPUT" && pwd)"

COMMIT="$(git -C "$REPO_ROOT" rev-parse HEAD)"
DIRTY=()
if [[ -n "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=no)" ]]; then
  DIRTY=(--tree-dirty)
fi

# Every run gets a fresh VM, so a kept one must not carry over. Attestations
# carry a build time, which would give the same tester a new image id per run.
export KEEP_CHR=0 PYTHONDONTWRITEBYTECODE=1 BUILDX_NO_DEFAULT_ATTESTATIONS=1
unset CHR_JUNIT_DIR CHR_UPGRADE_DIR

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

run_suite() {
  local role="$1" version="$2" digest="$3"
  local dir="$OUTPUT/work/$role" log="$OUTPUT/$role.log"
  mkdir -p "$dir"
  echo "=== $role: RouterOS $version ==="
  now > "$dir/started-at"
  # A failing suite is a result to record, not a reason to stop here.
  if ROUTEROS_VERSION="$version" EXPECT_ROUTEROS_VERSION="$version" \
      ROUTEROS_SHA256="$digest" CHR_JUNIT_DIR="$dir" \
      "$REPO_ROOT/run-tests.sh" --summary-file "$dir/status.json" mikrotik -- \
      -v --junitxml=/reports/tests.xml 2>&1 | tee "$log"; then
    # A pass must also be usable as release evidence.
    GITHUB_RUN_ID="${GITHUB_RUN_ID:-0}" GITHUB_RUN_ATTEMPT="${GITHUB_RUN_ATTEMPT:-0}" \
      python3 "$HERE/release_evidence.py" --validate-only "$version" "$digest" "$log" "$COMMIT" \
      || : > "$dir/log-invalid"
  fi
  now > "$dir/finished-at"
  python3 "$HERE/chr_comparison.py" record --role "$role" --version "$version" \
    --sha256 "$digest" --commit "$COMMIT" ${DIRTY[@]+"${DIRTY[@]}"} \
    --reports "$dir" --output-dir "$OUTPUT"
}

upgrade_not_run() {
  local state="$1" phase="$2" reason="$3"
  python3 "$HERE/chr_comparison.py" upgrade-state --state "$state" \
    --from-version "$PINNED_VERSION" --to-version "$VERSION" \
    --phase "$phase" --reason "$reason" --output "$OUTPUT/upgrade.json"
}

run_upgrade() {
  local dir="$OUTPUT/work/upgrade" newer phase
  local package="routeros-$VERSION.npk"
  newer="$(python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
from routeros_version import version_key
print(int(version_key(sys.argv[2]) > version_key(sys.argv[3])))
' "$HERE" "$VERSION" "$PINNED_VERSION")"
  if [[ "$newer" != 1 ]]; then
    upgrade_not_run not-applicable select "the candidate is not newer than the pin"
    return 0
  fi
  mkdir -p "$dir/package" "$dir/reports"
  echo "=== upgrade: RouterOS $PINNED_VERSION to $VERSION ==="
  if ! python3 "$HERE/routeros_version.py" fetch-package \
      --version "$VERSION" --output "$dir/package/$package" >/dev/null; then
    upgrade_not_run environment-failure download "the candidate package could not be downloaded"
    return 0
  fi
  # A nonzero exit is read from upgrade.json below, not from the status.
  ROUTEROS_VERSION="$PINNED_VERSION" EXPECT_ROUTEROS_VERSION="$PINNED_VERSION" \
    ROUTEROS_SHA256="$PINNED_DIGEST" CHR_JUNIT_DIR="$dir/reports" \
    CHR_UPGRADE_DIR="$dir/package" \
    "$HERE/run.sh" --package "/packages/$package" --to-version "$VERSION" \
    --output /reports/upgrade.json 2>&1 | tee "$OUTPUT/upgrade.log" || true
  if [[ -f "$dir/reports/chr-stopped" ]]; then
    upgrade_not_run environment-failure chr-stopped \
      "the CHR container stopped during the upgrade check"
    return 0
  fi
  if [[ -f "$dir/reports/upgrade.json" ]]; then
    cp "$dir/reports/upgrade.json" "$OUTPUT/upgrade.json"
    return 0
  fi
  phase="$(cat "$dir/reports/phase" 2>/dev/null || true)"
  case "$phase" in
    build|boot) ;;
    *) phase=tester ;;
  esac
  upgrade_not_run environment-failure "$phase" "the upgrade check did not run"
}

# The candidate still runs after a failing baseline: its result is evidence,
# although the verdict cannot be "compatible".
run_suite baseline "$PINNED_VERSION" "$PINNED_DIGEST"
run_suite candidate "$VERSION" "$DIGEST"

records=("$OUTPUT/baseline.json" "$OUTPUT/candidate.json")
if (( SKIP_UPGRADE == 0 )); then
  run_upgrade
  records+=("$OUTPUT/upgrade.json")
fi

rc=0
python3 "$HERE/chr_comparison.py" compare "${records[@]}" \
  --output "$OUTPUT/comparison.json" > "$OUTPUT/comparison.md" || rc=$?
cat "$OUTPUT/comparison.md"
if (( rc > 1 )); then
  rc=2
elif [[ ! -f "$OUTPUT/comparison.json" ]]; then
  rc=2
fi
FINISHED=1
exit "$rc"
