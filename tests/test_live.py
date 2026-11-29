"""Opt-in checks against the real services; excluded from the default run.

`live` needs GGDEALS_API_KEY and spends a few quota records (run it by hand,
never in CI). `steam_live` needs no key and runs weekly in CI. Run them with
`pytest -m live -s` and `pytest -m steam_live -v`.
"""

import itertools
import os
import time

import pytest

from ggdeals_mcp_lobster.bundles_math import bundle_status, ordered_tiers
from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.ggdeals import GGDealsClient
from ggdeals_mcp_lobster.quota import QuotaLedger
from ggdeals_mcp_lobster.steam import SteamClient

needs_key = pytest.mark.skipif(
    not os.environ.get("GGDEALS_API_KEY"), reason="GGDEALS_API_KEY is not set"
)


@pytest.fixture
def gg(tmp_path):
    cache = Cache(tmp_path / "cache.sqlite3")
    quota = QuotaLedger(cache.path)
    client = GGDealsClient(os.environ["GGDEALS_API_KEY"], cache, quota)
    yield client, quota
    client.close()


@pytest.fixture
def steam(tmp_path):
    client = SteamClient(Cache(tmp_path / "cache.sqlite3"))
    yield client
    client.close()


@pytest.mark.live
@needs_key
def test_live_prices_us(gg):
    client, quota = gg
    result = client.prices("app", [1145350])
    prices = result.items["1145350"]
    assert prices is not None
    assert prices.currency == "USD"
    # x-ratelimit-reset is Unix seconds at the next minute (spec, 2026-11-28).
    raw = quota.snapshot().header_reset_raw
    print("x-ratelimit-reset (raw):", raw)
    assert raw is not None
    assert 0 <= int(raw) - time.time() <= 120


@pytest.mark.live
@needs_key
def test_live_active_bundle_tiers(gg):
    from datetime import UTC, datetime

    client, _ = gg
    page, _meta = client.active_page()
    now = datetime.now(UTC)
    for bundle in page.bundles:
        tiers = ordered_tiers(bundle)
        if len(tiers) < 2 or any(t.games_count is not None for t in tiers):
            continue  # standard (not build-your-own) multi-tier bundles only
        if bundle_status(bundle, now) != "active":
            continue
        cumulative = all(
            {g.url for g in a.games} <= {g.url for g in b.games}
            for a, b in itertools.pairwise(tiers)
        )
        print(f"{bundle.title}: tier lists cumulative = {cumulative}")
        return
    pytest.skip("no active standard multi-tier bundle on the first page")


@pytest.mark.steam_live
def test_steam_live_storesearch(steam):
    items = steam.search("hades")
    assert items
    first = next(i for i in items if i.appid == 1145350)
    assert first.name == "Hades II"
    assert first.type == "app"
    assert first.windows is True


@pytest.mark.steam_live
def test_steam_live_getitems_apps(steam):
    items = steam.items([1145350, 620])
    hades2 = items[1145350]
    assert hades2.name == "Hades II"
    assert hades2.review_pct is not None
    assert hades2.review_count and hades2.review_count > 0
    assert hades2.review_label
    assert hades2.tagids
    assert hades2.purchase_options
    assert isinstance(hades2.steam_price_cents, int)
    assert items[620].name == "Portal 2"


@pytest.mark.steam_live
def test_steam_live_getitems_included(steam):
    included = steam.included([390036], [61368])
    assert 1145350 in included[("package", 390036)].included_appids
    bundle = included[("bundle", 61368)]
    assert bundle.kind == "bundle"
    assert 1145350 in bundle.included_appids


@pytest.mark.steam_live
def test_steam_live_query(steam):
    ids = steam.query_discounted([1716], 5)
    assert ids
    assert all(isinstance(i, int) for i in ids)


@pytest.mark.steam_live
def test_steam_live_appdetails(steam):
    details = steam.appdetails(1145350)
    assert details.appid == 1145350
    assert details.name == "Hades II"
    assert isinstance(details.dlc, list)


# -- Steam account (owned games and wishlist) -----------------------------------
# Reads STEAM_ID and STEAM_WEB_API_KEY from the environment only, never the
# keyring. Run by hand: `uv run pytest -m live -s -k steam_account`.

needs_steam_account = pytest.mark.skipif(
    not (os.environ.get("STEAM_ID") and os.environ.get("STEAM_WEB_API_KEY")),
    reason="STEAM_ID and STEAM_WEB_API_KEY are not both set",
)


@pytest.mark.live
@needs_steam_account
def test_live_steam_account_owned_and_wishlist(tmp_path):
    from ggdeals_mcp_lobster.credentials import KeyLookup
    from ggdeals_mcp_lobster.errors import ToolError
    from ggdeals_mcp_lobster.steam_account import SteamAccount

    acct = SteamAccount(
        os.environ["STEAM_ID"],
        KeyLookup(os.environ["STEAM_WEB_API_KEY"], "env", tmp_path / ".env"),
        Cache(tmp_path / "cache.sqlite3"),
    )
    try:
        lst = acct.owned()
        print()
        print(f"steamid resolved: {acct.steamid() is not None}")
        print(f"owned games: {len(lst.appids) if lst else None}")
        print(f"owned error: {acct.owned_error()}")
        try:
            print(f"wishlist size: {len(acct.wishlist())}")
        except ToolError as err:
            print(f"wishlist: {err.code}: {err.message[:120]}")
        # Family-shared coverage: set STEAM_FAMILY_APPIDS to a few app IDs you
        # play only through Steam Families, and see whether Steam lists them.
        family = [
            int(x) for x in os.environ.get("STEAM_FAMILY_APPIDS", "").split(",") if x
        ]
        if family and lst is not None:
            listed = sorted(set(family) & lst.appids)
            print(f"family-shared app IDs listed as owned: {listed} of {family}")
        assert lst is not None, acct.owned_error()
    finally:
        acct.close()
