#!/usr/bin/env bash
# check_no_attribution.sh, run against scratch git repositories.
#
# What is asserted: each of the four shapes (a footer line, a co-author trailer
# line, a tool's address, a "written by ..." phrase) is caught in a tracked file
# and reported as path:line: rule without the line's text; and what the repository
# says on purpose is not: a bare product name, the words of a trailer inside a
# sentence, the documentation form of a footer, a constant named after a tool's
# cache, an ignore entry, a word that only starts like a tool. A binary file, an
# untracked file and an allowlisted path are not read. The CLI contract (--help
# exits 0, a bad flag or a directory that is not a repository exits 3).
#
# Every shape is built from pieces below, so this file never holds one whole and
# the repository scan has nothing to excuse here beyond the exact path in its
# allowlist.
#
# Needs git. No network. Bash 3.2 is the floor, as for the other suites here.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "$HERE/../.." && pwd)}"
CHECK="$HERE/check_no_attribution.sh"

failures=0
checks=0
ok()  { printf '[ ok ] %s\n' "$*"; checks=$((checks + 1)); }
err() { printf '[fail] %s\n' "$*" >&2; failures=$((failures + 1)); checks=$((checks + 1)); }

if [[ ! -x "$CHECK" ]]; then
  err "$CHECK is missing or not executable"
  exit 1
fi
if ! command -v git >/dev/null 2>&1; then
  printf 'git is required\n' >&2
  exit 1
fi

# A scratch repository must not read the developer's git configuration, and git
# must not be aimed at another repository by the shell that started this.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_CONFIG GIT_CONFIG_SYSTEM
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT

# The pieces. Nothing below is a shape until it is joined.
tool="Cla""ude"
tool2="Co""dex"
gen="Gener""ated"
coauth="Co-auth""ored-by"
robot="$(printf '\xf0\x9f\xa4\x96')"

# mkrepo: print the path of a new repository. A subshell runs it, so the name
# comes from mktemp, not from a counter.
mkrepo() {
  local d
  d="$(mktemp -d "$scratch/r.XXXXXX")"
  git -C "$d" init -q 2>/dev/null
  printf '%s' "$d"
}

# put DIR PATH CONTENT: write a file and track it.
put() {
  mkdir -p "$(dirname "$1/$2")"
  printf '%s\n' "$3" >"$1/$2"
  git -C "$1" add -- "$2"
}

# run DIR: run the check on a repository; sets out and rc.
run() {
  rc=0
  out="$("$CHECK" --root "$1" 2>&1)" || rc=$?
}

# hit NAME CONTENT RULE: a file with CONTENT on its third line is refused, the
# report names path:3 and the rule, and the text itself is not printed.
hit() {
  local name="$1" content="$2" rule="$3" d p=""
  d="$(mkrepo)"
  put "$d" docs/page.md "$(printf 'line one\nline two\n%s\nline four' "$content")"
  run "$d"
  (( rc == 1 )) || p="$p  exit $rc, want 1"$'\n'
  grep -q -F "docs/page.md:3: $rule" <<<"$out" || p="$p  no 'docs/page.md:3: $rule' in: $out"$'\n'
  grep -q -F -e "$content" <<<"$out" && p="$p  the line's text was printed"$'\n'
  if [[ -z "$p" ]]; then ok "caught: $name"; else err "$name"$'\n'"$p"; fi
}

# pass NAME CONTENT: a file with CONTENT is accepted.
pass() {
  local name="$1" content="$2" d p=""
  d="$(mkrepo)"
  put "$d" docs/page.md "$content"
  run "$d"
  (( rc == 0 )) || p="$p  exit $rc, want 0: $out"$'\n'
  if [[ -z "$p" ]]; then ok "passes: $name"; else err "$name"$'\n'"$p"; fi
}

# --- S1: a footer line ---------------------------------------------------------
hit "a footer with a link and a scheme"      "$gen with [Some Tool](https://example.com/tool)" "footer line"
hit "a footer naming a tool"                 "$gen with $tool Code" "footer line"
hit "a footer by a tool, any case"           "$(printf '%s' "$gen" | tr '[:lower:]' '[:upper:]') BY $tool2" "footer line"
hit "a footer led by the robot emoji"        "$robot $gen by [Some Tool](https://example.com/tool)" "footer line"
hit "an italic footer"                       "_${gen} with ${tool}_" "footer line"
hit "a footer in a list or a quote"          "> - $gen with $tool2" "footer line"

