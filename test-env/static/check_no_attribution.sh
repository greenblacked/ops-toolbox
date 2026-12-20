#!/usr/bin/env bash
# Refuse tool attribution in the files the repository tracks: code, comments,
# documentation, changelog fragments and CHANGELOG.md, which the release notes
# are built from. Commit messages, descriptions and titles have their own
# checks (commit-trailers.yml, strip-attribution.yml, check_branch_name.sh);
# this is the one for what lands in the tree.
#
# What counts is a shape, never a bare product name: this repository names such
# tools on purpose where a script clears their caches or an ignore file lists
# their directories. The four shapes (a footer line, a co-author trailer line,
# an identity or session address, a "written by ..." phrase) are defined once in
# .github/scripts/attribution-patterns.sh, which every check of this kind reads.
#
# Every tracked text file is read with git grep, which skips binary files.
# A footer or trailer line counts in a source comment too: one comment marker
# (#, //, /*, ;, %, --, <!--, rem or ') may stand before it.
# A hit is printed as path:line: rule, never with the line's text.
#
# Allowlist: the paths below hold the shapes on purpose, as test fixtures. It is
# exact paths, never a directory or a pattern, so a new file is never excused.
#
# Usage:
#   check_no_attribution.sh [--root DIR]
#   check_no_attribution.sh -h | --help
#
# --root DIR  the git working tree to read (default: the repository this script
#             is in). It has to be a git working tree: the files read are the
#             ones it tracks.
#
# Exit codes: 0 clean, 1 hits, 3 bad arguments (or a tree that cannot be read).
#
# No -e: a grep that finds nothing exits 1, which is the answer, not a failure.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
PATTERNS="$HERE/../../.github/scripts/attribution-patterns.sh"

# Exact paths, relative to the root. Each holds attribution shapes as data.
ALLOWLIST=(
  test-env/static/test_strip_attribution.sh
  test-env/static/test_no_attribution.sh
)

usage() {
  cat <<EOF
check_no_attribution.sh - refuse tool attribution in the tracked files

Usage:
  $(basename "$0") [--root DIR]

Reads every tracked text file for four shapes: a footer line, a co-author
trailer line, a tool's address (no-reply identity, hosted session) and a
"written by ..." phrase naming a tool or AI. A bare product name is not a hit.
Prints path:line: rule for each hit.

Options:
      --root DIR   the git working tree to read (default: this repository)
  -h, --help       show this help

Exit codes: 0 clean, 1 hits, 3 bad arguments
EOF
}

root=""
while (( $# > 0 )); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --root)
      if [[ -z "${2:-}" || "$2" == --* ]]; then
        printf '%s requires a value\n' "$1" >&2; exit 3
      fi
      root="$2"; shift ;;
    --root=*)
      root="${1#*=}"
      if [[ -z "$root" ]]; then printf -- '--root requires a value\n' >&2; exit 3; fi ;;
    -*) printf 'unknown option: %s\n' "$1" >&2; usage >&2; exit 3 ;;
    *)  printf 'unexpected argument: %s\n' "$1" >&2; usage >&2; exit 3 ;;
  esac
  shift
done
[[ -n "$root" ]] || root="$(cd "$HERE/../.." && pwd)"

if [[ ! -r "$PATTERNS" ]]; then
  printf 'cannot read %s\n' "$PATTERNS" >&2
  exit 3
fi
# shellcheck source=../../.github/scripts/attribution-patterns.sh
. "$PATTERNS"

if ! command -v git >/dev/null 2>&1; then
  printf 'git is required\n' >&2
  exit 3
fi
if [[ ! -d "$root" ]] || ! git -C "$root" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  printf '%s is not a git working tree; the files read are the ones it tracks\n' "$root" >&2
  exit 3
fi

pathspec=(.)
for p in "${ALLOWLIST[@]}"; do pathspec+=(":(exclude)$p"); done

hits=0
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT

# scan RULE REGEX: print one line per hit. git grep exits 0 on a hit, 1 on none
# and above 1 on an error, which must not read as clean. Its output goes to a
# file, not a variable: --null puts a NUL after each path, and a shell
# variable cannot hold one.
scan() {
  local rule="$1" re="$2" rc=0 line file rest lineno key
  git -C "$root" grep --null -I -n -i -E -e "$re" -- "${pathspec[@]}" >"$scratch/out" || rc=$?
  if (( rc > 1 )); then
    printf 'git grep failed (exit %d) for the %s rule\n' "$rc" "$rule" >&2
    exit 3
  fi
  (( rc == 0 )) || return 0
  # With --null and -n, a NUL follows the path and another follows the line
  # number; both become tabs. Only those two are used, so the text of the line,
  # tabs included, never matters.
  while IFS= read -r line; do
    file="${line%%$'\t'*}"
    rest="${line#*$'\t'}"
    lineno="${rest%%$'\t'*}"
    # One report per line: the first rule that names it, so a footer that
    # names a tool is not also reported as a phrase.
    key="$file:$lineno"
    if grep -q -x -F -e "$key" "$scratch/seen" 2>/dev/null; then continue; fi
    printf '%s\n' "$key" >>"$scratch/seen"
    printf '%s: %s\n' "$key" "$rule"
    hits=$((hits + 1))
  done < <(tr '\0' '\t' <"$scratch/out")
}

scan "footer line"            "$ATTR_RE_FOOTER_FILE"
scan "co-author trailer line" "$ATTR_RE_TRAILER_FILE"
scan "tool address"           "$ATTR_RE_LINK"
scan "attribution phrase"     "$ATTR_RE_PHRASE"

if (( hits > 0 )); then
  printf '%d tool attribution hit(s) in tracked files; remove them (see .github/scripts/attribution-patterns.sh for the shapes)\n' "$hits" >&2
  exit 1
fi
printf '[ ok ] no tool attribution in the tracked files\n'
exit 0
