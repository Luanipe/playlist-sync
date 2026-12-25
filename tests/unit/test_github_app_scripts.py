"""Offline tests for the GitHub App bot scripts (no network, fake keyring)."""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import github_app_common as common  # noqa: E402
import github_app_token as token_script  # noqa: E402
import setup_github_app_key as setup_script  # noqa: E402

BASH = shutil.which("bash")
requires_bash = pytest.mark.skipif(BASH is None, reason="bash is required")


def _b64decode(value: str) -> bytes:
    padding_needed = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding_needed)


@pytest.fixture(scope="module")
def rsa_key() -> tuple[rsa.RSAPrivateKey, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return key, pem


@pytest.fixture
def fake_keyring(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str]:
    data: dict[tuple[str, str], str] = {}

    class FakeBackend:
        name = "Fake keyring"
        priority = 1

    def set_password(service: str, username: str, password: str) -> None:
        data[(service, username)] = password

    def delete_password(service: str, username: str) -> None:
        del data[(service, username)]

    monkeypatch.setattr(common.keyring, "get_keyring", lambda: FakeBackend())
    monkeypatch.setattr(common.keyring, "get_password", lambda s, u: data.get((s, u)))
    monkeypatch.setattr(common.keyring, "set_password", set_password)
    monkeypatch.setattr(common.keyring, "delete_password", delete_password)
    for env in (
        common.ENV_PRIVATE_KEY,
        common.ENV_APP_ID,
        common.ENV_INSTALLATION_ID,
        common.ENV_SLUG,
    ):
        monkeypatch.delenv(env, raising=False)
    return data


def _write_pem(tmp_path: Path, pem: str) -> Path:
    path = tmp_path / "example-app.private-key.pem"
    path.write_text(pem, encoding="utf-8")
    return path


def test_build_jwt_has_expected_claims_and_valid_signature(rsa_key: tuple[Any, str]) -> None:
    private_key, pem = rsa_key
    now = 1_700_000_000

    jwt = token_script.build_jwt(111111, pem, now=now)
    header_b64, payload_b64, signature_b64 = jwt.split(".")

    assert "=" not in jwt
    assert json.loads(_b64decode(header_b64)) == {"alg": "RS256", "typ": "JWT"}
    payload = json.loads(_b64decode(payload_b64))
    assert payload == {
        "iat": now - token_script.CLOCK_SKEW_SECONDS,
        "exp": now - token_script.CLOCK_SKEW_SECONDS + token_script.JWT_TTL_SECONDS,
        "iss": 111111,
    }
    public_key = private_key.public_key()
    public_key.verify(
        _b64decode(signature_b64),
        f"{header_b64}.{payload_b64}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def test_build_jwt_rejects_invalid_pem() -> None:
    with pytest.raises(common.ConfigError, match="invalid GitHub App private key PEM"):
        token_script.build_jwt(1, "not a pem")


def test_request_installation_token_posts_jwt_and_returns_payload(
    rsa_key: tuple[Any, str],
) -> None:
    _, pem = rsa_key
    captured: dict[str, Any] = {}

    class FakeResponse:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def fake_opener(request: urllib.request.Request) -> FakeResponse:
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        body = {
            "token": "ghs_test_token",
            "expires_at": "2099-01-01T00:00:00Z",
            "permissions": {"contents": "write", "pull_requests": "write"},
            "repository_selection": "selected",
        }
        return FakeResponse(json.dumps(body).encode("utf-8"))

    config = common.AppConfig(
        app_id=111111,
        installation_id=222222,
        slug="example-app",
        private_key_pem=pem,
    )
    payload = token_script.request_installation_token(config, opener=fake_opener)

    assert payload["token"] == "ghs_test_token"
    assert captured["method"] == "POST"
    assert captured["url"] == ("https://api.github.com/app/installations/222222/access_tokens")
    assert captured["headers"]["accept"] == "application/vnd.github+json"
    assert captured["headers"]["x-github-api-version"] == token_script.API_VERSION
    assert captured["headers"]["user-agent"] == token_script.USER_AGENT
    authorization = captured["headers"]["authorization"]
    assert authorization.startswith("Bearer ")
    jwt = authorization.removeprefix("Bearer ")
    claims = json.loads(_b64decode(jwt.split(".")[1]))
    assert claims["iss"] == 111111


def test_request_installation_token_translates_http_errors(rsa_key: tuple[Any, str]) -> None:
    _, pem = rsa_key
    config = common.AppConfig(1, 2, "example-app", pem)

    def failing_opener(request: urllib.request.Request) -> Any:
        raise urllib.error.HTTPError(
            request.full_url,
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"message":"Resource not accessible by integration"}'),
        )

    with pytest.raises(token_script.TokenError, match=r"HTTP 403.*Resource not accessible"):
        token_script.request_installation_token(config, opener=failing_opener)


def test_request_installation_token_rejects_unexpected_payload(rsa_key: tuple[Any, str]) -> None:
    _, pem = rsa_key
    config = common.AppConfig(1, 2, "example-app", pem)

    class FakeResponse:
        def read(self) -> bytes:
            return b'{"expires_at":"2099-01-01T00:00:00Z"}'

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    with pytest.raises(token_script.TokenError, match="unexpected token response"):
        token_script.request_installation_token(config, opener=lambda _: FakeResponse())


def test_store_and_load_config_round_trip(
    fake_keyring: dict[tuple[str, str], str], rsa_key: tuple[Any, str]
) -> None:
    _, pem = rsa_key

    common.store_config(111111, 222222, "example-app", pem)

    assert fake_keyring[(common.SERVICE, common.APP_ID)] == "111111"
    assert fake_keyring[(common.SERVICE, common.INSTALLATION_ID)] == "222222"
    assert fake_keyring[(common.SERVICE, common.SLUG)] == "example-app"
    assert fake_keyring[(common.SERVICE, common.PRIVATE_KEY)] == pem

    config = common.load_config()
    assert config == common.AppConfig(111111, 222222, "example-app", pem)
    status = common.config_status()
    assert status.backend == "Fake keyring"
    assert status.app_id == status.installation_id == status.slug == "present"
    assert status.private_key == "present"


def test_missing_config_fails_with_clear_message(fake_keyring: dict[tuple[str, str], str]) -> None:
    with pytest.raises(common.ConfigError, match="missing GitHub App configuration"):
        common.load_config()


def test_env_override_is_used_without_touching_the_keyring(
    monkeypatch: pytest.MonkeyPatch, rsa_key: tuple[Any, str]
) -> None:
    _, pem = rsa_key

    def boom(*args: object, **kwargs: object) -> str:
        raise AssertionError("keyring should not be read when env is set")

    monkeypatch.setenv(common.ENV_PRIVATE_KEY, pem)
    monkeypatch.setenv(common.ENV_APP_ID, "111111")
    monkeypatch.setenv(common.ENV_INSTALLATION_ID, "222222")
    monkeypatch.setenv(common.ENV_SLUG, "example-app")
    monkeypatch.setattr(common.keyring, "get_password", boom)
    monkeypatch.setattr(common.keyring, "get_keyring", boom)

    config = common.load_config()

    assert config.app_id == 111111
    assert config.installation_id == 222222
    assert config.slug == "example-app"
    assert config.private_key_pem == pem


def test_env_override_allows_omitting_optional_slug(
    monkeypatch: pytest.MonkeyPatch, rsa_key: tuple[Any, str]
) -> None:
    _, pem = rsa_key

    def boom(*args: object, **kwargs: object) -> str:
        raise AssertionError("keyring should not be read when required env vars are set")

    monkeypatch.setenv(common.ENV_PRIVATE_KEY, pem)
    monkeypatch.setenv(common.ENV_APP_ID, "111111")
    monkeypatch.setenv(common.ENV_INSTALLATION_ID, "222222")
    monkeypatch.delenv(common.ENV_SLUG, raising=False)
    monkeypatch.setattr(common.keyring, "get_password", boom)
    monkeypatch.setattr(common.keyring, "get_keyring", boom)

    config = common.load_config()

    assert config.app_id == 111111
    assert config.installation_id == 222222
    assert config.slug == ""


def test_no_keyring_backend_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common.keyring, "get_keyring", lambda: common.FailKeyring())
    for env in (
        common.ENV_PRIVATE_KEY,
        common.ENV_APP_ID,
        common.ENV_INSTALLATION_ID,
        common.ENV_SLUG,
    ):
        monkeypatch.delenv(env, raising=False)

    with pytest.raises(common.ConfigError, match="no OS keyring backend is available"):
        common.keyring_backend_name()
    with pytest.raises(common.ConfigError, match="no OS keyring backend is available"):
        common.config_status()
    with pytest.raises(common.ConfigError, match="no OS keyring backend is available"):
        common.load_config()


