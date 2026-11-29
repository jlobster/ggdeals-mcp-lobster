import json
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
from ggdeals_mcp_lobster.owned import OwnedFlags, OwnedStatus
from ggdeals_mcp_lobster.quota import QuotaLedger
from ggdeals_mcp_lobster.steam import SteamClient
from ggdeals_mcp_lobster.workflows.ratings import (
    owned_for,
    ratings_for,
    steam_price_for,
)
from ggdeals_mcp_lobster.workflows.verdict import (
    KEYSHOP_NOTE,
    deal_verdict,
    is_good_price,
    lookup_bundles,
    lookup_prices,
    price_check_list,
)

KEY = "FAKEKEY"
HEADERS = {
    "x-ratelimit-limit": "100",
    "x-ratelimit-remaining": "90",
    "x-ratelimit-reset": "1795000000",
}


def gp(title, slug, retail, keyshop, low_retail, low_keyshop):
    return {
        "title": title,
        "url": f"https://gg.deals/game/{slug}/",
        "prices": {
            "currentRetail": retail,
            "currentKeyshops": keyshop,
            "historicalRetail": low_retail,
            "historicalKeyshops": low_keyshop,
            "currency": "USD",
        },
    }


class World:
    """Fake GG.deals and Steam, recording every request."""

    def __init__(self):
        self.prices: dict[str, dict[str, dict | None]] = {
            "by-steam-app-id": {
                "1001": gp(
                    "Example Quest", "example-quest", "15.35", "11.20", "7.49", "6.10"
                ),
                "1002": gp("Sample Racer", "sample-racer", "29.99", None, "9.99", None),
                "620": gp("Portal 2", "portal-2", "9.99", "4.00", "1.99", "1.50"),
                "730": gp("Near Low", "near-low", "10.50", "10.40", "10.00", "10.00"),
            },
            "by-steam-sub-id": {
                "7877": gp("Sub Pack", "sub-pack", "20.00", "18.00", "10.00", "9.00"),
            },
            "by-slug": {
                "example-quest": gp(
                    "Example Quest", "example-quest", "15.35", "11.20", "7.49", "6.10"
                ),
                "mystery-game": gp(
                    "Mystery Game", "mystery-game", "5.00", "4.00", "5.00", "3.00"
                ),
            },
        }
        self.search_items: list[dict] = []
        self.steam_items: dict[int, dict] = {}
        self.getitems_html = False
        self.gg_requests: list[httpx2.Request] = []
        self.steam_requests: list[httpx2.Request] = []

    def gg(self, request):
        self.gg_requests.append(request)
        path = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        raw = request.url.params.get("ids") or request.url.params.get("slugs")
        table = self.prices.get(path, {})
        data = {i: table.get(i) for i in raw.split(",")}
        return httpx2.Response(
            200, json={"success": True, "data": data}, headers=HEADERS
        )

    def steam(self, request):
        self.steam_requests.append(request)
        url = str(request.url)
        if "storesearch" in url:
            return httpx2.Response(200, json={"items": self.search_items})
        if "GetItems" in url:
            if self.getitems_html:
                return httpx2.Response(200, text="<html>nope</html>")
            ids = json.loads(request.url.params["input_json"])["ids"]
            rows = []
            for entry in ids:
                cfg = self.steam_items.get(entry["appid"])
                if cfg is None:
                    rows.append({"id": entry["appid"], "success": 2})
                    continue
                rows.append(
                    {
                        "id": entry["appid"],
                        "appid": entry["appid"],
                        "name": cfg["name"],
                        "reviews": {
                            "summary_filtered": {
                                "review_count": 1234,
                                "percent_positive": 91,
                                "review_score_label": "Very Positive",
                            }
                        },
                        "best_purchase_option": {
                            "final_price_in_cents": str(cfg["final"]),
                            "original_price_in_cents": str(cfg["original"]),
                            "discount_pct": cfg["pct"],
                        },
                    }
                )
            return httpx2.Response(200, json={"response": {"store_items": rows}})
        if "appdetails" in url:
            appid = request.url.params["appids"]
            return httpx2.Response(
                200,
                json={
                    appid: {
                        "success": True,
                        "data": {
                            "steam_appid": int(appid),
                            "name": "x",
                            "dlc": [],
                            "metacritic": {"score": 88},
                        },
                    }
                },
            )
        return httpx2.Response(404)

    def gg_ids(self, path_name):
        out = []
        for r in self.gg_requests:
            if r.url.path.rstrip("/").endswith(path_name):
                raw = r.url.params.get("ids") or r.url.params.get("slugs")
                out.append(raw.split(","))
        return out


