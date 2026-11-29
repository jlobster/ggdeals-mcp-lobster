import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import httpx2
import pytest
from conftest import mock_http

from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.context import AppContext
from ggdeals_mcp_lobster.credentials import KeyLookup
from ggdeals_mcp_lobster.errors import ToolError
from ggdeals_mcp_lobster.gameref import parse_game
from ggdeals_mcp_lobster.ggdeals import GGDealsClient
from ggdeals_mcp_lobster.owned import OwnedFlags
from ggdeals_mcp_lobster.quota import QuotaLedger
from ggdeals_mcp_lobster.steam import SteamClient
from ggdeals_mcp_lobster.workflows.bundles import (
    bundle_check,
    bundles_ending_soon,
    evaluate_bundle,
)

KEY = "FAKEKEY"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
HEADERS = {
    "x-ratelimit-limit": "100",
    "x-ratelimit-remaining": "90",
    "x-ratelimit-reset": "1795000000",
}


def game(title, slug):
    return {"title": title, "url": f"https://gg.deals/game/{slug}/"}


def tier(price, games, count=None):
    return {"price": price, "currency": "USD", "gamesCount": count, "games": games}


def bundle(title, to, tiers, start="2026-11-20 17:00:00"):
    return {
        "title": title,
        "url": f"https://gg.deals/news/{title.lower().replace(' ', '-')}/",
        "dateFrom": start,
        "dateTo": to,
        "tiers": tiers,
    }


def gp(title, slug, retail, keyshop):
    return {
        "title": title,
        "url": f"https://gg.deals/game/{slug}/",
        "prices": {
            "currentRetail": retail,
            "currentKeyshops": keyshop,
            "historicalRetail": "1.00",
            "historicalKeyshops": "1.00",
            "currency": "USD",
        },
    }


QUEST = game("Example Quest", "example-quest")
TINY = game("Tiny Game", "tiny-game")
RACER = game("Sample Racer", "sample-racer")


class World:
    def __init__(self):
        self.game_bundles = {
            "1001": {
                "title": "Example Quest",
                "url": "https://gg.deals/game/example-quest/",
                "bundles": [
                    bundle(
                        "Dated Bundle",
                        "2026-12-04 17:00:00",
                        [tier("1.00", [TINY]), tier("5.00", [TINY, QUEST])],
                    ),
                    bundle(
                        "Old Bundle",
                        "2026-06-01 17:00:00",
                        [tier("3.00", [QUEST])],
                        start="2026-05-20 17:00:00",
                    ),
                    bundle(
                        "Future Bundle",
                        "2026-12-30 17:00:00",
                        [tier("4.00", [QUEST])],
                        start="2026-12-20 17:00:00",
                    ),
                ],
            }
        }
        self.prices = {
            "by-steam-app-id": {
                "1001": gp("Example Quest", "example-quest", "15.35", "11.20")
            },
            "by-slug": {
                "tiny-game": gp("Tiny Game", "tiny-game", "10.00", None),
                "example-quest": gp("Example Quest", "example-quest", "15.00", "12.00"),
                "sample-racer": gp("Sample Racer", "sample-racer", "20.00", "18.00"),
                "no-price": gp("No Price", "no-price", None, None),
            },
        }
        self.active = [
            bundle("Active One", "2026-12-02 10:00:00", [tier("3.00", [TINY])]),
        ]
        self.active_status = 200
        self.requests: list[httpx2.Request] = []

    def gg(self, request):
        self.requests.append(request)
        path = request.url.path.rstrip("/")
        name = path.rsplit("/", 1)[-1]
        if path.endswith("bundles/active"):
            if self.active_status != 200:
                return httpx2.Response(self.active_status, headers=HEADERS, json={})
            # One bundle per page, so N bundles cost N records.
            offset = int(request.url.params.get("offset", "0"))
            more = offset + 1 < len(self.active)
            nxt = (
                f"https://api.gg.deals/v1/bundles/active/?key={KEY}"
                f"&cursor=c{offset + 1}&offset={offset + 1}"
            )
            data = {
                "previous": None,
                "next": nxt if more else None,
                "totalCount": len(self.active),
                "bundles": self.active[offset : offset + 1],
            }
            return httpx2.Response(
                200, json={"success": True, "data": data}, headers=HEADERS
            )
        raw = request.url.params.get("ids") or request.url.params.get("slugs")
        table = self.game_bundles if "/bundles/" in path else self.prices.get(name, {})
        data = {i: table.get(i) for i in raw.split(",")}
        return httpx2.Response(
            200, json={"success": True, "data": data}, headers=HEADERS
        )

    def paths(self, needle):
        return [r for r in self.requests if needle in r.url.path]