def test_keyring_write_failure_is_reported(
    fake_keyring: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    rsa_key: tuple[Any, str],
) -> None:
    _, pem = rsa_key

    def failing_set(service: str, username: str, password: str) -> None:
        raise RuntimeError("backend exploded")

    monkeypatch.setattr(common.keyring, "set_password", failing_set)

    with pytest.raises(common.ConfigError, match="cannot write to the OS keyring") as exc_info:
        common.store_config(1, 2, "example-app", pem)
    assert "backend exploded" not in str(exc_info.value)
    assert fake_keyring == {}


def test_store_rejects_invalid_pem(fake_keyring: dict[tuple[str, str], str]) -> None:
    with pytest.raises(common.ConfigError, match="invalid GitHub App private key PEM"):
        common.store_config(1, 2, "example-app", "garbage")
    assert fake_keyring == {}


def test_store_rejects_non_rsa_key(fake_keyring: dict[tuple[str, str], str]) -> None:
    ec_key = ec.generate_private_key(ec.SECP256R1())
    pem = ec_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")

    with pytest.raises(common.ConfigError, match="must be an RSA private key"):
        common.store_config(1, 2, "example-app", pem)
    assert fake_keyring == {}


def test_app_config_repr_hides_private_key(rsa_key: tuple[Any, str]) -> None:
    _, pem = rsa_key
    config = common.AppConfig(1, 2, "example-app", pem)

    assert "BEGIN PRIVATE KEY" not in repr(config)
    assert pem not in repr(config)