class FakeOwned:
    configured = True

    def __init__(
        self, steam=(), elsewhere=None, loading=None, error=None, stale_hours=None
    ):
        self.stale_hours = stale_hours
        self.steam = set(steam)
        self.elsewhere = elsewhere or {}
        self.loading = loading
        self.error = error
        self.calls = 0

    def flags(self, appid, title):
        self.calls += 1
        if self.loading or self.error:
            return None
        labels = list(self.elsewhere.get(appid, []))
        return OwnedFlags(appid in self.steam, False, labels)

    def status(self):
        return OwnedStatus(
            configured=True,
            loading=bool(self.loading),
            progress=self.loading,
            reachable=None,
            steam_count=None,
            family_count=None,
            elsewhere_count=None,
            age_seconds=None
            if self.stale_hours is None
            else self.stale_hours * 3600 + 5,
            error=self.error,
        )

    def current(self):
        if self.stale_hours is None:
            return None
        return SimpleNamespace(stale=True, incomplete=0)


def make_ctx(tmp_path, world, owned=None, key=KEY):
    cache = Cache(tmp_path / "c.sqlite3")
    quota = QuotaLedger(cache.path)
    ctx = AppContext(
        steam=SteamClient(cache, http=mock_http(world.steam)),
        cache=cache,
        quota=quota,
        key=KeyLookup(key, "env" if key else None, tmp_path / "cfg" / ".env"),
        owned=owned,
    )
    ctx._gg = GGDealsClient(KEY, cache, quota, http=mock_http(world.gg))
    return ctx


def with_steam_item(
    world, appid=1001, name="Example Quest", final=499, original=999, pct=50
):
    world.steam_items[appid] = {
        "name": name,
        "final": final,
        "original": original,
        "pct": pct,
    }


def walk(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v)
    else:
        yield value


# -- deal_verdict -----------------------------------------------------------


def test_verdict_shows_both_channels_and_best(tmp_path):
    world = World()
    with_steam_item(world)
    out = deal_verdict(make_ctx(tmp_path, world), parse_game("1001"))
    assert out["game"] == {
        "title": "Example Quest",
        "url": "https://gg.deals/game/example-quest/",
        "resolved_from": "app → app 1001",
        "matched_by": "id",
    }
    assert out["currency"] == "USD"
    retail, keyshop = out["channels"]["retail"], out["channels"]["keyshop"]
    assert (retail["current"], retail["historical_low"]) == ("15.35", "7.49")
    assert retail["verdict"] == "above"
    assert (keyshop["current"], keyshop["historical_low"]) == ("11.20", "6.10")
    assert out["best"] == {"channel": "keyshop", "price": "11.20"}
    assert out["keyshop_note"] == KEYSHOP_NOTE
    assert out["ratings"]["review_pct"] == 91
    assert out["ratings"]["review_label"] == "Very Positive"
    assert out["ratings"]["metacritic"] == 88
    assert out["ratings"]["rating_unavailable"] is None
    assert "owned" not in out
    assert out["meta"]["records_spent"] == 1
    assert out["meta"]["region"] == "us"


def test_verdict_survives_steam_outage(tmp_path):
    world = World()
    world.getitems_html = True
    out = deal_verdict(make_ctx(tmp_path, world), parse_game("1001"))
    assert out["channels"]["retail"]["current"] == "15.35"
    assert out["ratings"]["review_pct"] is None
    assert "review data" in out["ratings"]["rating_unavailable"]
    assert "steam_price" not in out


