#!/usr/bin/env bash
# Open or update a pull request as the GitHub App bot.
# Wraps scripts/open_pr.sh with GH_TOKEN set from the App; all arguments are
# forwarded unchanged. The token is never printed or written to disk.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

exec "$SCRIPT_DIR/with_github_app.sh" \
  bash "$SCRIPT_DIR/scripts/open_pr.sh" "$@"
