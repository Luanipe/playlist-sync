#!/usr/bin/env python3
"""Mint a short-lived GitHub App installation token.

The private key and non-secret app metadata are read from the OS keyring by
`github_app_common.load_config()`. The token is printed only with `--print` and
is never written to disk.

Usage:
    python github_app_token.py --check    # local config, no network
    python github_app_token.py --verify   # mint and show metadata, no token
    python github_app_token.py --print    # print the token (for wrappers)
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from github_app_common import (
    AppConfig,
    ConfigError,
    config_status,
    load_config,
    load_private_key,
)

API_VERSION = "2022-11-28"
JWT_TTL_SECONDS = 600
CLOCK_SKEW_SECONDS = 60
USER_AGENT = "playlist-sync-github-app"
TOKEN_URL = "https://api.github.com/app/installations/{installation_id}/access_tokens"

Opener = Callable[[urllib.request.Request], Any]


class TokenError(RuntimeError):
    """GitHub rejected the token request or returned an unexpected payload."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_jwt(app_id: int, private_key_pem: str, now: int | None = None) -> str:
    """Build a short-lived RS256 JWT for the GitHub App."""
    issued_at = int(time.time() if now is None else now) - CLOCK_SKEW_SECONDS
    expires_at = issued_at + JWT_TTL_SECONDS
    header = _b64url(
        json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    )
    payload = _b64url(
        json.dumps(
            {"iat": issued_at, "exp": expires_at, "iss": app_id},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    unsigned = f"{header}.{payload}"
    key = load_private_key(private_key_pem)
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as exc:  # pragma: no cover - validated by load_private_key
        raise ConfigError(
            "the 'cryptography' package is required for the GitHub App scripts; "
            "run 'uv sync --all-extras'"
        ) from exc
    try:
        signature = key.sign(unsigned.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except (TypeError, ValueError) as exc:
        raise ConfigError("could not sign the GitHub App JWT") from exc
    return f"{unsigned}.{_b64url(signature)}"


def _default_opener(request: urllib.request.Request) -> Any:
    return urllib.request.urlopen(request, timeout=30)


def _safe_http_error(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read(500).decode("utf-8", errors="replace")
    except (OSError, ValueError, UnicodeDecodeError, http.client.HTTPException) as read_exc:
        return f"{exc.reason or 'request failed'} (could not read response body: {read_exc})"
    message = body.strip() or exc.reason or "request failed"
    return str(message)[:300]


def request_installation_token(
    config: AppConfig, *, opener: Opener | None = None
) -> dict[str, Any]:
    """Exchange an App JWT for a short-lived installation access token."""
    jwt = build_jwt(config.app_id, config.private_key_pem)
    url = TOKEN_URL.format(installation_id=config.installation_id)
    request = urllib.request.Request(url, method="POST")
    request.add_header("Authorization", f"Bearer {jwt}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", API_VERSION)
    request.add_header("User-Agent", USER_AGENT)

    make_request = opener or _default_opener
    try:
        with make_request(request) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise TokenError(
            f"GitHub rejected the installation token request "
            f"(HTTP {exc.code}): {_safe_http_error(exc)}"
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise TokenError(f"could not mint an installation token: {exc}") from exc

    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("token"), str)
        or not payload["token"]
    ):
        raise TokenError("GitHub returned an unexpected token response")
    return payload


def mint_token(config: AppConfig, *, opener: Opener | None = None) -> str:
    """Return only the installation token string."""
    return str(request_installation_token(config, opener=opener)["token"])


def _print_status() -> int:
    status = config_status()
    print(f"keyring backend: {status.backend}")
    print(f"app id: {status.app_id}")
    print(f"installation id: {status.installation_id}")
    print(f"slug: {status.slug}")
    print(f"private key: {status.private_key}")
    return 0


def _print_token_details(payload: dict[str, Any]) -> None:
    print("installation token: ok")
    if payload.get("expires_at"):
        print(f"expires at: {payload['expires_at']}")
    permissions = payload.get("permissions")
    if isinstance(permissions, dict):
        rendered = ", ".join(f"{name}={level}" for name, level in sorted(permissions.items()))
        print(f"permissions: {rendered}")
    selection = payload.get("repository_selection")
    if selection:
        print(f"repository selection: {selection}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mint a GitHub App installation token.")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--check", action="store_true", help="show local config, no network")
    actions.add_argument(
        "--verify", action="store_true", help="mint a token and show metadata, never the token"
    )
    actions.add_argument(
        "--print", dest="print_token", action="store_true", help="print the token for wrappers"
    )
    args = parser.parse_args(argv)

    try:
        if args.check:
            return _print_status()
        config = load_config()
        payload = request_installation_token(config)
        if args.print_token:
            print(payload["token"])
        else:
            _print_token_details(payload)
        return 0
    except (ConfigError, TokenError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
