#!/usr/bin/env bash
# Run a command with GH_TOKEN set to a short-lived token from the GitHub App.
# The token is never printed, logged or written to disk.
set -euo pipefail
# Never trace token handling, even if the caller enabled xtrace.
{ set +x; } 2>/dev/null

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

if (($# == 0)); then
  printf 'Usage: %s <command> [args...]\n' "$0" >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -n "${PYTHON:-}" ]]; then
  PY="$PYTHON"
elif [[ -x "$SCRIPT_DIR/.venv/bin/python" ]]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
elif command -v python >/dev/null 2>&1; then
  PY="python"
else
  die "python is not installed"
fi

TOKEN="$("$PY" "$SCRIPT_DIR/github_app_token.py" --print)" ||
  die "failed to mint a GitHub App installation token"

[[ -n "$TOKEN" ]] || die "failed to mint a GitHub App installation token (empty token)"
export GH_TOKEN="$TOKEN"
unset TOKEN GITHUB_APP_PRIVATE_KEY GITHUB_APP_ID GITHUB_APP_INSTALLATION_ID GITHUB_APP_SLUG

exec "$@"
