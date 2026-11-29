from pathlib import Path

import pytest

from ggdeals_mcp_lobster import context
from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.context import AppContext, build_context
from ggdeals_mcp_lobster.credentials import KeyLookup
from ggdeals_mcp_lobster.errors import ToolError
from ggdeals_mcp_lobster.ggdeals import GGDealsClient
from ggdeals_mcp_lobster.quota import QuotaLedger
from ggdeals_mcp_lobster.steam import SteamClient


def make(tmp_path, key):
    cache = Cache(tmp_path / "c.sqlite3")
    lookup = KeyLookup(key, "env" if key else None, tmp_path / "cfg" / ".env")
    return AppContext(SteamClient(cache), cache, QuotaLedger(cache.path), lookup)


def test_missing_key_error_names_setup_paths(tmp_path):
    ctx = make(tmp_path, None)
    with pytest.raises(ToolError) as exc:
        _ = ctx.gg
    assert exc.value.code == "MISSING_API_KEY"
    msg = exc.value.message
    assert "keyring set ggdeals-mcp-lobster api_key" in msg
    assert "GGDEALS_API_KEY" in msg
    assert str(tmp_path / "cfg" / ".env") in msg


def test_gg_is_built_once_and_key_never_in_repr(tmp_path):
    ctx = make(tmp_path, "sekrit-key-123")
    assert isinstance(ctx.gg, GGDealsClient)
    assert ctx.gg is ctx.gg
    assert "sekrit-key-123" not in repr(ctx)


def test_build_context_uses_injected_lookup_and_makes_no_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "Cache", lambda: Cache(tmp_path / "c.sqlite3"))
    monkeypatch.setattr(
        context, "find_api_key", lambda: KeyLookup(None, None, Path(tmp_path) / ".env")
    )
    monkeypatch.setattr(context, "find_setting", lambda name, **kw: None)
    ctx = build_context()
    assert ctx.cache.path == tmp_path / "c.sqlite3"
    assert ctx.quota is not None and ctx.key.key is None


def test_context_without_playnite_settings_is_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "Cache", lambda: Cache(tmp_path / "c.sqlite3"))
    monkeypatch.setattr(
        context, "find_api_key", lambda: KeyLookup(None, None, Path(tmp_path) / ".env")
    )
    monkeypatch.setattr(context, "find_setting", lambda name, **kw: None)

    def no_keyring():
        raise AssertionError("the token is not looked up without a URL")

    monkeypatch.setattr(context, "find_playnite_token", no_keyring)
    ctx = build_context()
    assert ctx.owned.configured is False


def test_context_with_playnite_settings_is_configured(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "Cache", lambda: Cache(tmp_path / "c.sqlite3"))
    monkeypatch.setattr(
        context, "find_api_key", lambda: KeyLookup(None, None, Path(tmp_path) / ".env")
    )
    monkeypatch.setattr(context, "find_setting", lambda name, **kw: "http://pn.test")
    monkeypatch.setattr(
        context,
        "find_playnite_token",
        lambda: KeyLookup("tok-123", "env", Path(tmp_path) / ".env"),
    )
    ctx = build_context()
    assert ctx.owned.configured is True
    assert "tok-123" not in repr(ctx) and "pn.test" not in repr(ctx)


def test_gg_is_built_once_under_concurrent_first_use(tmp_path, monkeypatch):
    import threading
    import time

    built = []
    real = context.GGDealsClient

    def slow(*args, **kwargs):
        time.sleep(0.05)  # widen the race window
        client = real(*args, **kwargs)
        built.append(client)
        return client

    monkeypatch.setattr(context, "GGDealsClient", slow)
    ctx = make(tmp_path, "sekrit-key-123")
    seen = []
    threads = [threading.Thread(target=lambda: seen.append(ctx.gg)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(built) == 1
    assert len({id(c) for c in seen}) == 1 and len(seen) == 8
