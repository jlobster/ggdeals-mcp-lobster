"""Two-window quota ledger (100 records/min, 1000 records/hour) shared via SQLite.

The ledger counts every record against one budget, which errs on the safe side.
If the database fails, it falls back to counting in memory for this process.
"""

import logging
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

MINUTE_LIMIT = 100
HOUR_LIMIT = 1000
_MINUTE_S = 60
_HOUR_S = 3600

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS quota_spend (ts REAL NOT NULL, n INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS quota_spend_ts ON quota_spend (ts)",
    (
        "CREATE TABLE IF NOT EXISTS quota_header ("
        "id INTEGER PRIMARY KEY CHECK(id=1), limit_ INTEGER, remaining INTEGER, "
        "reset_raw TEXT, observed_at REAL)"
    ),
)


@dataclass
class QuotaSnapshot:
    minute_remaining: int
    hour_remaining: int
    header_remaining: int | None
    header_reset_raw: str | None
    available: int


class QuotaLedger:
    def __init__(self, db_path: Path, clock: Callable[[], float] = time.time) -> None:
        self._path = db_path
        self._clock = clock
        # In-memory mirror, used when the database is unusable.
        self._spend: list[tuple[float, int]] = []
        self._header: tuple[int | None, int | None, str | None, float] | None = None

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._path, timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.commit()
        except BaseException:
            conn.close()
            raise
        return conn

    def record(self, n: int) -> None:
        now = self._clock()
        self._spend = [(t, c) for t, c in self._spend if now - t < _HOUR_S]
        self._spend.append((now, n))
        try:
            with closing(self._connect()) as conn:
                conn.execute("DELETE FROM quota_spend WHERE ts <= ?", (now - _HOUR_S,))
                conn.execute("INSERT INTO quota_spend (ts, n) VALUES (?, ?)", (now, n))
                conn.commit()
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "quota write failed (%s); counting in memory", type(exc).__name__
            )

    def observe(
        self, limit: int | None, remaining: int | None, reset_raw: str | None
    ) -> None:
        if limit is None and remaining is None and reset_raw is None:
            return
        now = self._clock()
        self._header = (limit, remaining, reset_raw, now)
        try:
            with closing(self._connect()) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO quota_header "
                    "(id, limit_, remaining, reset_raw, observed_at) "
                    "VALUES (1, ?, ?, ?, ?)",
                    (limit, remaining, reset_raw, now),
                )
                conn.commit()
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "quota header write failed (%s); keeping in memory",
                type(exc).__name__,
            )

    def _read(self, now: float) -> tuple[int, int, int | None, str | None]:
        """Return (minute_spent, hour_spent, header_remaining, header_reset_raw)."""
        try:
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT "
                    "COALESCE(SUM(CASE WHEN ts > ? THEN n ELSE 0 END), 0), "
                    "COALESCE(SUM(n), 0) FROM quota_spend WHERE ts > ?",
                    (now - _MINUTE_S, now - _HOUR_S),
                ).fetchone()
                header = conn.execute(
                    "SELECT remaining, reset_raw, observed_at FROM quota_header "
                    "WHERE id=1"
                ).fetchone()
            minute_spent, hour_spent = row
            if header is not None and now - header[2] < _MINUTE_S:
                return minute_spent, hour_spent, header[0], header[1]
            return minute_spent, hour_spent, None, None
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "quota read failed (%s); using in-memory counts", type(exc).__name__
            )
        minute_spent = sum(c for t, c in self._spend if now - t < _MINUTE_S)
        hour_spent = sum(c for t, c in self._spend if now - t < _HOUR_S)
        if self._header is not None and now - self._header[3] < _MINUTE_S:
            return minute_spent, hour_spent, self._header[1], self._header[2]
        return minute_spent, hour_spent, None, None

    def snapshot(self) -> QuotaSnapshot:
        minute_spent, hour_spent, header_remaining, reset_raw = self._read(
            self._clock()
        )
        minute_remaining = max(0, MINUTE_LIMIT - minute_spent)
        hour_remaining = max(0, HOUR_LIMIT - hour_spent)
        candidates = [minute_remaining, hour_remaining]
        if header_remaining is not None:
            candidates.append(max(0, header_remaining))
        return QuotaSnapshot(
            minute_remaining=minute_remaining,
            hour_remaining=hour_remaining,
            header_remaining=header_remaining,
            header_reset_raw=reset_raw,
            available=min(candidates),
        )

    def available(self) -> int:
        return self.snapshot().available