def test_slug_without_exact_match_has_no_ratings(tmp_path):
    world = World()
    world.search_items = [
        {
            "id": 5,
            "name": "Mystery Game Deluxe",
            "type": "app",
            "platforms": {"windows": True},
        }
    ]
    out = deal_verdict(make_ctx(tmp_path, world), parse_game("slug:mystery-game"))
    assert out["game"]["matched_by"] == "slug"
    assert out["channels"]["retail"]["current"] == "5.00"
    assert out["ratings"]["rating_unavailable"] == "no confirmed Steam match for slug"
    assert out["ratings"]["review_pct"] is None
    assert not any("GetItems" in str(r.url) for r in world.steam_requests)


def test_slug_with_exact_match_gets_ratings(tmp_path):
    world = World()
    with_steam_item(world, appid=1001)
    world.search_items = [
        {
            "id": 1001,
            "name": "example quest",
            "type": "app",
            "platforms": {"windows": True},
        }
    ]
    out = deal_verdict(make_ctx(tmp_path, world), parse_game("slug:example-quest"))
    assert out["ratings"]["review_pct"] == 91


def test_null_game_is_not_found(tmp_path):
    world = World()
    with pytest.raises(ToolError) as exc:
        deal_verdict(make_ctx(tmp_path, world), parse_game("1"))
    assert exc.value.code == "NOT_FOUND"


def test_missing_key_fails_before_any_steam_call(tmp_path):
    world = World()
    ctx = make_ctx(tmp_path, world, key=None)
    ctx._gg = None
    with pytest.raises(ToolError) as exc:
        deal_verdict(ctx, parse_game("Some Title"))
    assert exc.value.code == "MISSING_API_KEY"
    assert world.steam_requests == []


def test_verdict_includes_steam_price_without_affecting_verdict(tmp_path):
    world = World()
    world.prices["by-steam-app-id"]["1001"] = gp(
        "Example Quest", "example-quest", "9.99", "9.50", "2.50", "2.40"
    )
    with_steam_item(world, final=499, original=999, pct=50)
    out = deal_verdict(make_ctx(tmp_path, world), parse_game("1001"))
    assert out["channels"]["retail"]["verdict"] == "above"
    assert out["best"] == {"channel": "keyshop", "price": "9.50"}
    assert out["steam_price"] == {
        "price": "4.99",
        "original_price": "9.99",
        "discount_pct": 50,
        "label": "Steam store price (not used for the verdict)",
    }


def test_verdict_sub_input_has_no_ratings_but_prices(tmp_path):
    world = World()
    out = deal_verdict(make_ctx(tmp_path, world), parse_game("sub:7877"))
    assert out["game"]["title"] == "Sub Pack"
    assert world.gg_ids("by-steam-sub-id") == [["7877"]]
    assert (
        out["ratings"]["rating_unavailable"]
        == "ratings need a single Steam app; this is a sub/bundle"
    )
    assert world.steam_requests == []


def test_verdict_owned_flags_present_when_configured(tmp_path):
    world = World()
    with_steam_item(world)
    owned = FakeOwned(steam=[1001])
    out = deal_verdict(make_ctx(tmp_path, world, owned), parse_game("1001"))
    assert out["owned"]["owned_on_steam"] is True


# -- is_good_price ----------------------------------------------------------


def test_is_good_price_compares_to_channel_low(tmp_path):
    world = World()
    out = is_good_price(
        make_ctx(tmp_path, world), parse_game("1001"), Decimal("7.99"), "retail"
    )
    assert out["channel"] == "retail"
    assert out["your_price"] == "7.99"
    assert out["historical_low"] == "7.49"
    assert out["pct_above_low"] == "6.7"
    assert out["verdict"] == "near_low"
    assert out["game"]["title"] == "Example Quest"
    keyshop = is_good_price(
        make_ctx(tmp_path, world), parse_game("1001"), Decimal("6.10"), "keyshop"
    )
    assert keyshop["verdict"] == "at_low"


