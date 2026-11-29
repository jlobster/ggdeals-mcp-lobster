import json
from decimal import Decimal

import pytest
from wf_world import FakeOwned, World, gp, make_ctx

from ggdeals_mcp_lobster.errors import ToolError
from ggdeals_mcp_lobster.gameref import parse_game
from ggdeals_mcp_lobster.workflows.discovery import find_game, similar_deals

SEED = 1001


def hit(world, appid, retail="10.00", keyshop="30.00", pct=90, tags=(1, 2, 3)):
    world.apps[appid] = {"name": f"Game {appid}", "tags": list(tags), "pct": pct}
    world.prices["by-steam-app-id"][str(appid)] = gp(
        f"Game {appid}", f"game-{appid}", retail, keyshop
    )


def similar_world(ids=(2001, 2002, 2003), **kw):
    w = World()
    w.apps[SEED] = {"name": "Seed", "tags": [1, 2, 3, 4, 5, 6]}
    for appid in ids:
        hit(w, appid, **kw)
    w.query_results[frozenset({1, 2, 3})] = list(ids)
    return w


def sent(w):
    return [i for batch in w.gg_ids("by-steam-app-id") for i in batch]


# -- find_game --------------------------------------------------------------


def test_find_game_lists_matches(tmp_path):
    w = World()
    w.search_items = [
        {
            "id": 1145350,
            "name": "Hades II",
            "type": "app",
            "price": {"final": 2999},
            "platforms": {"windows": True},
            "metascore": "95",
        },
        {"id": 5, "name": "Free Thing", "type": "app", "platforms": {"windows": False}},
    ]
    out = find_game(make_ctx(tmp_path, w), "hades", limit=5)
    first, second = out["matches"]
    assert first == {
        "appid": 1145350,
        "name": "Hades II",
        "type": "app",
        "steam_price": "29.99",
        "metacritic": 95,
        "windows": True,
    }
    assert second["steam_price"] is None and second["metacritic"] is None
    assert out["meta"]["records_spent"] == 0
    json.dumps(out)


def test_find_game_steam_down(tmp_path):
    w = World()
    w.down.add("storesearch")
    with pytest.raises(ToolError) as err:
        find_game(make_ctx(tmp_path, w), "hades")
    assert err.value.code == "STEAM_UNAVAILABLE"
    assert "title search" in err.value.message


# -- similar_deals ----------------------------------------------------------


def test_similar_filters_by_channel_and_rating(tmp_path):
    w = similar_world(ids=())
    hit(w, 2001, retail="10.00", keyshop="30.00", pct=95)  # retail at low
    hit(w, 2002, retail="20.00", keyshop="20.00", pct=90)  # above low
    hit(w, 2003, retail="30.00", keyshop="10.00", pct=60)  # keyshop at low, weak
    w.query_results[frozenset({1, 2, 3})] = [2001, 2002, 2003]
    seed = parse_game("1001")

    retail = similar_deals(make_ctx(tmp_path / "a", w), seed, channel="retail")
    assert [r["appid"] for r in retail["results"]] == [2001]
    assert retail["results"][0]["qualifying_channels"] == ["retail"]
    assert retail["results"][0]["best"] == {"channel": "retail", "price": "10.00"}
    assert retail["results"][0]["ratings"]["review_pct"] == 95
    assert retail["seed"]["appid"] == SEED
    json.dumps(retail)

    either = similar_deals(make_ctx(tmp_path / "b", w), seed)
    assert {r["appid"] for r in either["results"]} == {2001, 2003}

    rated = similar_deals(make_ctx(tmp_path / "c", w), seed, min_review_pct=80)
    assert [r["appid"] for r in rated["results"]] == [2001]

    few = similar_deals(make_ctx(tmp_path / "d", w), seed, min_reviews=501)
    assert few["results"] == []

    cheap = similar_deals(make_ctx(tmp_path / "e", w), seed, max_price=Decimal(5))
    assert cheap["results"] == []

    limited = similar_deals(make_ctx(tmp_path / "f", w), seed, limit=1)
    assert len(limited["results"]) == 1


