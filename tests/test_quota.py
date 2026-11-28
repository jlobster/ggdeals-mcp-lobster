from pathlib import Path

from ggdeals_mcp_lobster.quota import (
    HOUR_LIMIT,
    MINUTE_LIMIT,
    QuotaLedger,
    QuotaSnapshot,
)


class FakeClock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_limits() -> None:
    assert MINUTE_LIMIT == 100
    assert HOUR_LIMIT == 1000


def test_minute_window_rolls_off(tmp_path: Path) -> None:
    clock = FakeClock()
    ledger = QuotaLedger(tmp_path / "q.sqlite3", clock=clock)
    assert ledger.available() == 100
    ledger.record(100)
    assert ledger.available() == 0
    clock.advance(61)
    assert ledger.available() == 100


def test_hour_window_caps(tmp_path: Path) -> None:
    clock = FakeClock()
    ledger = QuotaLedger(tmp_path / "q.sqlite3", clock=clock)
    for _ in range(10):
        ledger.record(100)
        clock.advance(6 * 60 - 1)
    clock.advance(1)
    # Last record was 6 min ago, first was 54 min + ... still inside the hour.
    snap = ledger.snapshot()
    assert snap.minute_remaining == 100
    assert snap.hour_remaining == 0
    assert ledger.available() == 0
    clock.advance(3600)
    assert ledger.available() == 100


def test_header_remaining_tightens_when_fresh(tmp_path: Path) -> None:
    clock = FakeClock()
    ledger = QuotaLedger(tmp_path / "q.sqlite3", clock=clock)
    ledger.observe(100, 7, "123")
    assert ledger.available() == 7
    snap = ledger.snapshot()
    assert isinstance(snap, QuotaSnapshot)
    assert snap.header_remaining == 7
    assert snap.available == 7
    clock.advance(61)
    assert ledger.available() == 100
    assert ledger.snapshot().header_remaining is None


def test_shared_across_instances(tmp_path: Path) -> None:
    clock = FakeClock()
    path = tmp_path / "q.sqlite3"
    first = QuotaLedger(path, clock=clock)
    second = QuotaLedger(path, clock=clock)
    first.record(40)
    assert second.available() == 60
    second.observe(100, 5, "999")
    assert first.available() == 5


def test_reset_raw_kept_verbatim(tmp_path: Path) -> None:
    clock = FakeClock()
    ledger = QuotaLedger(tmp_path / "q.sqlite3", clock=clock)
    ledger.observe(100, 50, "1764374400")
    assert ledger.snapshot().header_reset_raw == "1764374400"
    ledger.observe(100, 50, "not-a-number ")
    assert ledger.snapshot().header_reset_raw == "not-a-number "


def test_observe_with_missing_values_ignored(tmp_path: Path) -> None:
    clock = FakeClock()
    ledger = QuotaLedger(tmp_path / "q.sqlite3", clock=clock)
    ledger.observe(None, None, None)
    assert ledger.available() == 100
    assert ledger.snapshot().header_remaining is None


def test_old_rows_pruned_on_record(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    clock = FakeClock()
    path = tmp_path / "q.sqlite3"
    ledger = QuotaLedger(path, clock=clock)
    ledger.record(5)
    clock.advance(3601)
    ledger.record(1)
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute("SELECT n FROM quota_spend").fetchall()
    assert rows == [(1,)]


def test_falls_back_to_memory_when_db_unusable(tmp_path: Path) -> None:
    clock = FakeClock()
    # A directory where the file should be makes every connect fail.
    bad = tmp_path / "dir"
    bad.mkdir()
    ledger = QuotaLedger(bad, clock=clock)
    ledger.record(30)
    ledger.observe(100, 20, "1")
    assert ledger.available() == 20
    clock.advance(61)
    snap = ledger.snapshot()
    assert snap.minute_remaining == 100
    assert snap.hour_remaining == 970
    assert snap.available == 100