class FakeOwned:
    def __init__(self, titles=None, configured=True):
        self.configured = configured
        self.titles = set(titles or [])

    def flags(self, appid, title):
        return OwnedFlags(title in self.titles, False, [])


def make_ctx(tmp_path, world, owned=None):
    cache = Cache(tmp_path / "c.sqlite3")
    quota = QuotaLedger(cache.path)
    ctx = AppContext(
        steam=SteamClient(cache, http=mock_http(lambda r: httpx2.Response(404))),
        cache=cache,
        quota=quota,
        key=KeyLookup(KEY, "env", tmp_path / "cfg" / ".env"),
        owned=owned,
    )
    ctx._gg = GGDealsClient(KEY, cache, quota, http=mock_http(world.gg))
    return ctx


def two_pages(world):
    world.active = [
        bundle("Active One", "2026-12-02 10:00:00", [tier("3.00", [TINY])]),
        bundle("Active Three", "2026-12-10 10:00:00", [tier("8.00", [TINY, QUEST])]),
    ]


def undated(title):
    return bundle(title, None, [tier("2.00", [QUEST])], start="2026-11-01 08:00:00")


# -- bundle_check -----------------------------------------------------------


def test_bundle_check_active_vs_history(tmp_path):
    world = World()
    out = bundle_check(make_ctx(tmp_path, world), parse_game("1001"), now=NOW)
    assert out["game"]["title"] == "Example Quest"
    [row] = out["active"]
    assert row["bundle"]["title"] == "Dated Bundle"
    assert row["end_status"] == "scheduled"
    assert row["cheapest_tier_price"] == "5.00"
    assert row["cheapest_tier_index"] == 1
    assert row["per_game_cost"] == "2.50"
    assert row["ends"].startswith("2026-12-04T17:00:00")
    assert out["history"]["count"] == 1
    assert out["history"]["last_seen"].startswith("2026-06-01")
    assert out["history"]["cheapest_tier_ever"] == "3.00"
    json.dumps(out)


def test_bundle_check_compares_with_standalone_best(tmp_path):
    world = World()
    out = bundle_check(make_ctx(tmp_path, world), parse_game("1001"), now=NOW)
    assert out["active"][0]["vs_standalone"] == {
        "standalone_channel": "keyshop",
        "standalone_price": "11.20",
        "saving": "6.20",
    }
    out = bundle_check(
        make_ctx(tmp_path / "r", world), parse_game("1001"), "retail", now=NOW
    )
    assert out["active"][0]["vs_standalone"]["standalone_channel"] == "retail"
    assert out["active"][0]["vs_standalone"]["saving"] == "10.35"


def test_bundle_check_lists_upcoming_separately(tmp_path):
    world = World()
    out = bundle_check(make_ctx(tmp_path, world), parse_game("1001"), now=NOW)
    assert [u["bundle"]["title"] for u in out["upcoming"]] == ["Future Bundle"]
    assert out["upcoming"][0]["cheapest_tier_price"] == "4.00"
    assert out["upcoming"][0]["starts"].startswith("2026-12-20")
    assert "Future Bundle" not in [a["bundle"]["title"] for a in out["active"]]