# --- S2: a co-author trailer line ----------------------------------------------
hit "a trailer"                              "$coauth: A <a@example.com>" "co-author trailer line"
hit "a trailer in any case, with a space"    "$(printf '%s' "$coauth" | tr '[:upper:]' '[:lower:]') : A" "co-author trailer line"
hit "a trailer in a list item"               "- $coauth: A" "co-author trailer line"
hit "a trailer in a quote with emphasis"     "> **$coauth**: A" "co-author trailer line"

# --- in a source comment -------------------------------------------------------
# A footer or a trailer in a code comment is still one: one comment marker may
# stand before the line.
for lead in '#' '##' '//' '/*' ' *' ';' '--' '<!--' 'REM' "'" '%'; do
  hit "a footer after a '$lead' comment marker"  "$lead $gen by [Some Tool](https://example.com/tool)" "footer line"
  hit "a trailer after a '$lead' comment marker" "$lead $coauth: A <a@example.com>" "co-author trailer line"
done
pass "a comment about the trailer"           "# the $coauth trailer is refused"
pass "a comment with the documentation form" "# $gen by [Name](link)"
pass "a comment naming a tool's cache"       "// clears the $tool renderer cache"

# --- S3: a tool's address ---------------------------------------------------------
hit "a tool's no-reply address"              "<noreply@anthrop""ic.com>" "tool address"
hit "a hosted session link"                  "https://$tool.ai/code/session_01AbCdEfGh" "tool address"
hit "a hosted task link"                     "https://chatg""pt.com/codex/tasks/task_e_0123abcd" "tool address"

# --- S4: a phrase -----------------------------------------------------------------
hit "written by a tool"                      "This script was written by $tool." "attribution phrase"
hit "created with AI"                        "Created with AI." "attribution phrase"
hit "created with an AI"                     "created with an AI assistant" "attribution phrase"
hit "co-authored by a tool"                  "co-authored by $tool2" "attribution phrase"
hit "assisted using a tool, any case"        "ASSISTED USING $tool" "attribution phrase"
hit "generated by a tool, mid-sentence"      "The table is generated by $tool2 on each run." "attribution phrase"

# --- what is not attribution -------------------------------------------------------
pass "a bare product name"                   "The cache cleaner clears $tool, $tool2, ChatGPT and Cursor caches."
pass "a constant named after a cache"        "CLAUDE_CACHE_NAMES=(projects todos statsig)"
pass "an identifier in code"                 "claude_cache_dir=\"\$HOME/.claude/projects\""
pass "an ignore entry"                       ".claude/"
pass "a trailer's words inside a sentence"   "The $coauth: trailer is refused in a commit."
pass "a trailer's words with no colon"       "$coauth trailers are removed from descriptions."
pass "the documentation form of a footer"    "$gen by [Name](link)"
pass "that form with the word with"          "$gen with [Name](link)"
pass "a sentence about footer lines"        "A line that opens with the word $gen and a tool name is refused."
pass "an address with no session"            "See https://$tool.ai/code for the documentation."
pass "a plain no-reply address"              "noreply@github.com"
pass "the word cursor"                       "Move the cursor to the first column."
pass "ordinary phrases with by and with"     "Written by hand. Created by the release job. Generated by the build."
pass "a word that only starts like a tool"   "created with AIX tooling, authored by Gemma"
pass "a changelog line about a cache"        "- The cache cleaner clears the $tool2 cache."
pass "the AI words with no phrase"           "AI tools are not credited in the history."

# --- files that are not read ---------------------------------------------------------
d="$(mkrepo)"
put "$d" docs/clean.md "Nothing here."
printf 'a line\n%s with %s\n\0binary\n' "$gen" "$tool" >"$d/image.bin"
git -C "$d" add -- image.bin
printf '%s with %s\n' "$gen" "$tool" >"$d/untracked.md"
run "$d"
if (( rc == 0 )); then ok "a binary file and an untracked file are not read"; else err "binary or untracked file read (exit $rc): $out"; fi

d="$(mkrepo)"
put "$d" test-env/static/test_strip_attribution.sh "$gen with $tool Code"
put "$d" test-env/static/test_no_attribution.sh "written by $tool"
run "$d"
if (( rc == 0 )); then ok "the two fixture files on the allowlist are not read"; else err "allowlisted fixture read (exit $rc): $out"; fi

