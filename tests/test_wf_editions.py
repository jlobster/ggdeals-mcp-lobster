import json
from decimal import Decimal

import pytest
from wf_world import World, gp, make_ctx

from ggdeals_mcp_lobster.errors import ToolError
from ggdeals_mcp_lobster.gameref import parse_game
from ggdeals_mcp_lobster.workflows.editions import edition_value

BASE, EXTRA, PKG, BUNDLE = 1145350, 1145360, 5001, 61368


def edition_world(extra_price="8.00"):
    w = World()
    w.apps[BASE] = {
        "name": "Hades II",
        "tags": [1, 2],
        "options": [
            {"packageid": PKG, "name": "Hades II", "final": 1999},
            {"bundleid": BUNDLE, "name": "Hades II Bundle", "final": 2999},
        ],
    }
    w.apps[EXTRA] = {"name": "Hades II Soundtrack", "tags": []}
    w.included[("package", PKG)] = {"name": "Hades II", "appids": [BASE]}
    w.included[("bundle", BUNDLE)] = {
        "name": "Hades II Bundle",
        "appids": [BASE, EXTRA],
    }
    w.prices["by-steam-sub-id"][str(PKG)] = gp("Hades II", "hades-ii", "10.00", "9.00")
    w.prices["by-steam-bundle-id"][str(BUNDLE)] = gp(
        "Hades II Bundle", "hades-ii-bundle", "15.00", "16.00"
    )
    w.prices["by-steam-app-id"][str(BASE)] = gp("Hades II", "hades-ii", "10.00", "9.50")
    w.prices["by-steam-app-id"][str(EXTRA)] = gp(
        "Hades II Soundtrack", "hades-ii-ost", extra_price, None
    )
    return w


def opts(out):
    return {o["id"]: o for o in out["options"]}


def test_edition_flags_bundle_cheaper_than_contents(tmp_path):
    w = edition_world()
    out = edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)))
    bundle = opts(out)[BUNDLE]
    assert bundle["kind"] == "bundle"
    assert bundle["best"] == {"channel": "retail", "price": "15.00"}
    # contents: 1145350 best is keyshop 9.50, 1145360 best is retail 8.00
    assert bundle["contents_sum"] == str(Decimal("9.50") + Decimal("8.00"))
    assert bundle["cheaper_than_contents"] is True
    assert [c["appid"] for c in bundle["contents"]] == [BASE, EXTRA]
    assert bundle["contents"][1]["name"] == "Hades II Soundtrack"
    assert bundle["unpriced_contents"] == []
    pkg = opts(out)[PKG]
    assert pkg["kind"] == "package"
    assert pkg["best"] == {"channel": "keyshop", "price": "9.00"}
    assert pkg["cheaper_than_contents"] is True  # 9.00 < 9.50
    assert out["game"]["appid"] == BASE
    json.dumps(out)


def test_edition_not_cheaper_is_false(tmp_path):
    w = edition_world(extra_price="1.00")  # contents now sum to 10.50 vs bundle 15
    out = edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)))
    assert opts(out)[BUNDLE]["cheaper_than_contents"] is False


def test_edition_unpriced_content_gives_none_not_false(tmp_path):
    w = edition_world()
    w.prices["by-steam-app-id"][str(EXTRA)] = None
    out = edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)))
    bundle = opts(out)[BUNDLE]
    assert bundle["cheaper_than_contents"] is None
    assert [u["appid"] for u in bundle["unpriced_contents"]] == [EXTRA]
    assert bundle["contents"][1]["best"] is None
    assert bundle["contents_sum"] is None  # never the sum as if the gap were free
    assert bundle["priced_contents_sum"] == "9.50"
    assert bundle["priced_contents"] == "1 of 2"


def test_edition_respects_max_records(tmp_path):
    w = edition_world()
    out = edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)), max_records=2)
    assert w.records() == 2  # the package and the bundle; no app lookups
    assert w.gg_ids("by-steam-app-id") == []
    assert out["meta"]["records_spent"] == 2
    assert out["beyond_max_records"] >= 1
    assert opts(out)[BUNDLE]["cheaper_than_contents"] is None


def test_edition_cap_applies_across_sub_bundle_app_in_order(tmp_path):
    w = edition_world()
    edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)), max_records=1)
    assert w.gg_ids("by-steam-sub-id") == [[str(PKG)]]
    assert w.gg_ids("by-steam-bundle-id") == []


def test_edition_lists_dlc_priced(tmp_path):
    w = edition_world()
    w.dlc[BASE] = [777]
    w.prices["by-steam-app-id"]["777"] = gp(
        "Hades II DLC", "hades-ii-dlc", "3.00", None
    )
    out = edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)))
    assert out["dlc"] == [
        {"appid": 777, "best": {"channel": "retail", "price": "3.00"}}
    ]


def test_edition_slug_without_appid_not_found(tmp_path):
    w = edition_world()
    w.prices["by-slug"]["some-game"] = gp("Some Game", "some-game", "5.00", None)
    with pytest.raises(ToolError) as err:
        edition_value(make_ctx(tmp_path, w), parse_game("slug:some-game"))
    assert err.value.code == "NOT_FOUND"
    assert "no confirmed Steam match" in err.value.message


@pytest.mark.parametrize("raw", ["sub:5001", "bundle:61368"])
def test_edition_sub_or_bundle_input_is_invalid_input(tmp_path, raw):
    with pytest.raises(ToolError) as err:
        edition_value(make_ctx(tmp_path, edition_world()), parse_game(raw))
    assert err.value.code == "INVALID_INPUT"


@pytest.mark.parametrize("service", ["getitems", "appdetails"])
def test_edition_steam_down_names_the_service(tmp_path, service):
    w = edition_world()
    w.down.add(service)
    with pytest.raises(ToolError) as err:
        edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)))
    assert err.value.code == "STEAM_UNAVAILABLE"
    assert service in err.value.message


def test_edition_delisted_app_is_not_found(tmp_path):
    w = edition_world()
    del w.apps[BASE]
    with pytest.raises(ToolError) as err:
        edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)))
    assert err.value.code == "NOT_FOUND"
    assert "no store data" in err.value.message


def test_edition_appdetails_success_false_is_not_found(tmp_path):
    w = edition_world()
    w.no_details.add(BASE)
    with pytest.raises(ToolError) as err:
        edition_value(make_ctx(tmp_path, w), parse_game(str(BASE)))
    assert err.value.code == "NOT_FOUND"
    assert "no store data" in err.value.message


def test_edition_slug_seed_with_search_down_is_steam_unavailable(tmp_path):
    w = edition_world()
    w.prices["by-slug"]["some-game"] = gp("Some Game", "some-game", "5.00", None)
    w.down.add("storesearch")
    with pytest.raises(ToolError) as err:
        edition_value(make_ctx(tmp_path, w), parse_game("slug:some-game"))
    assert err.value.code == "STEAM_UNAVAILABLE"
    assert "title search" in err.value.message
