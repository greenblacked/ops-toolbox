#!/usr/bin/env bash
# check_branch_name.sh, and the places that have to agree with it.
#
# What is asserted: the names it accepts and refuses (a tool name as a word
# anywhere in a branch name included), the title rules (the chore type, and tool
# attribution by shape, never by a product name), the CLI contract; that every branch type is a pull_request target in each workflow
# that filters on target branches (a stacked pull request onto a type missing
# from a filter runs no checks and merges green); and that the branch names the
# bot workflows build for themselves pass the same check their pull requests
# will meet in CI.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "$HERE/../.." && pwd)}"
CHECK="$HERE/check_branch_name.sh"

failures=0
checks=0
ok()  { printf '[ ok ] %s\n' "$*"; checks=$((checks + 1)); }
err() { printf '[fail] %s\n' "$*" >&2; failures=$((failures + 1)); checks=$((checks + 1)); }

# expect WANT_RC NAME -- ARGS...
expect() {
  local want="$1" name="$2"; shift 3
  "$CHECK" "$@" >/dev/null 2>&1
  local rc=$?
  if [[ "$rc" -eq "$want" ]]; then ok "$name (exit $rc)"; else err "$name: exit $rc, want $want"; fi
}

if [[ ! -x "$CHECK" ]]; then
  err "$CHECK is missing or not executable"
  exit 1
fi

# --- accepted --------------------------------------------------------------
for b in feat/release-workflow fix/routeros-record-hash-hardening docs/readme \
         ci/branch-naming test/suite-floors perf/faster-scan refactor/split-parser \
         deps/routeros-7.24.6 release/1.0.0 release/10.20.30 \
         feat/macos/stay-fresh dependabot/docker/test-env/go/docker/docker-052b39166c \
         refs/heads/fix/x; do
  expect 0 "accepts $b" -- "$b"
done

# --- refused ---------------------------------------------------------------
for b in chore/routeros-7.24.6 chore/release-1.0.0 claude/pr-review-feedback-j9q5qi \
         ai/x copilot/x feature/old-prefix wip/x master readme-fix \
         fix/Upper-Case fix/space\ here fix/ fix//double release/1.0 release/v1.0.0 \
         release/1.0.0-rc.1; do
  expect 1 "refuses '$b'" -- "$b"
done

out="$("$CHECK" chore/x 2>&1)"
if [[ "$out" == *"deps/"* && "$out" == *"release/"* ]]; then
  ok "the chore/ refusal names what to use instead"
else
  err "the chore/ refusal does not name deps/ and release/: $out"
fi
out="$("$CHECK" claude/x 2>&1)"
if [[ "$out" == *"named after a tool"* ]]; then
  ok "a tool prefix gets its own message"
else
  err "tool prefix message: $out"
fi

# --- titles ----------------------------------------------------------------
expect 0 "a deps title passes"               -- --title "deps(mikrotik): test against RouterOS 7.24.6" deps/routeros-7.24.6
expect 0 "a free-form title passes"          -- --title "Four doctors and a lint suite" feat/x
expect 0 "a title mentioning chores passes"  -- --title "fix(wsl): the chores it automates" fix/x
expect 1 "a chore: title is refused"         -- --title "chore: bump golang" deps/golang
expect 1 "a chore(scope): title is refused"  -- --title "chore(mikrotik): test against RouterOS 7.24.6" deps/routeros-7.24.6
expect 1 "a Chore! title is refused"         -- --title "Chore!: breaking" fix/x
expect 1 "a good branch with a chore title fails" -- --title=chore:\ x fix/x

# --- tool names in a branch name ---------------------------------------------
# A tool name is refused as a whole word anywhere in the name (words are what is
# between '/', '.', '_' and '-'), with a message of its own. "ai" and "bot" are
# refused only as the first segment. "cursor" is not a bare tool name. A name
# that only contains one inside a longer word is fine, and so is a Dependabot
# branch, which is not ours to name.
for b in feat/claude-cleanup fix/x-codex feat/copilot fix/a.openai.b feat/gemini_x \
         feat/anthropic-sdk fix/chatgpt feat/macos/codex/x test/x-Claude; do
  expect 1 "refuses '$b'" -- "$b"
done
for b in feat/stay-fresh-ai-caches fix/bot-retry feat/ai-docs fix/cursor-position \
         feat/exclaude fix/codexes feat/macos/stay-fresh-caches \
         dependabot/pip/openai-1.2.3; do
  expect 0 "accepts $b" -- "$b"
