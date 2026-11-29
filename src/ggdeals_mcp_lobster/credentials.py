"""Secret and setting lookup: keyring, environment, then two .env files.

.env files are read with dotenv_values and never loaded into os.environ.
Values are never logged or included in exceptions.
"""

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import keyring
import platformdirs
from dotenv import dotenv_values

SERVICE = "ggdeals-mcp-lobster"
USERNAME = "api_key"
ENV_VAR = "GGDEALS_API_KEY"
PLAYNITE_USERNAME = "playnite_token"
PLAYNITE_TOKEN_ENV = "PLAYNITE_BRIDGE_TOKEN"
PLAYNITE_URL_ENV = "PLAYNITE_BRIDGE_URL"
STEAM_KEY_USERNAME = "steam_web_api_key"
STEAM_KEY_ENV = "STEAM_WEB_API_KEY"
STEAM_ID_ENV = "STEAM_ID"

KeySource = Literal["keyring", "env", "user_env_file", "cwd_env_file"]


@dataclass(frozen=True)
class KeyLookup:
    key: str | None = field(repr=False)
    source: KeySource | None
    user_env_path: Path


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _from_file(path: Path, name: str) -> str | None:
    try:
        if not path.is_file():
            return None
        return _clean(dotenv_values(path).get(name))
    except Exception:  # noqa: BLE001 - any failure means "try the next source"
        return None


def _user_env_path(config_dir: Path | None) -> Path:
    base = (
        config_dir
        if config_dir is not None
        else Path(platformdirs.user_config_dir(SERVICE, appauthor=False))
    )
    return base / ".env"


def find_secret(
    username: str,
    env_var: str,
    *,
    environ: Mapping[str, str] | None = None,
    config_dir: Path | None = None,
    cwd: Path | None = None,
    keyring_get: Callable[[str, str], str | None] | None = None,
) -> KeyLookup:
    user_env = _user_env_path(config_dir)
    getter = keyring_get if keyring_get is not None else keyring.get_password
    try:
        value = _clean(getter(SERVICE, username))
    except Exception:  # noqa: BLE001 - any failure means "try the next source"
        value = None
    if value:
        return KeyLookup(value, "keyring", user_env)

    env = os.environ if environ is None else environ
    value = _clean(env.get(env_var))
    if value:
        return KeyLookup(value, "env", user_env)

    value = _from_file(user_env, env_var)
    if value:
        return KeyLookup(value, "user_env_file", user_env)

    cwd_env = (cwd if cwd is not None else Path.cwd()) / ".env"
    value = _from_file(cwd_env, env_var)
    if value:
        return KeyLookup(value, "cwd_env_file", user_env)

    return KeyLookup(None, None, user_env)


def find_api_key(**kw) -> KeyLookup:
    return find_secret(USERNAME, ENV_VAR, **kw)


def find_playnite_token(**kw) -> KeyLookup:
    return find_secret(PLAYNITE_USERNAME, PLAYNITE_TOKEN_ENV, **kw)


def find_steam_key(**kw) -> KeyLookup:
    return find_secret(STEAM_KEY_USERNAME, STEAM_KEY_ENV, **kw)


def find_setting(
    env_var: str,
    *,
    environ: Mapping[str, str] | None = None,
    config_dir: Path | None = None,
) -> str | None:
    env = os.environ if environ is None else environ
    value = _clean(env.get(env_var))
    if value:
        return value
    return _from_file(_user_env_path(config_dir), env_var)
