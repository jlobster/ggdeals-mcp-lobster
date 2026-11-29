import json
from datetime import UTC, timedelta
from decimal import Decimal
from pathlib import Path

from ggdeals_mcp_lobster.models import (
    Bundle,
    GameBundles,
    GamePrices,
    ResultMeta,
)

FIX = Path(__file__).parent / "fixtures" / "ggdeals"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_prices_parse_as_decimal_not_float() -> None:
    raw = load("prices_by_app.json")["data"]["1001"]
    p = GamePrices.model_validate(raw)
    assert p.current_retail == Decimal("15.35")
    assert isinstance(p.current_retail, Decimal)
    assert isinstance(p.historical_keyshops, Decimal)
    assert p.currency == "USD"
    assert p.title == "Example Quest"


def test_null_keyshop_stays_none() -> None:
    p = GamePrices.model_validate(load("prices_by_app.json")["data"]["1002"])
    assert p.current_keyshops is None
    assert p.historical_keyshops is None


def test_null_item_parses_as_none() -> None:
    data = load("prices_by_app.json")["data"]
    parsed = {
        k: (GamePrices.model_validate(v) if v is not None else None)
        for k, v in data.items()
    }
    assert parsed["1"] is None
    assert parsed["1001"] is not None


def test_bundle_dates_are_utc() -> None:
    raw = load("bundles_by_app.json")["data"]["1001"]
    gb = GameBundles.model_validate(raw)
    b = gb.bundles[0]
    assert b.date_from.utcoffset() == timedelta(0)
    assert b.date_from.tzinfo == UTC
    assert (b.date_from.year, b.date_from.hour) == (2026, 17)
    assert b.date_to is not None and b.date_to.tzinfo == UTC


def test_bundle_nullable_fields_and_build_your_own() -> None:
    gb = GameBundles.model_validate(load("bundles_by_app.json")["data"]["1001"])
    std, byo = gb.bundles
    assert std.tiers[0].games_count is None
    assert std.tiers[1].price == Decimal("5.00")
    assert byo.url is None and byo.date_to is None
    assert byo.tiers[0].games_count == 3


def test_active_page_bundles_parse() -> None:
    page = load("active_page1.json")["data"]
    bundles = [Bundle.model_validate(b) for b in page["bundles"]]
    assert bundles[1].tiers == []
    assert "key=FAKEKEY" in page["next"]


def test_result_meta_defaults() -> None:
    m = ResultMeta()
    assert m.region == "us"
    assert m.records_spent == 0 and m.quota_remaining is None
    assert m.quota_limited is False and m.reset_at is None