done
out="$("$CHECK" feat/claude-cleanup 2>&1)"
if [[ "$out" == *"has the tool name 'claude' in it"* && "$out" != *"named after a tool"* ]]; then
  ok "a tool name inside a branch name gets its own message"
else
  err "tool token message: $out"
fi

# --- tool attribution in a title -----------------------------------------------
# The shapes are built from pieces, so this file does not hold them whole.
tool="Cla""ude"
gen="Gener""ated"
created="Crea""ted"
robot="$(printf '\xf0\x9f\xa4\x96')"
expect 0 "the stay_fresh title passes"           -- --title "feat(stay_fresh): clear Codex caches" feat/stay-fresh-caches
expect 1 "a footer as a title is refused"        -- --title "$gen with $tool Code" fix/x
expect 1 "a footer with a link is refused"       -- --title "$gen by [Some Tool](https://example.com/t)" fix/x
expect 1 "a phrase naming a tool is refused"     -- --title "fix: written by $tool" fix/x
expect 1 "a phrase naming AI is refused"         -- --title "docs: ${created} with an AI" fix/x
expect 1 "a tool's session address is refused"   -- --title "fix: see https://$tool.ai/code/session_01AbCdEfGh" fix/x
expect 1 "a robot emoji is refused"              -- --title "fix: tidy the loop $robot" fix/x
expect 1 "a [Tool] tag is refused"               -- --title "[$tool] fix the loop" fix/x
expect 1 "a (tool) tag is refused"               -- --title "(codex) fix the loop" fix/x
expect 1 "a Tool: tag is refused"                -- --title "Copilot: fix the loop" fix/x
expect 1 "an AI: tag is refused"                 -- --title "AI: fix the loop" fix/x
expect 1 "a bot: tag is refused"                 -- --title "bot: fix the loop" fix/x
expect 1 "a tag with a leading blank is refused" -- --title "  [ codex ] fix the loop" fix/x
expect 1 "a two-word [Tool Code] tag is refused"  -- --title "[$tool Code] fix the loop" fix/x
expect 1 "a two-word Tool Code: tag is refused"   -- --title "$tool Code: fix the loop" fix/x
expect 1 "a two-word (tool agent) tag is refused" -- --title "(codex agent) fix the loop" fix/x
expect 0 "a tool integration: title passes"       -- --title "Copilot integration: document the settings" fix/x
expect 0 "a tool name later in a title passes"   -- --title "fix(macos): CLAUDE_CACHE_NAMES lists Claude and ChatGPT caches" fix/x
expect 0 "ai mentioned later in a title passes"  -- --title "fix: ai caches are cleared" fix/x
expect 0 "the word cursor in a title passes"     -- --title "fix(tui): restore the cursor position" fix/x
expect 0 "the documentation form of a footer passes" -- --title "docs: the footer reads $gen by [Name](link)" fix/x
expect 0 "a title with a bot word inside passes" -- --title "ci: the bot workflow opens no pull request" ci/x
out="$("$CHECK" --title "[$tool] x" fix/x 2>&1)"
if [[ "$out" == *"opens with a tool tag"* ]]; then ok "a tool tag in a title gets its own message"; else err "tool tag message: $out"; fi

# Without the shapes the check cannot say anything is clean, so it must not pass.
lone="$(mktemp -d)"
mkdir -p "$lone/test-env/static"
cp "$CHECK" "$lone/test-env/static/check_branch_name.sh"
"$lone/test-env/static/check_branch_name.sh" fix/x >/dev/null 2>&1
rc=$?
rm -rf "$lone"
if [[ "$rc" -eq 3 ]]; then ok "a missing attribution-patterns.sh exits 3, not 0"; else err "missing patterns: exit $rc, want 3"; fi

# --- CLI contract ----------------------------------------------------------
expect 0 "--help exits 0"            -- --help
expect 3 "an unknown flag exits 3"   -- --definitely-not-a-flag
expect 3 "no BRANCH exits 3"         --
expect 3 "--title without a value"   -- --title
expect 3 "two branches exit 3"       -- fix/a fix/b
types="$("$CHECK" --list-types)"
if [[ -n "$types" && "$types" != *chore* ]]; then
  ok "--list-types prints the types, without chore"
else
  err "--list-types: '$types'"
fi