d="$(mkrepo)"
put "$d" test-env/static/test_other.sh "$gen with $tool Code"
put "$d" docs/test_strip_attribution.sh "$gen with $tool Code"
run "$d"
if (( rc == 1 )) && grep -q -F 'test-env/static/test_other.sh:1: footer line' <<<"$out" \
   && grep -q -F 'docs/test_strip_attribution.sh:1: footer line' <<<"$out"; then
  ok "the allowlist is exact paths: a neighbour or a same-named file elsewhere is read"
else
  err "allowlist is wider than its paths (exit $rc): $out"
fi

# --- reporting -------------------------------------------------------------------------
d="$(mkrepo)"
put "$d" a.md "$(printf 'ok\n%s with %s\n' "$gen" "$tool")"
put "$d" "b/c d.md" "$coauth: A"
put "$d" e.txt "written by $tool2"
run "$d"
if (( rc == 1 )) \
   && grep -q -x -F 'a.md:2: footer line' <<<"$out" \
   && grep -q -x -F 'b/c d.md:1: co-author trailer line' <<<"$out" \
   && grep -q -x -F 'e.txt:1: attribution phrase' <<<"$out" \
   && grep -q -F '3 tool attribution hit(s)' <<<"$out"; then
  ok "every hit is reported as path:line: rule, with a count, and a path with a space survives"
else
  err "report: exit $rc: $out"
fi

d="$(mkrepo)"
put "$d" docs/clean.md "Nothing here."
run "$d"
if (( rc == 0 )) && [[ "$out" == *"no tool attribution"* ]]; then ok "a clean repository exits 0 and says so"; else err "clean repository: exit $rc: $out"; fi

mkdir -p "$scratch/hits"
git -C "$scratch/hits" init -q 2>/dev/null
put "$scratch/hits" x.md "written by $tool"

# --- CLI contract -------------------------------------------------------------------------
rc=0; "$CHECK" --help >/dev/null 2>&1 || rc=$?
if (( rc == 0 )); then ok "--help exits 0"; else err "--help exit $rc"; fi
rc=0; "$CHECK" --definitely-not-a-flag >/dev/null 2>&1 || rc=$?
if (( rc == 3 )); then ok "an unknown flag exits 3"; else err "unknown flag exit $rc"; fi
rc=0; "$CHECK" stray >/dev/null 2>&1 || rc=$?
if (( rc == 3 )); then ok "a stray argument exits 3"; else err "stray argument exit $rc"; fi
rc=0; "$CHECK" --root >/dev/null 2>&1 || rc=$?
if (( rc == 3 )); then ok "--root with no value exits 3"; else err "--root with no value exit $rc"; fi
rc=0; "$CHECK" --root "$scratch/not-there" >/dev/null 2>&1 || rc=$?
if (( rc == 3 )); then ok "a missing directory exits 3"; else err "missing directory exit $rc"; fi
mkdir -p "$scratch/plain"
rc=0; "$CHECK" --root "$scratch/plain" >/dev/null 2>&1 || rc=$?
if (( rc == 3 )); then ok "a directory that is not a git working tree exits 3"; else err "plain directory exit $rc"; fi
rc=0; "$CHECK" --root="$scratch/hits" >/dev/null 2>&1 || rc=$?
if (( rc == 1 )); then ok "--root=DIR is accepted"; else err "--root=DIR exit $rc"; fi

# Without the shapes the check cannot say anything is clean, so it must not pass.
lone="$scratch/lone"
mkdir -p "$lone/test-env/static"
cp "$CHECK" "$lone/test-env/static/check_no_attribution.sh"
rc=0; "$lone/test-env/static/check_no_attribution.sh" --root "$scratch/hits" >/dev/null 2>&1 || rc=$?
if (( rc == 3 )); then ok "a missing attribution-patterns.sh exits 3, not 0"; else err "missing patterns: exit $rc, want 3"; fi

printf '\n'
if (( failures > 0 )); then
  printf '=== %s of %s attribution-scan check(s) failed ===\n' "$failures" "$checks" >&2
  exit 1
fi
printf '=== all %s attribution-scan checks passed ===\n' "$checks"
