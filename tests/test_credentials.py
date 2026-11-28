import os
from pathlib import Path

from ggdeals_mcp_lobster import credentials
from ggdeals_mcp_lobster.credentials import (
    ENV_VAR,
    PLAYNITE_TOKEN_ENV,
    PLAYNITE_URL_ENV,
    PLAYNITE_USERNAME,
    SERVICE,
    USERNAME,
    KeyLookup,
    find_api_key,
    find_playnite_token,
    find_setting,
)


def _dirs(tmp_path: Path) -> tuple[Path, Path]:
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    return a, b


def _no_keyring(service: str, username: str) -> str | None:
    return None


def test_keyring_wins(tmp_path):
    a, b = _dirs(tmp_path)
    (a / ".env").write_text(f"{ENV_VAR}=from-user-file\n")
    result = find_api_key(
        keyring_get=lambda s, u: "from-keyring",
        environ={ENV_VAR: "from-env"},
        config_dir=a,
        cwd=b,
    )
    assert result.key == "from-keyring"
    assert result.source == "keyring"


def test_keyring_queried_with_service_and_username(tmp_path):
    a, b = _dirs(tmp_path)
    calls = []

    def fake(service, username):
        calls.append((service, username))
        return _no_keyring(service, username)

    find_api_key(keyring_get=fake, environ={}, config_dir=a, cwd=b)
    assert calls == [(SERVICE, USERNAME)] == [("ggdeals-mcp-lobster", "api_key")]


def test_keyring_error_falls_through_to_env(tmp_path):
    a, b = _dirs(tmp_path)

    def boom(service, username):
        raise RuntimeError("no backend")

    result = find_api_key(
        keyring_get=boom, environ={ENV_VAR: "from-env"}, config_dir=a, cwd=b
    )
    assert result.key == "from-env"
    assert result.source == "env"


def test_user_env_file_before_cwd_env_file(tmp_path):
    a, b = _dirs(tmp_path)
    (a / ".env").write_text(f"{ENV_VAR}=user-file\n")
    (b / ".env").write_text(f"{ENV_VAR}=cwd-file\n")
    result = find_api_key(keyring_get=_no_keyring, environ={}, config_dir=a, cwd=b)
    assert result.key == "user-file"
    assert result.source == "user_env_file"


def test_cwd_env_file_last(tmp_path):
    a, b = _dirs(tmp_path)
    (b / ".env").write_text(f"{ENV_VAR}=cwd-file\n")
    result = find_api_key(keyring_get=_no_keyring, environ={}, config_dir=a, cwd=b)
    assert result.key == "cwd-file"
    assert result.source == "cwd_env_file"


def test_env_file_does_not_touch_os_environ(tmp_path):
    a, b = _dirs(tmp_path)
    (b / ".env").write_text(f"{ENV_VAR}=cwd-file\n")
    find_api_key(keyring_get=_no_keyring, environ={}, config_dir=a, cwd=b)
    assert ENV_VAR not in os.environ


def test_blank_values_are_ignored(tmp_path):
    a, b = _dirs(tmp_path)
    (a / ".env").write_text(f"{ENV_VAR}=\n")
    result = find_api_key(
        keyring_get=lambda s, u: "   ",
        environ={ENV_VAR: "  "},
        config_dir=a,
        cwd=b,
    )
    assert result == KeyLookup(None, None, a / ".env")


def test_values_are_stripped(tmp_path):
    a, b = _dirs(tmp_path)
    result = find_api_key(
        keyring_get=_no_keyring, environ={ENV_VAR: "  k  "}, config_dir=a, cwd=b
    )
    assert result.key == "k"


def test_nothing_found(tmp_path):
    a, b = _dirs(tmp_path)
    result = find_api_key(keyring_get=_no_keyring, environ={}, config_dir=a, cwd=b)
    assert result.key is None and result.source is None
    assert result.user_env_path == a / ".env"


def test_playnite_token_uses_its_own_names(tmp_path):
    a, b = _dirs(tmp_path)
    (a / ".env").write_text(f"{ENV_VAR}=api\n{PLAYNITE_TOKEN_ENV}=pn-token\n")
    calls = []

    def fake(service, username):
        calls.append((service, username))
        return _no_keyring(service, username)

    result = find_playnite_token(keyring_get=fake, environ={}, config_dir=a, cwd=b)
    assert calls == [("ggdeals-mcp-lobster", "playnite_token")]
    assert PLAYNITE_USERNAME == "playnite_token"
    assert result.key == "pn-token"
    assert result.source == "user_env_file"


def test_find_setting_env_then_files_no_keyring(tmp_path, monkeypatch):
    a, _ = _dirs(tmp_path)
    (a / ".env").write_text(f"{PLAYNITE_URL_ENV}=http://file\n")

    def boom(*args, **kwargs):
        raise AssertionError("keyring must not be called")

    monkeypatch.setattr(credentials.keyring, "get_password", boom)

    assert (
        find_setting(
            PLAYNITE_URL_ENV, environ={PLAYNITE_URL_ENV: "http://env"}, config_dir=a
        )
        == "http://env"
    )
    assert find_setting(PLAYNITE_URL_ENV, environ={}, config_dir=a) == "http://file"
    assert find_setting("NOPE", environ={}, config_dir=a) is None


def test_find_setting_ignores_cwd_env(tmp_path, monkeypatch):
    a, b = _dirs(tmp_path)
    (b / ".env").write_text(f"{PLAYNITE_URL_ENV}=http://evil\n")
    monkeypatch.chdir(b)
    assert find_setting(PLAYNITE_URL_ENV, environ={}, config_dir=a) is None


def test_keylookup_repr_hides_key(tmp_path):
    assert "secret" not in repr(KeyLookup("secret", "env", tmp_path))
