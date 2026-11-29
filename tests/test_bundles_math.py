from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from ggdeals_mcp_lobster.bundles_math import (
    bundle_status,
    cheapest_tier_with,
    is_active,
    ordered_tiers,
    per_game_cost,
    slug_from_url,
    tier_games,
)
from ggdeals_mcp_lobster.models import Bundle

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def g(n: str) -> dict:
    return {"title": n.upper(), "url": f"https://gg.deals/game/{n}/"}


def tier(price: str, games: list, count: int | None = None) -> dict:
    return {"price": price, "currency": "USD", "gamesCount": count, "games": games}


def make(tiers: list, date_from="2026-11-01 00:00:00", date_to=None) -> Bundle:
    return Bundle.model_validate(
        {
            "title": "B",
            "url": None,
            "dateFrom": date_from,
            "dateTo": date_to,
            "tiers": tiers,
        }
    )


def test_active_window():
    assert bundle_status(make([], date_to=None), NOW) == "active"
    assert is_active(make([], date_to="2026-12-01 00:00:00"), NOW)
    assert bundle_status(make([], date_from="2026-12-01 00:00:00"), NOW) == "upcoming"
    assert bundle_status(make([], date_to="2026-11-20 00:00:00"), NOW) == "ended"
    assert bundle_status(make([], date_to="2026-11-28 12:00:00"), NOW) == "ended"
    assert not is_active(make([], date_to="2026-11-20 00:00:00"), NOW)


def test_bundle_status_is_utc():
    b = make([], date_from="2026-12-01 03:00:00")
    # America/Chicago is UTC-6 (CST) on this date; a fixed offset avoids needing tzdata on Windows.
    now = datetime(2026, 11, 30, 22, 0, tzinfo=timezone(timedelta(hours=-6)))
    assert bundle_status(b, now) == "active"
    with pytest.raises(ValueError):
        bundle_status(b, datetime(2026, 11, 30, 22, 0))


def test_union_rule_cumulative_and_additive_agree():
    cumulative = make(
        [
            tier("10", [g("a"), g("b"), g("c")]),
            tier("1", [g("a")]),
            tier("5", [g("a"), g("b")]),
        ]
    )
    additive = make(
        [
            tier("1", [g("a")]),
            tier("5", [g("b")]),
            tier("10", [g("c")]),
        ]
    )
    assert [t.price for t in ordered_tiers(cumulative)] == [
        Decimal(1),
        Decimal(5),
        Decimal(10),
    ]
    for i in range(3):
        assert [x.url for x in tier_games(cumulative, i)] == [
            x.url for x in tier_games(additive, i)
        ]
    assert len(tier_games(additive, 2)) == 3


def test_byo_tier_uses_own_list_and_count():
    b = make([tier("9.99", [g("a"), g("b"), g("c"), g("d")], count=3)])
    assert len(tier_games(b, 0)) == 4
    assert per_game_cost(b, 0) == Decimal("3.33")


def test_per_game_cost():
    b = make([tier("1.00", [g("a")]), tier("5.00", [g("a"), g("b"), g("c")])])
    assert per_game_cost(b, 0) == Decimal("1.00")
    assert per_game_cost(b, 1) == Decimal("1.67")


def test_per_game_cost_zero_games_is_none():
    assert per_game_cost(make([tier("1.00", [])]), 0) is None
    assert per_game_cost(make([tier("1.00", [], count=0)]), 0) is None


def test_cheapest_tier_with():
    b = make([tier("5", [g("a"), g("b")]), tier("1", [g("a")])])
    assert cheapest_tier_with(b, "https://gg.deals/game/a/") == 0
    assert cheapest_tier_with(b, "https://gg.deals/game/b/") == 1
    assert cheapest_tier_with(b, "https://gg.deals/game/z/") is None


def test_slug_from_url_game_only():
    assert slug_from_url("https://gg.deals/game/half-life/") == "half-life"
    assert slug_from_url("https://gg.deals/game/half-life") == "half-life"
    assert slug_from_url("https://gg.deals/pack/some-pack/") is None
    assert slug_from_url("https://gg.deals/game/Half-Life/") == "half-life"
    assert slug_from_url("https://gg.deals/game/half,life/") is None
    assert slug_from_url("https://gg.deals/game/half_life/") is None
    assert slug_from_url("https://gg.deals/steam/app/10/") is None
    assert slug_from_url("https://example.com/game/x/") is None
    assert slug_from_url("https://gg.deals/game/a/b/") is None


def test_per_game_cost_rounds_half_up():
    b = make([tier("1.00", [g(c) for c in "abcdefgh"])])
    assert per_game_cost(b, 0) == Decimal("0.13")


def test_slug_from_url_rejects_trailing_newline():
    assert slug_from_url("https://gg.deals/game/x/\n") is None


def test_date_from_equal_now_is_active():
    assert bundle_status(make([], date_from="2026-11-28 12:00:00"), NOW) == "active"
