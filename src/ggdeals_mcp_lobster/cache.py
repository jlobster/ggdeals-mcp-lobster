"""SQLite disk cache with TTL. Any cache failure degrades to a miss."""

import json
import logging
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import platformdirs

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    source TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    region TEXT NOT NULL,
    item_id TEXT NOT NULL,
    value_json TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (source, endpoint, region, item_id)
)
"""


@dataclass
class CacheHit:
    """A cache hit; wraps the value so a cached None is distinguishable from a miss."""

    value: Any


def default_cache_path() -> Path:
    return (
        Path(platformdirs.user_cache_dir("ggdeals-mcp-lobster", appauthor=False))
        / "cache.sqlite3"
    )


class Cache:
    def __init__(
        self,
        path: Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = path if path is not None else default_cache_path()
        self._clock = clock

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(_SCHEMA)
            conn.commit()
        except BaseException:
            conn.close()
            raise
        return conn

    def get(
        self, source: str, endpoint: str, region: str, item_id: str, ttl: int
    ) -> CacheHit | None:
        try:
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT value_json, fetched_at FROM cache "
                    "WHERE source=? AND endpoint=? AND region=? AND item_id=?",
                    (source, endpoint, region, item_id),
                ).fetchone()
            if row is None or self._clock() - row[1] > ttl:
                return None
            return CacheHit(json.loads(row[0]))
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.warning(
                "cache read failed (%s); treating as miss", type(exc).__name__
            )
            return None

    def put(
        self, source: str, endpoint: str, region: str, item_id: str, value: Any
    ) -> None:
        try:
            payload = json.dumps(value)
            with closing(self._connect()) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO cache "
                    "(source, endpoint, region, item_id, value_json, fetched_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (source, endpoint, region, item_id, payload, self._clock()),
                )
                conn.commit()
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            logger.warning("cache write failed (%s); skipping", type(exc).__name__)

    def size_bytes(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0