def test_bundle_check_null_end_crosscheck(tmp_path):
    world = World()
    world.game_bundles["1001"]["bundles"] = [undated("Still Here"), undated("Gone")]
    world.active = [undated("still here")]
    ctx = make_ctx(tmp_path, world)
    calls = []
    real = ctx.gg.all_active
    ctx.gg.all_active = lambda: calls.append(1) or real()
    out = bundle_check(ctx, parse_game("1001"), now=NOW)
    assert len(calls) == 1
    statuses = {a["bundle"]["title"]: a["end_status"] for a in out["active"]}
    assert statuses == {"Still Here": "active", "Gone": "possibly_ended"}
    assert len(world.paths("bundles/active")) == 1


def test_bundle_check_no_crosscheck_when_all_dated(tmp_path):
    world = World()
    bundle_check(make_ctx(tmp_path, world), parse_game("1001"), now=NOW)
    assert world.paths("bundles/active") == []


@pytest.mark.parametrize("mode", ["rate_limited", "no_quota"])
def test_bundle_check_crosscheck_quota_short_is_end_unknown(tmp_path, mode):
    world = World()
    world.game_bundles["1001"]["bundles"] = [undated("Gone")]
    world.active = [undated("Gone")]
    world.active_status = 429 if mode == "rate_limited" else 200
    ctx = make_ctx(tmp_path, world)
    if mode == "no_quota":
        ctx.quota.reserve(ctx.quota.available() - 2)  # bundles + prices only
    out = bundle_check(ctx, parse_game("1001"), now=NOW)
    assert out["active"][0]["end_status"] == "end_unknown"
    assert out["meta"]["quota_limited"] is True
    assert out["active"][0]["cheapest_tier_price"] == "2.00"


@pytest.mark.parametrize("status", [500, 401])
def test_bundle_check_crosscheck_failure_degrades_to_end_unknown(tmp_path, status):
    world = World()
    world.game_bundles["1001"]["bundles"] = [undated("Gone")]
    world.active = [undated("Gone")]
    world.active_status = status
    out = bundle_check(make_ctx(tmp_path, world), parse_game("1001"), now=NOW)
    assert out["active"][0]["end_status"] == "end_unknown"
    assert out["active"][0]["cheapest_tier_price"] == "2.00"
    assert out["meta"]["quota_limited"] is False
    assert out["meta"]["cross_check_failed"] is True
    json.dumps(out)


def test_bundle_check_owned_in_tier(tmp_path):
    world = World()
    ctx = make_ctx(tmp_path, world, FakeOwned({"Tiny Game"}))
    out = bundle_check(ctx, parse_game("1001"), now=NOW)
    assert out["active"][0]["owned_in_tier"] == {"owned_on_steam": 1, "of": 2}
    off = bundle_check(
        make_ctx(tmp_path / "x", world, FakeOwned(configured=False)),
        parse_game("1001"),
        now=NOW,
    )
    assert "owned_in_tier" not in off["active"][0]


def test_bundle_check_unknown_game_is_not_found(tmp_path):
    world = World()
    with pytest.raises(ToolError) as exc:
        bundle_check(make_ctx(tmp_path, world), parse_game("1"), now=NOW)
    assert exc.value.code == "NOT_FOUND"


# -- bundles_ending_soon ----------------------------------------------------


def test_ending_soon_filters_window_and_price(tmp_path):
    world = World()
    world.active = [
        bundle("Later", "2026-12-20 10:00:00", [tier("2.00", [TINY])]),
        bundle("Soon Dear", "2026-12-02 10:00:00", [tier("9.00", [TINY])]),
        bundle("Soon Cheap", "2026-12-01 10:00:00", [tier("2.00", [TINY, QUEST])]),
        undated("No End"),
    ]
    out = bundles_ending_soon(make_ctx(tmp_path, world), now=NOW)
    assert [b["title"] for b in out["bundles"]] == ["Soon Cheap", "Soon Dear"]
    cheap = bundles_ending_soon(
        make_ctx(tmp_path / "c", world), max_tier_price=Decimal(5), now=NOW
    )
    assert [b["title"] for b in cheap["bundles"]] == ["Soon Cheap"]
    assert set(cheap["bundles"][0]) == {
        "title",
        "url",
        "ends",
        "cheapest_tier_price",
        "game_count",
        "currency",
    }
    assert cheap["bundles"][0]["game_count"] == 2