def test_similar_excludes_seed_and_caps_records(tmp_path):
    w = similar_world(ids=(SEED, 2001, 2002, 2003, 2004, 2005))
    w.apps[SEED] = {"name": "Seed", "tags": [1, 2, 3], "pct": 90}
    out = similar_deals(make_ctx(tmp_path, w), parse_game("1001"), max_records=5)
    assert str(SEED) not in sent(w)
    assert len(sent(w)) == 5
    assert w.records() == 5
    assert out["considered"] == 5

    w2 = similar_world(ids=(2001, 2002, 2003, 2004, 2005, 2006, 2007))
    out2 = similar_deals(
        make_ctx(tmp_path / "b", w2), parse_game("1001"), max_records=3
    )
    assert len(sent(w2)) == 3
    assert out2["not_priced_beyond_cap"] == 1  # one past the cap was found
    assert out2["meta"]["records_spent"] == 3


def test_similar_rating_filter_without_ratings_excludes_and_counts(tmp_path):
    w = similar_world(ids=(2001, 2002))
    w.apps[2002]["pct"] = None
    out = similar_deals(make_ctx(tmp_path, w), parse_game("1001"), min_review_pct=50)
    assert [r["appid"] for r in out["results"]] == [2001]
    assert out["excluded_no_rating"] == 1


def test_similar_rating_filter_runs_before_pricing(tmp_path):
    w = similar_world(ids=())
    hit(w, 2001, pct=95)
    hit(w, 2002, pct=40)  # low rated: must never be priced
    hit(w, 2003, pct=None)  # unrated: excluded and counted, never priced
    hit(w, 2004, pct=92)
    w.query_results[frozenset({1, 2, 3})] = [2001, 2002, 2003, 2004]
    out = similar_deals(make_ctx(tmp_path, w), parse_game("1001"), min_review_pct=90)
    assert sorted(sent(w)) == ["2001", "2004"]
    assert w.records() == 2
    assert {r["appid"] for r in out["results"]} == {2001, 2004}
    assert out["excluded_no_rating"] == 1
    assert out["considered"] == 2


def test_similar_omits_owned_key_when_playnite_unconfigured(tmp_path):
    out = similar_deals(make_ctx(tmp_path, similar_world()), parse_game("1001"))
    assert out["results"]
    assert all("owned" not in r for r in out["results"])


@pytest.mark.parametrize("service", ["query", "getitems"])
def test_similar_steam_down_is_steam_unavailable(tmp_path, service):
    w = similar_world()
    w.down.add(service)
    with pytest.raises(ToolError) as err:
        similar_deals(make_ctx(tmp_path, w), parse_game("1001"))
    assert err.value.code == "STEAM_UNAVAILABLE"
    assert w.records() == 0


def test_similar_relaxes_tags_visibly(tmp_path):
    w = World()
    w.apps[SEED] = {"name": "Seed", "tags": [1, 2, 3, 4, 5]}
    tags = {
        2001: [1, 2, 3],
        2002: [1, 2],
        2003: [1, 2, 3, 4, 5],
        2004: [1, 2, 4],
        2005: [1, 2],
        2006: [1, 2],
        2007: [1, 2],
    }
    for appid, t in tags.items():
        hit(w, appid, tags=t)
    w.query_results[frozenset({1, 2, 3})] = [2001, 2002]
    w.query_results[frozenset({1, 2})] = [2002, 2003, 2004, 2005, 2006, 2007]
    out = similar_deals(make_ctx(tmp_path, w), parse_game("1001"), max_records=5)
    assert [sorted(q) for q in w.queries] == [[1, 2, 3], [1, 2]]
    assert out["tags_used"] == [1, 2]
    assert sent(w) == ["2003", "2001", "2004", "2002", "2005"]
    assert "2006" not in sent(w) and "2007" not in sent(w)  # lowest overlap unpriced


def test_similar_results_ordered_by_pct_above_low_not_overlap(tmp_path):
    w = similar_world(ids=())
    hit(w, 2001, retail="10.50", tags=[1, 2, 3])  # 3 shared, 5% above low
    hit(w, 2002, retail="10.00", tags=[1, 2])  # 2 shared, at low
    hit(w, 2003, retail="10.00", pct=95, tags=[1])  # 1 shared, at low, better rated
    w.query_results[frozenset({1, 2, 3})] = [2001, 2002, 2003]
    out = similar_deals(make_ctx(tmp_path, w), parse_game("1001"), channel="retail")
    assert sent(w) == ["2001", "2002", "2003"]  # priced by overlap
    assert [r["appid"] for r in out["results"]] == [2003, 2002, 2001]
    assert [r["shared_tags"] for r in out["results"]] == [1, 2, 3]


