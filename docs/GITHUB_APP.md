# GitHub App bot for pull requests

Agents normally run with the owner's `gh` login, which means pull requests show up as the
owner's account. A dedicated GitHub App (for example `example-app`) lets agents open pull
requests as `example-app[bot]` instead, so the human owner can review and approve them under
branch protection on `main`.

The helper scripts live at the repository root (not in `scripts/`, which is human-only under the
workflow guardrail):

| File | Purpose |
|---|---|
| `setup_github_app_key.py` | Store the App private key and metadata in the OS keyring. |
| `github_app_token.py` | Mint a short-lived installation token (RS256 JWT). |
| `github_app_common.py` | Shared keyring/config helpers used by the two scripts above. |
| `with_github_app.sh` | Run a command with `GH_TOKEN` set, without printing the token. |
| `open_pr_bot.sh` | Wrap `scripts/open_pr.sh` so the push and PR are authored by the bot. |

## Permissions

The GitHub App must be installed on the repository with at least:

- **Repository permissions**
  - Contents: **Read and write** — push the task branch.
  - Pull requests: **Read and write** — open and update the pull request.
  - Metadata: **Read-only** — mandatory for every App.
  - Workflows: **Read and write** only if a branch changes files under `.github/workflows/`.

The installation token is limited to the repositories selected when installing the App and
expires after one hour.

A GitHub App cannot approve its own pull request. The human owner still reviews and approves the
PR (and merges it); agents never merge.

## Setup

1. Install the App on the repository and download its private key (`.pem`). Note the **App ID**,
   **Installation ID** and **slug** (for example `example-app`).
2. Install the development environment (this includes `cryptography`, used to sign the JWT):

   ```bash
   uv sync --all-extras
   ```

3. Store the private key and metadata in the OS keyring. Zsh/bash:

   ```bash
   uv run python setup_github_app_key.py \
     --app-id 123456 \
     --installation-id 987654321 \
     --slug example-app \
     --pem ~/Downloads/example-app.private-key.pem \
     --delete-pem
   ```

   `--delete-pem` removes the downloaded `.pem` only after the key was stored successfully. Omit
   flags to be prompted instead. Run `uv run python setup_github_app_key.py --check` to verify
   what is stored without printing the key.

4. Make sure Git uses the `gh` credential helper, so `git push` honors `GH_TOKEN` set by the
   wrapper:

   ```bash
   gh auth setup-git
   ```

5. Verify the configuration and token exchange:

   ```bash
   uv run python github_app_token.py --check    # local config only, no network
   uv run python github_app_token.py --verify   # mints a token and prints metadata only
   ```

   `--verify` never prints the token itself. `--check` requires a working OS keyring backend.

## Usage

Open or update a PR as the bot by using the wrapper instead of `scripts/open_pr.sh`; arguments
are forwarded unchanged:

```bash
./open_pr_bot.sh \
  --title "chore: add GitHub App bot identity for pull requests" \
  --body-file /tmp/opencode/pr-body.md \
  --issue 60
```

The wrapper mints an installation token, exports it as `GH_TOKEN` only for the child process,
runs `scripts/open_pr.sh`, and discards the token when the command exits. `git push` uses the
`gh auth git-credential` helper, which honors `GH_TOKEN`, and `gh pr` commands use the same
token, so the PR author is the App bot.

For other commands that need the App identity:

```bash
./with_github_app.sh gh pr list
```

Prefer `open_pr_bot.sh` for pushes and pull requests: `scripts/open_pr.sh` validates the branch
name, commit title, clean tree, base branch and issue link, and never force-pushes.

## Headless / CI fallback

When no OS keyring is available (for example a headless CI job), the scripts can read an
explicit environment override:

| Variable | Value |
|---|---|
| `GITHUB_APP_PRIVATE_KEY` | Full PEM content (not a path). |
| `GITHUB_APP_ID` | App ID (positive integer). |
| `GITHUB_APP_INSTALLATION_ID` | Installation ID (positive integer). |
| `GITHUB_APP_SLUG` | App slug (optional). |

Environment values take precedence over keyring entries. They are never written to disk or
printed. The three required variables (`GITHUB_APP_PRIVATE_KEY`, `GITHUB_APP_ID` and
`GITHUB_APP_INSTALLATION_ID`) are enough; `GITHUB_APP_SLUG` is optional. This is intended for
short-lived CI runs with masked variables; do not export the private key in interactive shell
profiles or commit it to the repository.

## Security notes

- **Guardrail follow-up for the repository owner:** the helper scripts live at the repository
  root so agents can add them without editing the human-only `scripts/**` path. Because they
  handle the App key and installation token, the owner should add explicit edit-deny rules for
  these root files in `opencode.json` (a human-only file), for example:

  ```json
  { "action": "edit", "resource": "github_app_*.py", "effect": "deny" },
  { "action": "edit", "resource": "setup_github_app_key.py", "effect": "deny" },
  { "action": "edit", "resource": "with_github_app.sh", "effect": "deny" },
  { "action": "edit", "resource": "open_pr_bot.sh", "effect": "deny" }
  ```

  Until those rules are in place, changes to these helpers must be reviewed carefully in every
  PR because an autonomous agent can edit them.
- Secrets live **only** in the OS keyring under service `playlist-sync` (entries
  `github_app_private_key`, `github_app_app_id`, `github_app_installation_id`, `github_app_slug`).
- There is **no plain-text file fallback**. If no keyring backend is available the scripts fail
  with instructions instead of writing the key somewhere else.
- The private key is never logged, echoed, or passed on the command line. The installation token
  is only printed by `github_app_token.py --print`, which is meant for wrapper scripts, and is
  passed to child processes through `GH_TOKEN`.
- `.gitignore` ignores `*.pem` and `*.key` as a safety net. Never commit a private key.
- Installation tokens are short-lived (about one hour) and scoped to the App installation.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `no OS keyring backend is available` | Run in a desktop session with Secret Service/KWallet available. On Linux check `DBUS_SESSION_BUS_ADDRESS`; keyring needs an unlocked session keyring. |
| `missing GitHub App configuration` | Run `setup_github_app_key.py` with the App ID, installation ID, slug and PEM. |
| `invalid GitHub App private key PEM` | Download the App private key again; it must be an unencrypted RSA PEM key. |
| `HTTP 401` from the token endpoint | The App ID does not match the private key or the system clock is skewed. |
| `HTTP 403` / `Resource not accessible by integration` | The App installation lacks Contents/Pull requests write permission or the repository is not in the installation. |
| `HTTP 404` on token mint | The installation ID is wrong or the App is not installed on the repository. |
| `a merged PR already exists` / branch rejected | Use a new branch; `scripts/open_pr.sh` never force-pushes. |
| PR cannot be approved by the bot | Expected: a GitHub App cannot approve its own PR. The human owner approves. |

## Manual verification checklist

Automated tests cover JWT signing, token exchange, keyring handling and shell syntax offline.
The end-to-end check below needs a desktop keyring and network access:

- [ ] `uv run python setup_github_app_key.py --check` reports `present` for all fields.
- [ ] `uv run python github_app_token.py --verify` prints metadata and no token.
- [ ] `./open_pr_bot.sh --dry-run ...` succeeds on a branch with commits (it still mints a token).
- [ ] A real PR opened with `./open_pr_bot.sh ...` shows the App bot (`<slug>[bot]`) as author.
- [ ] The owner can approve and merge it under `main` branch protection.