# --- workflow target filters ---------------------------------------------------
# Every type must be a pull_request target wherever targets are filtered, and
# chore/ must be gone from all of them.
for wf in ci.yml chr.yml security.yml; do
  f="$REPO_ROOT/.github/workflows/$wf"
  # The pull_request block's branches list: from "pull_request:" to the next
  # top-level-under-on key, quoted patterns only.
  targets="$(awk '
    /^  pull_request:/ { s = 1; next }
    s && /^  [a-z_]+:/  { exit }
    s && /^      - / { gsub(/[ \x27"-]/, ""); print }
  ' "$f")"
  if [[ -z "$targets" ]]; then
    err "$wf: found no pull_request branch filter to check"
    continue
  fi
  missing=""
  for t in $types; do
    grep -qx "$t/\*\*" <<< "$targets" || missing="$missing $t/"
  done
  if [[ -n "$missing" ]]; then
    err "$wf: pull_request targets miss:$missing"
  else
    ok "$wf: every branch type is a pull_request target"
  fi
  if grep -q '^chore/' <<< "$targets"; then
    err "$wf: still targets chore/**"
  else
    ok "$wf: no chore/ target"
  fi
done

# --- long-lived branch pull requests -----------------------------------------
# dev -> master and master -> dev carry bare branch names, so branch-name.yml
# skips the check for exactly those two base/head pairs. check_branch_name.sh
# must keep refusing the bare names (see "refused" above), so the exemption
# lives in the workflow; pin it there, including the same-repository guard
# that keeps a fork branch named dev or master checked.
bn="$REPO_ROOT/.github/workflows/branch-name.yml"
if grep -qF "github.base_ref == 'master' && github.head_ref == 'dev'" "$bn" \
   && grep -qF "github.base_ref == 'dev' && github.head_ref == 'master'" "$bn"; then
  ok "branch-name.yml exempts dev -> master and master -> dev"
else
  err "branch-name.yml does not exempt the dev <-> master pull requests"
fi
if grep -qF "github.event.pull_request.head.repo.full_name == github.repository" "$bn"; then
  ok "branch-name.yml exempts only same-repository pull requests"
else
  err "branch-name.yml does not restrict the exemption to this repository"
fi
if [[ "$(grep -cF "github.head_ref == " "$bn")" == 2 ]]; then
  ok "branch-name.yml exempts no other head branch"
else
  err "branch-name.yml has more or fewer head_ref exemptions than the two pairs"
fi

# --- branch names the bots build -------------------------------------------
# Each assignment is rendered with a sample version and run through the same
# check the pull request meets in CI.
render() { # FILE VAR SAMPLE
  grep -E '^ *branch="[^"]*"$' "$REPO_ROOT/.github/workflows/$1" \
    | head -n 1 | sed -E 's/^ *branch="(.*)"$/\1/' \
    | sed -e "s/\${$2}/$3/" -e "s/\$$2/$3/"
}
for spec in "routeros-version.yml TARGET_VERSION 7.24.6" "release-prepare.yml VERSION 1.0.0"; do
  read -r wf_file var sample <<< "$spec"
  set -- "$wf_file" "$var" "$sample"
  name="$(render "$1" "$2" "$3")"
  if [[ -z "$name" ]]; then
    err "$1: found no branch=\"...\" assignment to check"
  elif "$CHECK" "$name" >/dev/null 2>&1; then
    ok "$1 builds a conforming branch ($name)"
  else
    err "$1 builds '$name', which check_branch_name.sh refuses"
  fi
done
# The titles those workflows give their pull requests and commits.
for wf in routeros-version.yml release-prepare.yml release.yml; do
  if grep -nE -- '(--title|git commit -m) "chore' "$REPO_ROOT/.github/workflows/$wf" >/dev/null; then
    err "$wf still writes a chore title or commit subject"
  else
    ok "$wf writes no chore title or commit subject"
  fi
done
if grep -nE '^ *prefix: *chore' "$REPO_ROOT/.github/dependabot.yml" >/dev/null; then
  err ".github/dependabot.yml still gives Dependabot a chore commit prefix"
else
  ok ".github/dependabot.yml gives Dependabot no chore commit prefix"
fi

printf '\n'
if (( failures > 0 )); then
  printf '=== %s of %s branch-name check(s) failed ===\n' "$failures" "$checks" >&2
  exit 1
fi
printf '=== all %s branch-name checks passed ===\n' "$checks"