def test_ending_soon_spends_one_record_per_page(tmp_path):
    world = World()
    two_pages(world)
    out = bundles_ending_soon(make_ctx(tmp_path, world), days=30, now=NOW)
    assert [b["title"] for b in out["bundles"]] == ["Active One", "Active Three"]
    assert out["meta"]["records_spent"] == 2
    assert len(world.paths("bundles/active")) == 2


# -- evaluate_bundle --------------------------------------------------------


def evaluable(world):
    world.active = [
        bundle(
            "Value Pack",
            "2026-12-05 10:00:00",
            [
                tier("5.00", [TINY, QUEST]),
                tier("12.00", [RACER, game("Mystery", "no-price")]),
            ],
        )
    ]


def test_evaluate_bundle_value_and_discount(tmp_path):
    world = World()
    evaluable(world)
    out = evaluate_bundle(make_ctx(tmp_path, world), "value pack", now=NOW)
    t0, t1 = out["tiers"]
    assert t0["value_sum"] == "22.00"  # tiny 10.00 + quest best 12.00
    assert t0["discount_pct"] == "77.3"
    assert t0["game_count"] == 2 and t0["unpriced_games"] == []
    assert t1["game_count"] == 4
    # One game is unpriced: no full sum, no discount, only the priced part.
    assert t1["value_sum"] is None and t1["discount_pct"] is None
    assert t1["priced_value_sum"] == "40.00"
    assert t1["priced_games"] == "3 of 4"
    assert t1["value_basis"] == "partial: 1 of 4 games unpriced"
    assert t0["priced_value_sum"] == "22.00" and t0["priced_games"] == "2 of 2"
    assert t0["value_basis"] == "all games"
    assert [u["title"] for u in t1["unpriced_games"]] == ["Mystery"]
    assert "unowned_value_sum" not in t0 and "owned_games" not in t0
    assert out["meta"]["records_spent"] == 5  # 1 page + 4 slugs
    json.dumps(out)


def test_evaluate_bundle_respects_max_records(tmp_path):
    world = World()
    evaluable(world)
    out = evaluate_bundle(
        make_ctx(tmp_path, world), "Value Pack", max_records=2, now=NOW
    )
    t1 = out["tiers"][1]
    assert t1["value_sum"] is None and t1["discount_pct"] is None
    assert t1["priced_value_sum"] == "22.00"
    assert t1["priced_games"] == "2 of 4"
    assert "unpriced" in t1["value_basis"]
    reasons = {u["title"]: u["reason"] for u in t1["unpriced_games"]}
    assert reasons["Sample Racer"] == "beyond max_records"
    assert out["meta"]["records_spent"] == 3  # 1 page + 2 games
    out0 = evaluate_bundle(
        make_ctx(tmp_path / "z", world), "Value Pack", max_records=0, now=NOW
    )
    assert out0["tiers"][0]["value_sum"] is None
    assert out0["tiers"][0]["priced_value_sum"] is None
    assert out0["tiers"][0]["priced_games"] == "0 of 2"
    assert out0["tiers"][0]["discount_pct"] is None


def test_evaluate_bundle_ambiguous_title_lists_candidates(tmp_path):
    world = World()
    world.active = [
        bundle("Twin Pack", "2026-12-05 10:00:00", [tier("5.00", [TINY])]),
        bundle("Twin Plus", "2026-12-06 10:00:00", [tier("6.00", [TINY])]),
    ]
    with pytest.raises(ToolError) as exc:
        evaluate_bundle(make_ctx(tmp_path, world), "twin", now=NOW)
    assert exc.value.code == "NOT_FOUND"
    assert "Twin Pack" in exc.value.message and "Twin Plus" in exc.value.message