def test_similar_excludes_owned_before_pricing(tmp_path):
    w = similar_world(ids=(2001, 2002, 2003))
    out = similar_deals(
        make_ctx(tmp_path, w, owned=FakeOwned(steam={2002})), parse_game("1001")
    )
    assert "2002" not in sent(w)
    assert out["excluded_owned_count"] == 1
    assert {r["appid"] for r in out["results"]} == {2001, 2003}
    assert out["results"][0]["owned"]["owned_on_steam"] is False


def test_similar_owned_notes(tmp_path):
    w = similar_world()
    out = similar_deals(make_ctx(tmp_path, w), parse_game("1001"))
    assert out["owned_unavailable"].startswith("no owned-games source configured")
    loading = similar_deals(
        make_ctx(tmp_path / "l", w, owned=FakeOwned(loading=True)), parse_game("1001")
    )
    assert "still loading" in loading["owned_unavailable"]
    assert loading["excluded_owned_count"] == 0
    kept = similar_deals(
        make_ctx(tmp_path / "k", w, owned=FakeOwned(steam={2001})),
        parse_game("1001"),
        exclude_owned=False,
    )
    assert kept["excluded_owned_count"] == 0
    assert "2001" in sent(w)


@pytest.mark.parametrize("raw", ["sub:5", "bundle:7"])
def test_similar_sub_or_bundle_seed_is_invalid_input(tmp_path, raw):
    with pytest.raises(ToolError) as err:
        similar_deals(make_ctx(tmp_path, similar_world()), parse_game(raw))
    assert err.value.code == "INVALID_INPUT"
    assert "single Steam app" in err.value.message


def test_similar_one_batched_items_call_for_candidates(tmp_path):
    w = similar_world(ids=(2001, 2002, 2003))
    similar_deals(make_ctx(tmp_path, w), parse_game("1001"))
    assert w.getitems_calls == [[SEED], [2001, 2002, 2003]]


def test_find_game_negative_limit_returns_nothing(tmp_path):
    w = World()
    w.search_items = [
        {"id": i, "name": f"G{i}", "type": "app", "platforms": {"windows": True}}
        for i in (1, 2, 3)
    ]
    out = find_game(make_ctx(tmp_path, w), "g", limit=-1)
    assert out["matches"] == []


def test_similar_candidates_getitems_failure_uses_search_wording(tmp_path):
    w = similar_world()
    ctx = make_ctx(tmp_path, w)
    ctx.steam.items(
        [SEED]
    )  # seed cached, so the candidates' call is the one that fails
    w.down.add("getitems")
    with pytest.raises(ToolError) as err:
        similar_deals(ctx, parse_game("1001"))
    assert err.value.code == "STEAM_UNAVAILABLE"
    assert "similar-game search" in err.value.message
    assert w.records() == 0


def test_similar_slug_seed_with_search_down_is_steam_unavailable(tmp_path):
    w = similar_world()
    w.prices["by-slug"]["seed-game"] = gp("Seed", "seed-game", "5.00", None)
    w.down.add("storesearch")
    with pytest.raises(ToolError) as err:
        similar_deals(make_ctx(tmp_path, w), parse_game("slug:seed-game"))
    assert err.value.code == "STEAM_UNAVAILABLE"
    assert "title search" in err.value.message


def test_similar_owned_results_do_not_stop_relaxation(tmp_path):
    w = similar_world(ids=(2001, 2002, 2003, 2004, 2005))
    w.query_results[frozenset({1, 2})] = [2004, 2005]
    owned = FakeOwned(steam={2001, 2002})
    out = similar_deals(
        make_ctx(tmp_path, w, owned=owned), parse_game("1001"), max_records=2
    )
    assert [sorted(q) for q in w.queries] == [[1, 2, 3], [1, 2]]
    assert out["tags_used"] == [1, 2]
    assert out["excluded_owned_count"] == 2
    assert not {"2001", "2002"} & set(sent(w))
