import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from ggdeals_mcp_lobster.cache import Cache, CacheHit, default_cache_path


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_put_get_roundtrip(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "sub" / "c.sqlite3")
    value = {"a": [1, 2, {"b": "x"}], "price": "9.99"}
    cache.put("gg", "prices", "us", "123", value)
    assert cache.get("gg", "prices", "us", "123", ttl=3600) == CacheHit(value)
    assert cache.get("gg", "prices", "us", "other", ttl=3600) is None
    assert cache.size_bytes() > 0


def test_expired_entry_is_miss(tmp_path: Path) -> None:
    clock = FakeClock()
    cache = Cache(tmp_path / "c.sqlite3", clock=clock)
    cache.put("gg", "prices", "us", "1", {"x": 1})
    clock.now += 3600
    assert cache.get("gg", "prices", "us", "1", ttl=3600) is not None
    clock.now += 1
    assert cache.get("gg", "prices", "us", "1", ttl=3600) is None


def test_huge_ttl_is_a_hit(tmp_path: Path) -> None:
    clock = FakeClock()
    cache = Cache(tmp_path / "c.sqlite3", clock=clock)
    cache.put("playnite", "details", "-", "map", {"g": 1})
    clock.now += 100_000_000
    assert cache.get("playnite", "details", "-", "map", ttl=10**9) == CacheHit({"g": 1})


def test_put_overwrites(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "c.sqlite3")
    cache.put("gg", "prices", "us", "1", 1)
    cache.put("gg", "prices", "us", "1", 2)
    assert cache.get("gg", "prices", "us", "1", ttl=60) == CacheHit(2)


def test_cached_null_is_a_hit(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "c.sqlite3")
    cache.put("gg", "prices", "us", "1", None)
    assert cache.get("gg", "prices", "us", "1", ttl=60) == CacheHit(None)


def test_wal_mode_enabled(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "c.sqlite3")
    cache.put("gg", "prices", "us", "1", 1)
    with closing(sqlite3.connect(cache.path)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_unwritable_path_degrades_to_miss(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    directory = tmp_path / "adir"
    directory.mkdir()
    cache = Cache(directory)
    with caplog.at_level(logging.WARNING):
        cache.put("gg", "prices", "us", "1", {"x": 1})
        assert cache.get("gg", "prices", "us", "1", ttl=60) is None
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert cache.size_bytes() >= 0


def test_two_instances_share_file(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite3"
    Cache(path).put("gg", "prices", "us", "1", {"x": 1})
    assert Cache(path).get("gg", "prices", "us", "1", ttl=60) == CacheHit({"x": 1})


def test_default_cache_path_name() -> None:
    path = default_cache_path()
    assert path.name == "cache.sqlite3"
    assert "ggdeals-mcp-lobster" in str(path)