def test_evaluate_bundle_without_title_is_invalid_input(tmp_path):
    with pytest.raises(ToolError) as exc:
        evaluate_bundle(make_ctx(tmp_path, World()), None, now=NOW)
    assert exc.value.code == "INVALID_INPUT"
    assert "token" not in exc.value.message


def test_evaluate_bundle_not_found_points_to_ending_soon(tmp_path):
    with pytest.raises(ToolError) as exc:
        evaluate_bundle(make_ctx(tmp_path, World()), "Nope", now=NOW)
    assert "bundles_ending_soon" in exc.value.message
    assert "token" not in exc.value.message


def test_evaluate_bundle_no_match_is_not_found(tmp_path):
    world = World()
    with pytest.raises(ToolError) as exc:
        evaluate_bundle(make_ctx(tmp_path, world), "Nope", now=NOW)
    assert exc.value.code == "NOT_FOUND"


def test_evaluate_bundle_never_returns_pagination_url(tmp_path):
    world = World()
    two_pages(world)
    ctx = make_ctx(tmp_path, world)
    out = evaluate_bundle(ctx, "Active Three", now=NOW)
    assert KEY not in json.dumps(out)
    text = json.dumps(out)
    assert "cursor" not in text
    assert out["bundle"]["title"] == "Active Three"


def test_evaluate_bundle_unowned_partial_when_a_game_is_unpriced(tmp_path):
    world = World()
    world.active = [
        bundle(
            "Trio",
            "2026-12-05 10:00:00",
            [tier("9.00", [TINY, QUEST, game("Mystery", "no-price")])],
        )
    ]
    world.prices["by-slug"]["example-quest"] = gp(
        "Example Quest", "example-quest", "10.00", None
    )
    ctx = make_ctx(tmp_path, world, FakeOwned({"Tiny Game"}))
    [t] = evaluate_bundle(ctx, "Trio", now=NOW)["tiers"]
    assert t["value_sum"] is None
    assert t["unowned_value_sum"] is None and t["unowned_discount_pct"] is None
    assert t["unowned_priced_value_sum"] == "10.00"
    assert t["unowned_priced_games"] == "1 of 2"
    assert t["unowned_value_basis"] == "partial: 1 of 2 games unpriced"


def test_evaluate_bundle_unowned_value(tmp_path):
    world = World()
    world.active = [
        bundle("Trio", "2026-12-05 10:00:00", [tier("9.00", [TINY, QUEST, RACER])])
    ]
    world.prices["by-slug"]["example-quest"] = gp(
        "Example Quest", "example-quest", "10.00", None
    )
    world.prices["by-slug"]["sample-racer"] = gp(
        "Sample Racer", "sample-racer", "10.00", None
    )
    ctx = make_ctx(tmp_path, world, FakeOwned({"Tiny Game"}))
    [t] = evaluate_bundle(ctx, "Trio", now=NOW)["tiers"]
    assert t["value_sum"] == "30.00"
    assert t["unowned_value_sum"] == "20.00"
    assert t["unowned_discount_pct"] == "55.0"
    assert t["owned_games"] == ["Tiny Game"]


def byo_world(world, prices):
    pool = []
    for n, price in enumerate(prices):
        slug = f"pick-{n}"
        pool.append(game(f"Pick {n}", slug))
        world.prices["by-slug"][slug] = gp(f"Pick {n}", slug, price, None)
    world.active = [
        bundle("Pick Pack", "2026-12-05 10:00:00", [tier("9.00", pool, count=3)])
    ]


def test_evaluate_byo_tier_values_top_n_picks(tmp_path):
    world = World()
    byo_world(world, ["10.00", "8.00", "5.00", "2.00"])
    [t] = evaluate_bundle(make_ctx(tmp_path, world), "Pick Pack", now=NOW)["tiers"]
    assert t["value_sum"] == "23.00"
    assert t["value_basis"] == "top 3 picks"
    assert t["discount_pct"] == "60.9"
    std = evaluate_bundle(make_ctx(tmp_path / "s", World()), "Active One", now=NOW)
    assert std["tiers"][0]["value_basis"] == "all games"


