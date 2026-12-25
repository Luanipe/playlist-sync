"""Shared helpers for the local GitHub App bot scripts.

Secrets live in the OS keyring. There is deliberately no plain-text fallback:
if no keyring backend is available, the scripts fail with a clear message.
Environment variables are supported as an explicit opt-in for headless/CI use
and are never written to disk or printed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import keyring
from keyring.backends.fail import Keyring as FailKeyring

SERVICE = "playlist-sync"
PRIVATE_KEY = "github_app_private_key"
APP_ID = "github_app_app_id"
INSTALLATION_ID = "github_app_installation_id"
SLUG = "github_app_slug"

ENV_PRIVATE_KEY = "GITHUB_APP_PRIVATE_KEY"
ENV_APP_ID = "GITHUB_APP_ID"
ENV_INSTALLATION_ID = "GITHUB_APP_INSTALLATION_ID"
ENV_SLUG = "GITHUB_APP_SLUG"


class ConfigError(RuntimeError):
    """The GitHub App configuration is missing, invalid or unavailable."""


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Everything needed to mint an installation token."""

    app_id: int
    installation_id: int
    slug: str
    private_key_pem: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ConfigStatus:
    """Presence report for the local configuration; never contains secrets."""

    backend: str
    app_id: str
    installation_id: str
    slug: str
    private_key: str


def keyring_backend_name() -> str:
    """Return the active keyring backend name, or fail loudly."""
    try:
        backend = keyring.get_keyring()
    except Exception as exc:  # pragma: no cover - backend-specific failures
        raise ConfigError(
            "cannot initialise the OS keyring; check your keyring backend configuration"
        ) from exc
    if isinstance(backend, FailKeyring) or getattr(backend, "priority", 0) <= 0:
        raise ConfigError(
            "no OS keyring backend is available. Start GNOME Keyring/KWallet or another "
            "Secret Service provider and run this in a desktop session "
            "(DBUS_SESSION_BUS_ADDRESS must be set)."
        )
    return str(getattr(backend, "name", type(backend).__name__))


def _get(key: str, env: str) -> str | None:
    env_value = os.environ.get(env)
    if env_value and env_value.strip():
        return env_value if env == ENV_PRIVATE_KEY else env_value.strip()
    try:
        return keyring.get_password(SERVICE, key)
    except Exception as exc:
        raise ConfigError(
            "cannot read the OS keyring; check that it is unlocked and available"
        ) from exc


def _set(key: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE, key, value)
    except Exception as exc:
        raise ConfigError(
            "cannot write to the OS keyring; check that it is unlocked and available"
        ) from exc


def load_private_key(private_key_pem: str) -> Any:
    """Load and validate the unencrypted RSA private key, without leaking it."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except ImportError as exc:  # pragma: no cover - cryptography is a dev dependency
        raise ConfigError(
            "the 'cryptography' package is required for the GitHub App scripts; "
            "run 'uv sync --all-extras'"
        ) from exc
    try:
        key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    except (TypeError, ValueError) as exc:
        raise ConfigError("invalid GitHub App private key PEM") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ConfigError("the GitHub App private key must be an RSA private key")
    return key


def validate_private_key_pem(private_key_pem: str) -> str:
    """Validate that the PEM is an unencrypted RSA private key, without leaking it."""
    load_private_key(private_key_pem)
    return private_key_pem


def store_config(app_id: int, installation_id: int, slug: str, private_key_pem: str) -> None:
    """Persist the private key and non-secret app metadata in the keyring."""
    keyring_backend_name()
    validate_private_key_pem(private_key_pem)
    _set(APP_ID, str(app_id))
    _set(INSTALLATION_ID, str(installation_id))
    _set(SLUG, slug)
    _set(PRIVATE_KEY, private_key_pem)


def _env_has_value(env: str) -> bool:
    value = os.environ.get(env)
    return bool(value and value.strip())


def load_config() -> AppConfig:
    """Load and validate the App configuration from the keyring/environment."""
    required_env = (ENV_PRIVATE_KEY, ENV_APP_ID, ENV_INSTALLATION_ID)
    env_only = all(_env_has_value(name) for name in required_env)
    if not env_only:
        keyring_backend_name()
    private_key = _get(PRIVATE_KEY, ENV_PRIVATE_KEY)
    app_id_raw = _get(APP_ID, ENV_APP_ID)
    installation_id_raw = _get(INSTALLATION_ID, ENV_INSTALLATION_ID)
    slug = (os.environ.get(ENV_SLUG) or "").strip() if env_only else (_get(SLUG, ENV_SLUG) or "")

    missing = [
        label
        for label, value in (
            ("private key", private_key),
            ("app id", app_id_raw),
            ("installation id", installation_id_raw),
        )
        if not value
    ]
    if missing:
        raise ConfigError(
            "missing GitHub App configuration: "
            + ", ".join(missing)
            + "; run setup_github_app_key.py first"
        )

    try:
        app_id = int(app_id_raw or "")
        installation_id = int(installation_id_raw or "")
    except ValueError as exc:
        raise ConfigError("app id and installation id must be integers") from exc
    if app_id <= 0 or installation_id <= 0:
        raise ConfigError("app id and installation id must be positive integers")

    validate_private_key_pem(private_key)
    return AppConfig(
        app_id=app_id,
        installation_id=installation_id,
        slug=slug,
        private_key_pem=private_key,
    )


def _presence(key: str, env: str) -> str:
    if _env_has_value(env):
        return "present"
    try:
        return "present" if keyring.get_password(SERVICE, key) else "missing"
    except Exception as exc:
        raise ConfigError(
            "cannot read the OS keyring; check that it is unlocked and available"
        ) from exc


def config_status() -> ConfigStatus:
    """Describe what is configured without exposing the private key."""
    backend = keyring_backend_name()
    return ConfigStatus(
        backend=backend,
        app_id=_presence(APP_ID, ENV_APP_ID),
        installation_id=_presence(INSTALLATION_ID, ENV_INSTALLATION_ID),
        slug=_presence(SLUG, ENV_SLUG),
        private_key=_presence(PRIVATE_KEY, ENV_PRIVATE_KEY),
    )