def test_is_good_price_no_low_is_no_data(tmp_path):
    world = World()
    out = is_good_price(
        make_ctx(tmp_path, world), parse_game("1002"), Decimal(5), "keyshop"
    )
    assert out["verdict"] == "no_data"
    assert out["historical_low"] is None
    assert out["pct_above_low"] is None


# -- price_check_list -------------------------------------------------------


def games(*raws):
    return [parse_game(r) for r in raws]


def add_order_games(world):
    table = world.prices["by-steam-app-id"]
    table["801"] = gp("Alpha", "alpha", "12.00", "5.00", "10.00", "5.00")
    table["802"] = gp("Bravo", "bravo", "10.00", "8.00", "10.00", "5.00")
    table["803"] = gp("Charlie", "charlie", "13.00", "6.50", "10.00", "5.00")
    table["804"] = gp("Delta", "delta", "11.50", None, "10.00", None)


def test_list_sorts_by_channel_choice(tmp_path):
    world = World()
    add_order_games(world)
    ctx = make_ctx(tmp_path, world)
    refs = games("803", "804", "802", "801")

    def order(choice):
        out = price_check_list(ctx, refs, choice)
        return [r["game"]["title"] for r in out["results"]]

    # qualifiers first, then everyone else by % above low in the chosen channel(s)
    assert order("retail") == ["Bravo", "Delta", "Alpha", "Charlie"]
    assert order("keyshop") == ["Alpha", "Charlie", "Bravo", "Delta"]
    assert order("either") == ["Alpha", "Bravo", "Delta", "Charlie"]


def test_list_reports_unpriced_total_and_qualifiers(tmp_path):
    world = World()
    ctx = make_ctx(tmp_path, world)
    out = price_check_list(ctx, games("1001", "730", "620", "1"), "either")
    titles = [r["game"]["title"] for r in out["results"]]
    assert titles[0] == "Near Low"
    assert out["results"][0]["qualifying_channels"] == ["retail", "keyshop"]
    assert out["results"][0]["matched_by"] == "id"
    assert [u["input"] for u in out["unpriced"]] == ["app → app 1"]
    assert "not found" in out["unpriced"][0]["reason"]
    assert out["total_best"] == "25.60"  # 10.40 + 11.20 + 4.00
    assert out["total_best_note"] == (
        "sum of each priced game's lowest price across retail and keyshop; "
        "games without a price are not counted (3 of 4 priced)"
    )


def test_list_results_carry_ratings_from_one_batched_call(tmp_path):
    world = World()
    with_steam_item(world, 1001)
    with_steam_item(world, 620, "Portal 2")
    out = price_check_list(
        make_ctx(tmp_path, world), games("1001", "620", "sub:7877", "slug:mystery-game")
    )
    calls = [r for r in world.steam_requests if "GetItems" in str(r.url)]
    assert len(calls) == 1
    by_title = {r["game"]["title"]: r["ratings"] for r in out["results"]}
    assert by_title["Example Quest"]["review_pct"] == 91
    assert "single Steam app" in by_title["Sub Pack"]["rating_unavailable"]
    assert "no confirmed Steam match" in by_title["Mystery Game"]["rating_unavailable"]
    assert not any("appdetails" in str(r.url) for r in world.steam_requests)


def test_list_ratings_degrade_when_steam_is_down(tmp_path):
    world = World()
    world.getitems_html = True
    out = price_check_list(make_ctx(tmp_path, world), games("1001", "620"))
    assert len(out["results"]) == 2
    for r in out["results"]:
        assert "review data" in r["ratings"]["rating_unavailable"]
        assert r["channels"]["retail"]["current"] is not None


def test_verdict_fetches_getitems_once_even_without_a_steam_row(tmp_path):
    world = World()  # Steam knows no row for 1001
    out = deal_verdict(make_ctx(tmp_path, world), parse_game("1001"))
    calls = [r for r in world.steam_requests if "GetItems" in str(r.url)]
    assert len(calls) == 1
    assert out["ratings"]["rating_unavailable"] == (
        "Steam has no store data for this app"
    )
    assert "steam_price" not in out


