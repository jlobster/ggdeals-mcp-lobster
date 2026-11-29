"""Two-window quota ledger (100 records/min, 1000 records/hour) shared via SQLite.

The ledger counts every record against one budget, which errs on the safe side.
It fails safe: spend that could not be written stays in memory and is counted
and retried, and while the database is unreadable the last good totals plus this
process's spend since that read are used.
"""

import logging
import sqlite3
import threading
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

_HeaderRow = tuple[int | None, str | None, float]  # remaining, reset_raw, observed_at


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
        # Tools run in worker threads; every public method holds this lock.
        self._lock = threading.RLock()
        self._seq = 0
        # Every spend row this process recorded in the last hour: (ts, n, seq).
        self._spend: list[tuple[float, int, int]] = []
        # Rows not yet written to the DB: (ts, n). Flushed on the next good write.
        self._pending: list[tuple[float, int]] = []
        # Last header this process observed, and whether the DB still lacks it.
        self._header: tuple[int | None, int | None, str | None, float] | None = None
        self._header_pending = False
        # Last good DB read: (minute_spent, hour_spent, header_row, read_at, seq).
        self._last_good: tuple[int, int, _HeaderRow | None, float, int] | None = None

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

    def _prune_memory(self, now: float) -> None:
        self._spend = [r for r in self._spend if now - r[0] < _HOUR_S]
        self._pending = [r for r in self._pending if now - r[0] < _HOUR_S]

    def _add_local(self, now: float, n: int) -> None:
        self._seq += 1
        self._spend.append((now, n, self._seq))

    def _flush_pending(self, conn: sqlite3.Connection) -> None:
        """Insert unpersisted rows; the caller commits, then clears _pending."""
        if self._pending:
            conn.executemany(
                "INSERT INTO quota_spend (ts, n) VALUES (?, ?)", self._pending
            )

    def record(self, n: int) -> None:
        with self._lock:
            return self._record_unlocked(n)

    def _record_unlocked(self, n: int) -> None:
        now = self._clock()
        self._prune_memory(now)
        self._add_local(now, n)
        try:
            with closing(self._connect()) as conn:
                conn.execute("DELETE FROM quota_spend WHERE ts <= ?", (now - _HOUR_S,))
                self._flush_pending(conn)
                conn.execute("INSERT INTO quota_spend (ts, n) VALUES (?, ?)", (now, n))
                conn.commit()
            self._pending = []
        except (sqlite3.Error, OSError) as exc:
            self._pending.append((now, n))
            logger.warning(
                "quota write failed (%s); counting in memory", type(exc).__name__
            )

    def observe(
        self, limit: int | None, remaining: int | None, reset_raw: str | None
    ) -> None:
        with self._lock:
            self._observe_unlocked(limit, remaining, reset_raw)

    def _observe_unlocked(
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
            self._header_pending = False
        except (sqlite3.Error, OSError) as exc:
            self._header_pending = True
            logger.warning(
                "quota header write failed (%s); keeping in memory",
                type(exc).__name__,
            )

    def _fresh_header(
        self, db_header: _HeaderRow | None, now: float
    ) -> tuple[int | None, str | None]:
        """Newest known header, or none unless observed in the last 60 s."""
        best = db_header
        mem = self._header
        if (
            mem is not None
            and self._header_pending
            and (best is None or mem[3] >= best[2])
        ):
            best = (mem[1], mem[2], mem[3])
        if best is not None and now - best[2] < _MINUTE_S:
            return best[0], best[1]
        return None, None

    def _totals(
        self, conn: sqlite3.Connection | None, now: float, *, add_pending: bool = True
    ) -> tuple[int, int, int | None, str | None]:
        """Return (minute_spent, hour_spent, header_remaining, header_reset_raw).

        With a connection, read the DB (plus unpersisted rows when add_pending).
        Without one, use the last good totals plus local spend since that read, or
        local spend alone if there has never been a good read.
        """
        self._prune_memory(now)
        if conn is not None:
            minute_spent, hour_spent = conn.execute(
                "SELECT "
                "COALESCE(SUM(CASE WHEN ts > ? THEN n ELSE 0 END), 0), "
                "COALESCE(SUM(n), 0) FROM quota_spend WHERE ts > ?",
                (now - _MINUTE_S, now - _HOUR_S),
            ).fetchone()
            header = conn.execute(
                "SELECT remaining, reset_raw, observed_at FROM quota_header WHERE id=1"
            ).fetchone()
            if add_pending:
                minute_spent += sum(c for t, c in self._pending if now - t < _MINUTE_S)
                hour_spent += sum(c for _, c in self._pending)
            self._last_good = (minute_spent, hour_spent, header, now, self._seq)
            remaining, reset_raw = self._fresh_header(header, now)
            return minute_spent, hour_spent, remaining, reset_raw
        good = self._last_good
        if good is None:
            minute_spent = sum(c for t, c, _ in self._spend if now - t < _MINUTE_S)
            hour_spent = sum(c for _, c, _ in self._spend)
            remaining, reset_raw = self._fresh_header(None, now)
            return minute_spent, hour_spent, remaining, reset_raw
        good_minute, good_hour, good_header, read_at, good_seq = good
        # Last good totals count until their whole window has passed.
        minute_spent = good_minute if now - read_at < _MINUTE_S else 0
        hour_spent = good_hour if now - read_at < _HOUR_S else 0
        for t, c, seq in self._spend:
            if seq > good_seq:
                hour_spent += c
                if now - t < _MINUTE_S:
                    minute_spent += c
        remaining, reset_raw = self._fresh_header(good_header, now)
        return minute_spent, hour_spent, remaining, reset_raw

    @staticmethod
    def _build(totals: tuple[int, int, int | None, str | None]) -> QuotaSnapshot:
        minute_spent, hour_spent, header_remaining, reset_raw = totals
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

    def snapshot(self) -> QuotaSnapshot:
        with self._lock:
            return self._snapshot_unlocked()

    def _snapshot_unlocked(self) -> QuotaSnapshot:
        now = self._clock()
        try:
            with closing(self._connect()) as conn:
                return self._build(self._totals(conn, now))
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "quota read failed (%s); using last known counts", type(exc).__name__
            )
        return self._build(self._totals(None, now))

    def available(self) -> int:
        return self.snapshot().available

    def reserve(self, n: int) -> int:
        with self._lock:
            return self._reserve_unlocked(n)

    def _reserve_unlocked(self, n: int) -> int:
        """Atomically grant min(n, available) records and count them as spent."""
        if n <= 0:
            return 0
        now = self._clock()
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM quota_spend WHERE ts <= ?", (now - _HOUR_S,))
                self._flush_pending(conn)
                # Flushed rows are in the DB totals, so do not add them again.
                totals = self._totals(conn, now, add_pending=False)
                granted = min(n, self._build(totals).available)
                if granted > 0:
                    conn.execute(
                        "INSERT INTO quota_spend (ts, n) VALUES (?, ?)", (now, granted)
                    )
                conn.commit()
            self._pending = []
            if granted > 0:
                self._add_local(now, granted)
            return granted
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "quota reserve failed (%s); granting from fallback state",
                type(exc).__name__,
            )
        granted = min(n, self._build(self._totals(None, now)).available)
        if granted > 0:
            self._add_local(now, granted)
            self._pending.append((now, granted))
        return granted