def test_setup_script_stores_key_and_deletes_pem(
    fake_keyring: dict[tuple[str, str], str],
    tmp_path: Path,
    rsa_key: tuple[Any, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, pem = rsa_key
    pem_path = _write_pem(tmp_path, pem)

    exit_code = setup_script.main(
        [
            "--app-id",
            "111111",
            "--installation-id",
            "222222",
            "--slug",
            "example-app",
            "--pem",
            str(pem_path),
            "--delete-pem",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "stored GitHub App configuration for example-app" in captured.out
    assert "BEGIN PRIVATE KEY" not in captured.out
    assert pem not in captured.out
    assert not pem_path.exists()
    assert fake_keyring[(common.SERVICE, common.PRIVATE_KEY)] == pem


def test_setup_script_check_never_prints_private_key(
    fake_keyring: dict[tuple[str, str], str],
    rsa_key: tuple[Any, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, pem = rsa_key
    common.store_config(111111, 222222, "example-app", pem)

    exit_code = setup_script.main(["--check"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "private key: present" in captured.out
    assert "BEGIN PRIVATE KEY" not in captured.out
    assert "BEGIN PRIVATE KEY" not in captured.err


def test_setup_script_rejects_bad_pem_without_writing(
    fake_keyring: dict[tuple[str, str], str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pem_path = tmp_path / "bad.pem"
    pem_path.write_text("not a key", encoding="utf-8")

    exit_code = setup_script.main(
        [
            "--app-id",
            "1",
            "--installation-id",
            "2",
            "--slug",
            "example-app",
            "--pem",
            str(pem_path),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "invalid GitHub App private key PEM" in captured.err
    assert fake_keyring == {}


def test_setup_script_rejects_non_positive_ids() -> None:
    with pytest.raises(SystemExit):
        setup_script.main(["--app-id", "0", "--installation-id", "1", "--slug", "x"])


def test_token_cli_print_emits_only_the_token(
    fake_keyring: dict[tuple[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    rsa_key: tuple[Any, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, pem = rsa_key
    config = common.AppConfig(1, 2, "example-app", pem)
    monkeypatch.setattr(token_script, "load_config", lambda: config)
    monkeypatch.setattr(
        token_script,
        "request_installation_token",
        lambda cfg: {"token": "ghs_only_token", "expires_at": "2099-01-01T00:00:00Z"},
    )

    exit_code = token_script.main(["--print"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "ghs_only_token\n"
    assert captured.err == ""


def test_token_cli_verify_prints_metadata_without_token(
    monkeypatch: pytest.MonkeyPatch,
    rsa_key: tuple[Any, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, pem = rsa_key
    config = common.AppConfig(1, 2, "example-app", pem)
    monkeypatch.setattr(token_script, "load_config", lambda: config)
    monkeypatch.setattr(
        token_script,
        "request_installation_token",
        lambda cfg: {
            "token": "ghs_never_print_me",
            "expires_at": "2099-01-01T00:00:00Z",
            "permissions": {"contents": "write"},
            "repository_selection": "all",
        },
    )

    exit_code = token_script.main(["--verify"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "ghs_never_print_me" not in captured.out
    assert "ghs_never_print_me" not in captured.err
    assert "installation token: ok" in captured.out
    assert "contents=write" in captured.out


def test_token_cli_check_does_not_call_network(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        token_script,
        "config_status",
        lambda: common.ConfigStatus("Fake", "present", "present", "present", "present"),
    )

    def no_network(*args: object, **kwargs: object) -> Any:
        raise AssertionError("network should not be used by --check")

    monkeypatch.setattr(token_script, "request_installation_token", no_network)

    exit_code = token_script.main(["--check"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "private key: present" in captured.out


def test_token_cli_errors_do_not_leak_secrets(
    monkeypatch: pytest.MonkeyPatch,
    rsa_key: tuple[Any, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, pem = rsa_key
    config = common.AppConfig(1, 2, "example-app", pem)
    monkeypatch.setattr(token_script, "load_config", lambda: config)

    def fail(cfg: common.AppConfig) -> dict[str, Any]:
        raise token_script.TokenError("HTTP 401: bad credentials")

    monkeypatch.setattr(token_script, "request_installation_token", fail)

    exit_code = token_script.main(["--verify"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "HTTP 401" in captured.err
    assert pem not in captured.err
    assert pem not in captured.out


@requires_bash
def test_shell_scripts_have_valid_syntax() -> None:
    assert BASH is not None
    for script in (ROOT / "with_github_app.sh", ROOT / "open_pr_bot.sh"):
        result = subprocess.run(
            [BASH, "-n", str(script)],
            text=True,
            capture_output=True,
        )
        assert result.returncode == 0, f"{script}: {result.stderr}"


@requires_bash
def test_with_github_app_exports_token_without_printing_it(tmp_path: Path) -> None:
    assert BASH is not None
    fake_python = tmp_path / "python"
    fake_python.write_text("#!/usr/bin/env bash\nprintf 'ghs_fake_token'\n", encoding="utf-8")
    fake_python.chmod(0o755)

    result = subprocess.run(
        [
            BASH,
            str(ROOT / "with_github_app.sh"),
            BASH,
            "-c",
            (
                'test "$GH_TOKEN" = "ghs_fake_token" && '
                'test -z "${GITHUB_APP_PRIVATE_KEY:-}" && '
                'test -z "${GITHUB_APP_ID:-}" && echo ok'
            ),
        ],
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHON": str(fake_python),
            "GITHUB_APP_PRIVATE_KEY": "secret",
            "GITHUB_APP_ID": "1",
        },
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "ok\n"
    assert "ghs_fake_token" not in result.stdout
    assert "ghs_fake_token" not in result.stderr
    assert "secret" not in result.stderr


@requires_bash
def test_with_github_app_reports_missing_command() -> None:
    assert BASH is not None
    result = subprocess.run(
        [BASH, str(ROOT / "with_github_app.sh")],
        text=True,
        capture_output=True,
    )
    assert result.returncode == 2
    assert "Usage:" in result.stderr


def test_open_pr_bot_wraps_the_guarded_helper() -> None:
    text = (ROOT / "open_pr_bot.sh").read_text(encoding="utf-8")
    assert "with_github_app.sh" in text
    assert "scripts/open_pr.sh" in text
    assert "GH_TOKEN=" not in text


def test_docs_and_gitignore_cover_private_keys() -> None:
    docs = (ROOT / "docs" / "GITHUB_APP.md").read_text(encoding="utf-8")
    assert "open_pr_bot.sh" in docs
    assert "setup_github_app_key.py" in docs
    assert "gh auth setup-git" in docs
    assert "*.pem" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "*.key" in (ROOT / ".gitignore").read_text(encoding="utf-8")