def test_list_dedupes_and_failed_title_goes_to_unpriced(tmp_path):
    world = World()  # empty search results: a title cannot resolve
    out = price_check_list(
        make_ctx(tmp_path, world), games("1001", "1001", "No Such Title")
    )
    assert len(out["results"]) == 1
    assert out["unpriced"][0]["input"] == "No Such Title"
    assert "no Steam app matches" in out["unpriced"][0]["reason"]
    assert world.gg_ids("by-steam-app-id") == [["1001"]]


def test_list_total_best_is_none_when_nothing_is_priced(tmp_path):
    out = price_check_list(make_ctx(tmp_path, World()), games("No Such Title"))
    assert out["results"] == []
    assert out["total_best"] is None
    assert "0 of 1 priced" in out["total_best_note"]


def test_list_mixed_appids_and_slugs_one_call_each(tmp_path):
    world = World()
    out = price_check_list(
        make_ctx(tmp_path, world),
        games("1001", "620", "slug:mystery-game", "sub:7877", "slug:example-quest"),
    )
    assert world.gg_ids("by-steam-app-id") == [["1001", "620"]]
    assert world.gg_ids("by-steam-sub-id") == [["7877"]]
    assert world.gg_ids("by-slug") == [["mystery-game", "example-quest"]]
    assert len(out["results"]) == 5
    assert out["meta"]["records_spent"] == 5


def test_list_quota_short_marks_unpriced_and_limited(tmp_path):
    world = World()
    ctx = make_ctx(tmp_path, world)
    ctx.quota.record(98)  # two records left
    out = price_check_list(ctx, games("1001", "620", "730"))
    assert len(out["results"]) == 2
    assert len(out["unpriced"]) == 1
    assert "quota" in out["unpriced"][0]["reason"]
    assert out["meta"]["quota_limited"] is True


def test_list_ids_match_exactly_without_steam_search(tmp_path):
    world = World()
    out = price_check_list(make_ctx(tmp_path, world), games("1001", "620"))
    assert not any("storesearch" in str(r.url) for r in world.steam_requests)
    assert all(r["matched_by"] == "id" for r in out["results"])


def test_list_title_is_echoed_with_matched_by_title(tmp_path):
    world = World()
    world.search_items = [
        {"id": 620, "name": "Portal 2", "type": "app", "platforms": {"windows": True}}
    ]
    out = price_check_list(make_ctx(tmp_path, world), games("portal 2"))
    assert out["results"][0]["matched_by"] == "title"
    assert "Portal 2" in out["results"][0]["game"]["resolved_from"]


def test_list_exclude_owned_spends_no_records_on_owned(tmp_path):
    world = World()
    owned = FakeOwned(steam=[620], elsewhere={1001: ["Epic"]})
    out = price_check_list(
        make_ctx(tmp_path, world, owned),
        games("620", "1001", "730"),
        exclude_owned=True,
    )
    assert world.gg_ids("by-steam-app-id") == [["1001", "730"]]
    assert len(out["excluded_owned"]) == 1
    assert out["excluded_owned"][0]["game"]["appid"] == 620
    assert out["meta"]["records_spent"] == 2
    by_title = {r["game"]["title"]: r for r in out["results"]}
    assert by_title["Example Quest"]["owned"]["owned_elsewhere"] == ["Epic"]
    assert "Portal 2" not in by_title
    assert out["total_best"] == "21.60"  # 11.20 + 10.40, Portal 2 left out
    assert "owned_unavailable" not in out


def test_list_exclude_owned_without_playnite_is_noted(tmp_path):
    world = World()
    out = price_check_list(make_ctx(tmp_path, world), games("620"), exclude_owned=True)
    assert len(out["results"]) == 1
    assert out["excluded_owned"] == []
    assert out["owned_unavailable"].startswith("no owned-games source configured")
    assert "owned" not in out["results"][0]


def test_list_exclude_owned_while_loading_is_noted(tmp_path):
    world = World()
    owned = FakeOwned(loading=(3, 40))
    out = price_check_list(
        make_ctx(tmp_path, world, owned), games("620"), exclude_owned=True
    )
    assert len(out["results"]) == 1
    assert out["owned_unavailable"] == "owned list still loading (3 of 40)"


