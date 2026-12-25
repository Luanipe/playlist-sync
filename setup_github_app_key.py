#!/usr/bin/env python3
"""Store the GitHub App private key and metadata in the OS keyring.

Examples:
    python setup_github_app_key.py --check
    python setup_github_app_key.py \
        --app-id 123456 --installation-id 987654321 --slug example-app \
        --pem ~/Downloads/example-app.private-key.pem --delete-pem
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from github_app_common import (
    ConfigError,
    config_status,
    store_config,
)

MAX_PEM_BYTES = 64 * 1024


def parse_positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _prompt(label: str) -> str:
    try:
        value = input(f"{label}: ").strip()
    except EOFError as exc:
        raise ConfigError(f"missing {label} (pass it as a flag)") from exc
    if not value:
        raise ConfigError(f"missing {label} (pass it as a flag)")
    return value


def _prompt_positive_int(label: str) -> int:
    while True:
        raw = _prompt(label)
        try:
            return parse_positive_int(raw)
        except argparse.ArgumentTypeError as exc:
            print(f"error: {label} {exc}", file=sys.stderr)


def _read_pem(path: Path) -> str:
    if not path.is_file():
        raise ConfigError(f"PEM file not found: {path}")
    size = path.stat().st_size
    if size > MAX_PEM_BYTES:
        raise ConfigError(f"PEM file is unexpectedly large ({size} bytes): {path}")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read PEM file {path}: {exc}") from exc


def _print_status() -> int:
    status = config_status()
    print(f"keyring backend: {status.backend}")
    print(f"app id: {status.app_id}")
    print(f"installation id: {status.installation_id}")
    print(f"slug: {status.slug}")
    print(f"private key: {status.private_key}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Store the GitHub App private key and metadata in the OS keyring."
    )
    parser.add_argument("--check", action="store_true", help="show presence, no writes")
    parser.add_argument("--app-id", type=parse_positive_int)
    parser.add_argument("--installation-id", type=parse_positive_int)
    parser.add_argument("--slug")
    parser.add_argument("--pem", type=Path, help="path to the App private key .pem file")
    parser.add_argument(
        "--delete-pem",
        action="store_true",
        help="delete the source PEM file after it is stored safely in the keyring",
    )
    args = parser.parse_args(argv)

    try:
        if args.check:
            return _print_status()

        app_id = args.app_id or _prompt_positive_int("App ID")
        installation_id = args.installation_id or _prompt_positive_int("Installation ID")
        slug = args.slug or _prompt("App slug")
        pem_path = (args.pem or Path(_prompt("PEM file path"))).expanduser()
        private_key_pem = _read_pem(pem_path)
        store_config(app_id, installation_id, slug, private_key_pem)
        print(f"stored GitHub App configuration for {slug} (app id {app_id}) in the OS keyring")
        if args.delete_pem:
            try:
                pem_path.unlink()
            except OSError as exc:
                raise ConfigError(f"could not delete PEM file {pem_path}: {exc}") from exc
            print(f"deleted PEM file: {pem_path}")
        return 0
    except (ConfigError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
