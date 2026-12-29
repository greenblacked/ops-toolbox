#!/usr/bin/env bash
# Run the MikroTik script integration tests against the pinned RouterOS CHR in Docker.
# Host requirement: Docker (with compose v2). No host Python or pip needed.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="$HERE/docker-compose.yml"
VERSION_FILE="$HERE/routeros-version.env"
COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-pretty-useful-mikrotik}"
export COMPOSE_PROJECT_NAME

if [ ! -f "$VERSION_FILE" ]; then
  echo "missing RouterOS version file: $VERSION_FILE" >&2
  exit 1
fi
PINNED_ROUTEROS_VERSION="$(sed -n 's/^ROUTEROS_VERSION=//p' "$VERSION_FILE")"
if [[ ! "$PINNED_ROUTEROS_VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]]; then
  echo "invalid ROUTEROS_VERSION in $VERSION_FILE" >&2
  exit 1
fi
ROUTEROS_VERSION="${ROUTEROS_VERSION:-$PINNED_ROUTEROS_VERSION}"
EXPECT_ROUTEROS_VERSION="${EXPECT_ROUTEROS_VERSION:-$ROUTEROS_VERSION}"

# The CHR archive is checked against a recorded digest at build time. An absent
# digest used to warn and proceed, because introducing the pin should not turn a
# working nightly red before anyone had recorded one. A digest is recorded now,
# and `routeros_version.py bump` hashes the new archive before it moves the
# version, so an empty value no longer means "not yet" — it means the pin was
# lost. That is the supply-chain hole the digest exists to close, so it is fatal.
PINNED_ROUTEROS_SHA256="$(sed -n 's/^ROUTEROS_SHA256=//p' "$VERSION_FILE")"
ROUTEROS_SHA256="${ROUTEROS_SHA256:-$PINNED_ROUTEROS_SHA256}"
if [[ -z "$ROUTEROS_SHA256" ]]; then
  echo "no ROUTEROS_SHA256 recorded in $VERSION_FILE" >&2
  echo "the CHR image boots as a kernel with this repository mounted, so it is" >&2
  echo "not downloaded without integrity checking." >&2
  echo "record it with: $HERE/routeros_version.py record-hash" >&2
  exit 1
fi
if [[ ! "$ROUTEROS_SHA256" =~ ^[0-9a-f]{64}$ ]]; then
  echo "ROUTEROS_SHA256 in $VERSION_FILE is not a SHA-256 digest" >&2
  exit 1
fi

export ROUTEROS_VERSION EXPECT_ROUTEROS_VERSION ROUTEROS_SHA256

# CHR boots under QEMU. With /dev/kvm it takes a minute; without it, TCG
# emulation takes many. The device cannot be declared conditionally in compose
# and naming a missing one is fatal, so it lives in an overlay we add only when
# the host actually has it — Linux CI does, macOS and Docker Desktop do not.
COMPOSE_FILES=(-f "$COMPOSE_FILE")
if [ "${CHR_KVM:-1}" = "1" ] && [ -e /dev/kvm ] && [ -r /dev/kvm ] && [ -w /dev/kvm ]; then
  COMPOSE_FILES+=(-f "$HERE/docker-compose.kvm.yml")
  echo "=== /dev/kvm present — enabling hardware acceleration ==="
fi

cd "$HERE"

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is required" >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "docker compose v2 plugin is required" >&2
  exit 1
fi

# --- Local port pre-flight: fail fast if 8728/2222/8080 are taken on the loopback. ---
port_busy() {
  local p="$1"
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1
  else
    (echo > "/dev/tcp/127.0.0.1/$p") 2>/dev/null
  fi
}
busy=()
for p in 8728 2222 8080; do
  port_busy "$p" && busy+=("$p")
done
if [ ${#busy[@]} -gt 0 ]; then
  echo "Ports already in use on 127.0.0.1: ${busy[*]}" >&2
  echo "Stop the conflicting service or override ports in docker-compose.yml." >&2
  exit 1
fi

trap_cleanup() {
  local exit_code=$?
  if [ "${KEEP_CHR:-0}" != "1" ]; then
    if [ "$exit_code" -ne 0 ]; then
      echo "=== docker compose logs (last 200 lines) ==="
      docker compose "${COMPOSE_FILES[@]}" logs --no-color --tail=200 || true
    fi
    echo "=== Stopping stack ==="
    docker compose "${COMPOSE_FILES[@]}" down -v --remove-orphans || true
  else
    echo "KEEP_CHR=1 — leaving the chr container running."
  fi
  exit "$exit_code"
}
trap trap_cleanup EXIT INT TERM

# compare.sh sets CHR_JUNIT_DIR. The phase and accelerator written there let it
# tell a build or boot failure from a test result.
note() {
  if [[ -n "${CHR_JUNIT_DIR:-}" ]]; then
    printf '%s\n' "$2" > "$CHR_JUNIT_DIR/$1"
  fi
}
accelerator=tcg
for f in "${COMPOSE_FILES[@]}"; do
  [[ "$f" == "$HERE/docker-compose.kvm.yml" ]] && accelerator=kvm
done
note accelerator "$accelerator"

echo "=== Building images (downloads CHR $ROUTEROS_VERSION on first build) ==="
note phase build
docker compose "${COMPOSE_FILES[@]}" build

echo "=== Starting CHR (waiting for healthy state)… ==="
# --wait blocks until all started services are healthy or it times out.
note phase boot
docker compose "${COMPOSE_FILES[@]}" up -d --wait --wait-timeout 1800 chr

# Only the tester gets a writable report directory. /repo stays read-only.
report_mount=()
if [[ -n "${CHR_JUNIT_DIR:-}" ]]; then
  report_mount=(--volume "$CHR_JUNIT_DIR:/reports")
fi
note phase tests
# ${arr[@]+...} because Bash 3.2, /bin/bash on macOS, treats an empty array as
# unset under -u.
if [[ -n "${CHR_UPGRADE_DIR:-}" ]]; then
  echo "=== Running the upgrade check (in tester container) ==="
  rc=0
  docker compose "${COMPOSE_FILES[@]}" run --rm ${report_mount[@]+"${report_mount[@]}"} \
    --volume "$CHR_UPGRADE_DIR:/packages:ro" --entrypoint python tester \
    /repo/mikrotik/tests/upgrade_check.py "$@" || rc=$?
  # A CHR container that died under the check says nothing about the upgrade.
  # Look before the trap tears the stack down.
  if (( rc != 0 )) &&
    running="$(docker compose "${COMPOSE_FILES[@]}" ps --status running --quiet chr)" &&
    [[ -z "$running" ]]; then
    note chr-stopped yes
  fi
  exit "$rc"
else
  echo "=== Running pytest (in tester container) ==="
  docker compose "${COMPOSE_FILES[@]}" run --rm ${report_mount[@]+"${report_mount[@]}"} tester "$@"
fi
