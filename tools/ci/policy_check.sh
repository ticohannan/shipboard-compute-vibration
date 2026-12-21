#!/usr/bin/env bash
# Repository checks, run by CI and by the git hooks in tools/hooks.
#
#   tools/ci/policy_check.sh [--tree] [--staged] [--range A..B] [--message FILE]
#
#   --tree       tracked files: blocked terms (contents and names), files over 25 MB
#   --staged     staged files: blocked terms
#   --range R    commit messages and author names in R: AI attribution lines, blocked terms
#   --message F  one commit message file (commit-msg hook)
#
# Blocked terms come from $BLOCKED_TERMS (comma or newline separated) or, when that
# is empty, from .git/info/blocked-terms (one per line). Matches are case-insensitive.
# The terms themselves are never printed; only file names and commit ids are.
# PR_TITLE, PR_BODY and PR_BRANCH, when set, are checked like a commit message.
set -u

limit=26214400
ai_re='co-authored-by:.*(claude|anthropic|openai|chatgpt|copilot|codex|gemini)|generated (with|by) .*(claude|chatgpt|copilot|codex|gemini)|claude-session|claude\.ai/code|🤖'
fail=0

terms=$(mktemp)
trap 'rm -f "$terms"' EXIT
if [ -n "${BLOCKED_TERMS:-}" ]; then
  printf '%s\n' "$BLOCKED_TERMS" | tr ',' '\n'
else
  gitdir=$(git rev-parse --git-dir)
  [ -f "$gitdir/info/blocked-terms" ] && cat "$gitdir/info/blocked-terms"
fi | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -v '^$' > "$terms" || true

have_terms() { [ -s "$terms" ]; }
has_term() { have_terms && grep -F -i -a -q -f "$terms"; }

if ! have_terms; then
  if [ "${CI:-}" = true ]; then
    echo "error: no blocked terms set (repository secret BLOCKED_TERMS)." >&2
    fail=1
  fi
fi

check_text() { # $1 label, text on stdin; returns 1 on a problem
  local text rc=0
  text=$(cat)
  if printf '%s\n' "$text" | grep -E -i -q "$ai_re"; then
    echo "error: $1 has an AI attribution line." >&2
    rc=1
  fi
  if printf '%s\n' "$text" | has_term; then
    echo "error: $1 contains a blocked term." >&2
    rc=1
  fi
  return $rc
}

while [ $# -gt 0 ]; do
  case "$1" in
    --tree)
      while IFS= read -r -d '' f; do
        [ -f "$f" ] || continue
        size=$(stat -c %s "$f" 2>/dev/null || stat -f %z "$f")
        if [ "$size" -gt "$limit" ]; then
          echo "error: $f is $((size / 1048576)) MB (limit 25 MB); use a release asset." >&2
          fail=1
        fi
        if printf '%s\n' "$f" | has_term; then
          echo "error: a tracked file name contains a blocked term." >&2
          fail=1
        elif has_term < "$f"; then
          echo "error: $f contains a blocked term." >&2
          fail=1
        fi
      done < <(git ls-files -z)
      shift ;;
    --staged)
      while IFS= read -r -d '' f; do
        if printf '%s\n' "$f" | has_term || git show ":$f" 2>/dev/null | has_term; then
          echo "error: staged file $f contains a blocked term." >&2
          fail=1
        fi
      done < <(git diff --cached --name-only -z --diff-filter=AMR)
      shift ;;
    --range)
      for c in $(git log --format=%H "$2"); do
        git log -1 --format='%an %ae%n%cn %ce%n%B' "$c" | check_text "commit ${c:0:7}" || fail=1
      done
      shift 2 ;;
    --message)
      grep -v '^#' "$2" | check_text "commit message" || fail=1
      shift 2 ;;
    *)
      echo "unknown option: $1" >&2
      exit 2 ;;
  esac
done

if [ -n "${PR_TITLE:-}${PR_BODY:-}${PR_BRANCH:-}" ]; then
  printf '%s\n%s\n%s\n' "${PR_TITLE:-}" "${PR_BODY:-}" "${PR_BRANCH:-}" | check_text "pull request title, body or branch" || fail=1
fi

exit $fail