# -- raw lookups ------------------------------------------------------------


def test_lookup_prices_and_bundles_pass_through_with_meta(tmp_path):
    world = World()
    ctx = make_ctx(tmp_path, world)
    out = lookup_prices(ctx, "app", ["1001", "1"])
    assert out["items"]["1001"]["currentRetail"] == "15.35"
    assert out["items"]["1"] is None
    assert out["unfetched"] == []
    assert out["meta"]["records_spent"] == 2
    world.prices["by-steam-app-id"].clear()
    bundles = lookup_bundles(ctx, "app", ["1001"])
    assert set(bundles) == {"items", "unfetched", "meta"}


def test_lookup_rejects_malformed_ids_without_echoing_them(tmp_path):
    world = World()
    ctx = make_ctx(tmp_path, world)
    with pytest.raises(ToolError) as exc:
        lookup_prices(ctx, "app", ["10,20"])
    assert exc.value.code == "INVALID_INPUT"
    assert "10,20" not in exc.value.message
    with pytest.raises(ToolError) as bad_slug:
        lookup_prices(ctx, "slug", ["Bad Slug!"])
    assert bad_slug.value.code == "INVALID_INPUT"
    with pytest.raises(ToolError) as empty:
        lookup_prices(ctx, "app", [])
    assert empty.value.code == "INVALID_INPUT"
    assert world.gg_requests == []


# -- output shape -----------------------------------------------------------


def test_no_decimal_floats_in_output(tmp_path):
    world = World()
    with_steam_item(world)
    ctx = make_ctx(tmp_path, world, FakeOwned(steam=[620]))
    outputs = [
        deal_verdict(ctx, parse_game("1001")),
        is_good_price(ctx, parse_game("1001"), Decimal("8.00"), "retail"),
        price_check_list(ctx, games("1001", "620", "730"), exclude_owned=True),
        lookup_prices(ctx, "app", ["1001"]),
    ]
    for out in outputs:
        json.dumps(out)  # must be JSON-ready as is
        assert not any(isinstance(v, (float, Decimal)) for v in walk(out))


# -- helpers ----------------------------------------------------------------


def test_ratings_for_none_appid_reasons(tmp_path):
    ctx = make_ctx(tmp_path, World())
    assert ratings_for(ctx, None)["rating_unavailable"] == (
        "no confirmed Steam match for slug"
    )
    assert "single Steam app" in ratings_for(ctx, None, "bundle")["rating_unavailable"]


def test_steam_price_for_none_without_appid_or_when_steam_down(tmp_path):
    world = World()
    ctx = make_ctx(tmp_path, world)
    assert steam_price_for(ctx, None) is None
    world.getitems_html = True
    assert steam_price_for(ctx, 1001) is None


def test_owned_for_states(tmp_path):
    world = World()
    assert owned_for(make_ctx(tmp_path, world), 1, "x") is None
    loading = make_ctx(tmp_path, world, FakeOwned(loading=(7, 100)))
    assert owned_for(loading, 1, "x") == {
        "owned_unavailable": "owned list still loading (7 of 100)"
    }
    failed = make_ctx(tmp_path, world, FakeOwned(error="Playnite Bridge unreachable"))
    assert owned_for(failed, 1, "x") == {
        "owned_unavailable": "Playnite Bridge unreachable"
    }
    ok = make_ctx(tmp_path, world, FakeOwned(steam=[1], elsewhere={1: ["Epic"]}))
    got = owned_for(ok, 1, "x")
    assert got["owned_on_steam"] is True
    assert got["owned_elsewhere"] == ["Epic"]
    assert got["owned_per"] == "playnite"
    assert got["family_and_elsewhere_per"] == "playnite"


def test_owned_for_reports_age_of_a_stale_list(tmp_path):
    ctx = make_ctx(tmp_path, World(), FakeOwned(steam=[1], stale_hours=30))
    got = owned_for(ctx, 1, "x")
    assert got["stale"] is True
    assert got["owned_list_age_hours"] == 30