def test_evaluate_byo_tier_with_fewer_priced_than_picks(tmp_path):
    world = World()
    byo_world(world, ["10.00", "8.00", None])
    [t] = evaluate_bundle(make_ctx(tmp_path, world), "Pick Pack", now=NOW)["tiers"]
    assert t["value_sum"] is None and t["discount_pct"] is None
    assert t["priced_value_sum"] == "18.00"
    assert t["priced_games"] == "2 of 3"
    assert t["value_basis"] == "partial: only 2 of 3 picks priced"
    assert [u["title"] for u in t["unpriced_games"]] == ["Pick 2"]


def test_evaluate_bundle_title_contains_match_when_unique(tmp_path):
    world = World()
    world.active = [
        bundle(
            "Humble Choice November 2026",
            "2026-12-05 10:00:00",
            [tier("12.00", [TINY])],
        ),
        bundle("Other Pack", "2026-12-06 10:00:00", [tier("6.00", [TINY])]),
    ]
    out = evaluate_bundle(make_ctx(tmp_path, world), "humble choice", now=NOW)
    assert out["bundle"]["title"] == "Humble Choice November 2026"


def test_evaluate_bundle_two_contains_matches_list_both(tmp_path):
    world = World()
    world.active = [
        bundle(
            "Humble Choice November", "2026-12-05 10:00:00", [tier("12.00", [TINY])]
        ),
        bundle("Humble Choice December", "2026-12-06 10:00:00", [tier("6.00", [TINY])]),
    ]
    with pytest.raises(ToolError) as exc:
        evaluate_bundle(make_ctx(tmp_path, world), "humble choice", now=NOW)
    assert "Humble Choice November" in exc.value.message
    assert "Humble Choice December" in exc.value.message


def test_evaluate_bundle_zero_matches_suggests_next_step(tmp_path):
    world = World()
    with pytest.raises(ToolError) as exc:
        evaluate_bundle(make_ctx(tmp_path, world), "zzz", now=NOW)
    assert exc.value.code == "NOT_FOUND"
    assert "bundles_ending_soon" in exc.value.message


def test_evaluate_bundle_exact_title_beats_longer_matches(tmp_path):
    world = World()
    world.active = [
        bundle("Pack", "2026-12-05 10:00:00", [tier("12.00", [TINY])]),
        bundle("Pack Deluxe", "2026-12-06 10:00:00", [tier("6.00", [TINY])]),
    ]
    out = evaluate_bundle(make_ctx(tmp_path, world), "pack", now=NOW)
    assert out["bundle"]["title"] == "Pack"


def test_evaluate_bundle_partial_list_is_quota_error_not_not_found(tmp_path):
    world = World()
    two_pages(world)
    ctx = make_ctx(tmp_path, world)
    ctx.quota.reserve(ctx.quota.available() - 1)  # one page only
    with pytest.raises(ToolError) as exc:
        evaluate_bundle(ctx, "Active Three", now=NOW)
    assert exc.value.code == "QUOTA_INSUFFICIENT"


class LoadingOwned(FakeOwned):
    def flags(self, appid, title):
        return None

    def status(self):
        return SimpleNamespace(loading=True, progress=(3, 10), error=None)


def test_owned_unavailable_is_reported_not_dropped(tmp_path):
    world = World()
    ctx = make_ctx(tmp_path, world, LoadingOwned())
    out = bundle_check(ctx, parse_game("1001"), now=NOW)
    row = out["active"][0]
    assert row["owned_unavailable"] == "owned list still loading (3 of 10)"
    assert "owned_in_tier" not in row
    evaluable(world)
    [t0, _] = evaluate_bundle(ctx, "Value Pack", now=NOW)["tiers"]
    assert t0["owned_unavailable"] == "owned list still loading (3 of 10)"
    assert "unowned_value_sum" not in t0
