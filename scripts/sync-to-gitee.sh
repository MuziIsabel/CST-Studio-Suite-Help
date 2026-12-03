#!/usr/bin/env bash
# Mirror this repository to Gitee so users in mainland China can clone it quickly.
#
# GitHub stays the source of truth; this only pushes a copy.
#
# Usage:
#   ./scripts/sync-to-gitee.sh <gitee-repo-url>
#   GITEE_REPO=<gitee-repo-url> ./scripts/sync-to-gitee.sh
#
# Examples:
#   ./scripts/sync-to-gitee.sh git@gitee.com:someone/CST-Studio-Suite-Help.git
#   GITEE_TOKEN=xxxxxxxx ./scripts/sync-to-gitee.sh https://gitee.com/someone/CST-Studio-Suite-Help.git
#
# Authentication
#   - SSH: use a Gitee SSH URL (git@gitee.com:...) and have your key loaded.
#   - HTTPS: export GITEE_TOKEN=<personal access token>; the token is used for this
#     push only and is never written to .git/config.
#
# Options:
#   --all-branches   push every local branch (default: only the current branch)
#   --prune          delete branches on Gitee that no longer exist locally
#   --dry-run        show what would be pushed, change nothing
#
# The generated index (data/cst_help_*.sqlite) is gitignored, so no CST content
# can leave a developer machine through this mirror.

set -euo pipefail

REPO="${1:-${GITEE_REPO:-}}"
shift || true

ALL_BRANCHES=0
PRUNE=0
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --all-branches) ALL_BRANCHES=1 ;;
    --prune) PRUNE=1 ;;
    --dry-run) DRY_RUN=1 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ -z "$REPO" ]; then
  cat >&2 <<'USAGE'
usage: ./scripts/sync-to-gitee.sh <gitee-repo-url> [--all-branches] [--prune] [--dry-run]

  <gitee-repo-url>  e.g. git@gitee.com:someone/CST-Studio-Suite-Help.git
                    or   https://gitee.com/someone/CST-Studio-Suite-Help.git
USAGE
  exit 2
fi

cd "$(git rev-parse --show-toplevel)"

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "$BRANCH" = "HEAD" ]; then
  echo "error: detached HEAD; check out a branch first" >&2
  exit 1
fi

# Build the push target. For HTTPS without a token in the URL, inject it only for
# this command so nothing lands in .git/config.
PUSH_URL="$REPO"
case "$REPO" in
  https://*)
    if [ -n "${GITEE_TOKEN:-}" ] && [[ "$REPO" != *"@"* ]]; then
      PUSH_URL="https://oauth2:${GITEE_TOKEN}@${REPO#https://}"
    fi
    ;;
esac

# Keep the remote definition clean (no credentials).
if git remote get-url gitee >/dev/null 2>&1; then
  git remote set-url gitee "$REPO"
else
  git remote add gitee "$REPO"
fi

echo "source : $(git remote get-url origin 2>/dev/null || echo '(no origin)')"
echo "target : $REPO"
echo "branch : $BRANCH"

PUSH_ARGS=()
if [ "$ALL_BRANCHES" -eq 1 ]; then
  PUSH_ARGS+=("refs/heads/*:refs/heads/*")
  [ "$PRUNE" -eq 1 ] && PUSH_ARGS+=("--prune")
else
  PUSH_ARGS+=("$BRANCH:$BRANCH")
fi
PUSH_ARGS+=("--tags")

if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry run: git push $PUSH_URL ${PUSH_ARGS[*]}"
  git push --dry-run "$PUSH_URL" "${PUSH_ARGS[@]}"
else
  git push "$PUSH_URL" "${PUSH_ARGS[@]}"
  echo
  echo "verify:"
  git ls-remote --heads "$REPO" | sed 's/^/  /'
fi
