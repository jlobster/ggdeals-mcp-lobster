import json
from pathlib import Path

import httpx2
import pytest
from conftest import mock_http

from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.errors import SteamUnavailable, ToolError
from ggdeals_mcp_lobster.gameref import parse_game
from ggdeals_mcp_lobster.resolve import confirm_appid, resolve
from ggdeals_mcp_lobster.steam import SearchItem, SteamClient

FIXTURE = Path(__file__).parent / "fixtures" / "steam" / "storesearch_hades.json"


def item(appid, name, type_="app"):
    return SearchItem(
        appid=appid,
        name=name,
        type=type_,
        price_cents=None,
        metascore=None,
        windows=True,
    )


class StubSteam:
    def __init__(self, items=None, down=False):
        self.items, self.down, self.terms = items or [], down, []

    def search(self, term, limit=10):
        self.terms.append(term)
        if self.down:
            raise SteamUnavailable("storesearch", "boom")
        return self.items


class ExplodingSteam:
    def search(self, *a, **k):
        raise AssertionError("Steam must not be called")


def test_title_prefers_exact_name_over_first_result(tmp_path):
    steam = StubSteam(
        [item(2950840, "Hades II Original Soundtrack"), item(1145350, "Hades II")]
    )
    got = resolve(parse_game("hades ii"), steam)
    assert (got.id_type, got.id, got.appid, got.matched_by) == (
        "app",
        "1145350",
        1145350,
        "title",
    )
    assert got.resolved_from == 'title "hades ii" → Hades II (app 1145350)'


def test_title_exact_match_on_real_fixture(tmp_path):
    body = json.loads(FIXTURE.read_text(encoding="utf-8"))
    client = SteamClient(
        Cache(tmp_path / "c.sqlite3"),
        http=mock_http(lambda r: httpx2.Response(200, json=body)),
    )
    assert resolve(parse_game("Hades II"), client).appid == 1145350


def test_title_falls_back_to_first_app_item_and_echoes():
    steam = StubSteam(
        [item(5, "Some DLC", "dlc"), item(7, "Hades Deluxe"), item(8, "Other")]
    )
    got = resolve(parse_game("hades 2"), steam)
    assert got.appid == 7
    assert got.resolved_from == 'title "hades 2" → Hades Deluxe (app 7)'


def test_title_no_app_is_not_found():
    with pytest.raises(ToolError) as exc:
        resolve(parse_game("zzz"), StubSteam([item(5, "Some DLC", "dlc")]))
    assert exc.value.code == "NOT_FOUND"


def test_ids_urls_and_slugs_pass_through_without_steam():
    steam = ExplodingSteam()
    cases = {
        "620": ("app", "620", 620, "id", "app 620"),
        "sub:7877": ("sub", "7877", None, "id", "sub 7877"),
        "bundle:234": ("bundle", "234", None, "id", "bundle 234"),
        "slug:portal-2": ("slug", "portal-2", None, "slug", "slug portal-2"),
        "https://store.steampowered.com/sub/7877/x": (
            "sub",
            "7877",
            None,
            "url",
            "Steam URL → sub 7877",
        ),
        "https://store.steampowered.com/app/620/": (
            "app",
            "620",
            620,
            "url",
            "Steam URL → app 620",
        ),
        "https://gg.deals/game/portal-2/": (
            "slug",
            "portal-2",
            None,
            "slug",
            "GG.deals URL → slug portal-2",
        ),
    }
    for raw, (id_type, id_, appid, by, echo) in cases.items():
        got = resolve(parse_game(raw), steam)
        assert (got.id_type, got.id, got.appid, got.matched_by) == (
            id_type,
            id_,
            appid,
            by,
        )
        assert got.resolved_from.endswith(echo)


def test_title_when_steam_down_suggests_ids():
    with pytest.raises(ToolError) as exc:
        resolve(parse_game("hades"), StubSteam(down=True))
    assert exc.value.code == "STEAM_UNAVAILABLE"
    assert "pass a Steam app ID" in exc.value.message
    assert exc.value.__context__ is None


def test_confirm_appid_requires_exact_match():
    steam = StubSteam([item(1, "Hades II Original Soundtrack"), item(2, "Hades II")])
    assert confirm_appid("hades ii", steam) == 2
    assert confirm_appid("Hades", steam) is None
    assert confirm_appid("x", StubSteam(down=True)) is None


def test_title_with_api_key_never_reaches_steam_or_echo():
    steam = StubSteam([item(7, "Whatever")])
    got = resolve(
        parse_game("https://api.gg.deals/v1/prices/by-slug/?slugs=a&key=s3cr3t"), steam
    )
    assert all("s3cr3t" not in t for t in steam.terms)
    assert "s3cr3t" not in got.resolved_from
