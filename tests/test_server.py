import json
import logging

import anyio
import pytest
from mcp.client import Client
from wf_world import World, gp, make_ctx

from ggdeals_mcp_lobster import __main__ as entry
from ggdeals_mcp_lobster import server as server_mod
from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.context import AppContext
from ggdeals_mcp_lobster.credentials import KeyLookup
from ggdeals_mcp_lobster.owned import OwnedSource
from ggdeals_mcp_lobster.quota import QuotaLedger
from ggdeals_mcp_lobster.server import create_server
from ggdeals_mcp_lobster.steam import SteamClient
from ggdeals_mcp_lobster.workflows.status import refresh_owned, status

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("fake_secret_logs")]

TOOLS = {
    "find_game",
    "deal_verdict",
    "bundle_check",
    "edition_value",
    "similar_deals",
    "evaluate_bundle",
    "bundles_ending_soon",
    "price_check_list",
    "price_check_wishlist",
    "is_good_price",
    "status",
    "refresh_owned",
    "lookup_prices",
    "lookup_bundles",
}
TOKEN = "PLAYTOKEN-abc123"


def world():
    w = World()
    w.prices["by-steam-app-id"]["620"] = gp("Portal 2", "portal-2", "9.99", "4.00")
    w.prices["by-steam-sub-id"]["7877"] = gp(
        "Portal Pack", "portal-pack", "5.00", "3.00"
    )
    return w


async def call(server, name, **args):
    async with Client(server) as client:
        return await client.call_tool(name, args)


def body(result):
    return json.loads(result.content[0].text)


def playnite_ctx(tmp_path, w):
    ctx = make_ctx(tmp_path, w)

    def handler(request):
        import httpx2

        return httpx2.Response(500, text=f"denied {TOKEN}")

    from conftest import mock_http

    ctx.owned = OwnedSource(
        "http://bridge.invalid",
        KeyLookup(TOKEN, "env", tmp_path / ".env"),
        ctx.cache,
        http=mock_http(handler),
    )
    return ctx


async def test_lists_fourteen_tools_with_readonly_annotations(tmp_path):
    server = create_server(make_ctx(tmp_path, world()))
    async with Client(server) as client:
        listed = await client.list_tools()
        instructions = client.instructions
    tools = {t.name: t for t in listed.tools}
    assert set(tools) == TOOLS
    for name, tool in tools.items():
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is (name != "status")
    assert "never ask the user for the api key" in instructions.lower()
    assert tools["price_check_list"].description
    assert "app ID" in tools["price_check_list"].description


async def test_game_param_accepts_url_and_prefix_forms(tmp_path):
    w = world()
    server = create_server(make_ctx(tmp_path, w))
    async with Client(server) as client:
        r1 = await client.call_tool(
            "deal_verdict", {"game": "https://store.steampowered.com/app/620/"}
        )
        r2 = await client.call_tool("deal_verdict", {"game": "sub:7877"})
    assert not r1.is_error and not r2.is_error
    assert w.gg_ids("by-steam-app-id") == [["620"]]
    assert w.gg_ids("by-steam-sub-id") == [["7877"]]


async def test_deal_verdict_end_to_end(tmp_path):
    w = world()
    server = create_server(make_ctx(tmp_path, w))
    result = await call(server, "deal_verdict", game="620", near_pct="0.2")
    assert not result.is_error
    data = body(result)
    assert data["game"]["title"] == "Portal 2"
    assert data["meta"]["region"] == "us"
    assert result.structured_content == data


async def test_status_never_contains_key(tmp_path):
    ctx = make_ctx(tmp_path, world())
    text = json.dumps(status(ctx))
    assert "FAKEKEY" not in text
    data = status(ctx)
    assert data["key_configured"] is True
    assert data["key_source"] == "env"
    assert data["region"] == "us"
    assert data["playnite"]["configured"] is False
    assert "available" in data["quota"]
    result = await call(create_server(ctx), "status")
    assert "FAKEKEY" not in result.content[0].text


async def test_status_and_errors_never_contain_playnite_token(tmp_path):
    w = world()
    w.down.add("storesearch")
    ctx = playnite_ctx(tmp_path, w)
    texts = []
    async with Client(create_server(ctx)) as client:
        started = await client.call_tool("refresh_owned", {})
        assert body(started)["started"] is True
        for _ in range(250):  # the load thread ends right after loading flips off
            if not ctx.owned.status().loading:
                break
            await anyio.sleep(0.02)
        assert not ctx.owned.status().loading
        texts.append(started.content[0].text)
        final = await client.call_tool("status", {})
        texts.append(final.content[0].text)
        steam = await client.call_tool("find_game", {"title": "portal"})
        texts.append(steam.content[0].text)
        bad = await client.call_tool("deal_verdict", {"game": "999"})
        texts.append(bad.content[0].text)
    playnite = body(final)["playnite"]
    assert playnite["configured"] is True
    assert playnite["reachable"] is False
    assert "HTTP 500" in playnite["error"]
    assert steam.is_error and body(steam)["code"] == "STEAM_UNAVAILABLE"
    assert bad.is_error and body(bad)["code"] == "NOT_FOUND"
    for text in texts:
        assert TOKEN not in text


async def test_two_sessions_both_work(tmp_path):
    server = create_server(make_ctx(tmp_path, world()))
    for _ in range(2):
        result = await call(server, "deal_verdict", game="620")
        assert not result.is_error
        assert body(result)["game"]["title"] == "Portal 2"


@pytest.mark.parametrize("value", [True, False])
async def test_boolean_price_is_invalid_input(tmp_path, value):
    w = world()
    server = create_server(make_ctx(tmp_path, w))
    result = await call(
        server, "is_good_price", game="620", price=value, channel="retail"
    )
    assert result.is_error is True
    assert body(result)["code"] == "INVALID_INPUT"
    assert w.gg_requests == []


async def test_boolean_near_pct_is_invalid_input(tmp_path):
    result = await call(
        create_server(make_ctx(tmp_path, world())),
        "deal_verdict",
        game="620",
        near_pct=True,
    )
    assert body(result)["code"] == "INVALID_INPUT"


async def test_logs_never_contain_the_key(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="httpx2")
    server = create_server(make_ctx(tmp_path, world()))
    result = await call(server, "deal_verdict", game="620")
    assert not result.is_error
    assert "HTTP Request" in caplog.text
    assert "key=" + "*" * 3 in caplog.text
    assert "FAKEKEY" not in caplog.text


async def test_refresh_owned_unconfigured_says_how(tmp_path):
    ctx = make_ctx(tmp_path, world())
    out = refresh_owned(ctx)
    assert out["started"] is False
    assert out["playnite"]["configured"] is False
    assert "PLAYNITE_BRIDGE_URL" in out["note"]
    assert "meta" in out


async def test_missing_key_tool_returns_structured_error(tmp_path):
    ctx = make_ctx(tmp_path, world())
    ctx._gg = None
    ctx.key = KeyLookup(None, None, tmp_path / "cfg" / ".env")
    result = await call(create_server(ctx), "deal_verdict", game="620")
    assert result.is_error is True
    err = body(result)
    assert err["code"] == "MISSING_API_KEY"
    assert "keyring set" in err["message"]


async def test_tool_error_is_error_result_with_json_body(tmp_path):
    result = await call(
        create_server(make_ctx(tmp_path, world())), "deal_verdict", game="999"
    )
    assert result.is_error is True
    assert body(result)["code"] == "NOT_FOUND"


async def test_unexpected_exception_is_redacted(tmp_path, monkeypatch):
    ctx = playnite_ctx(tmp_path, world())

    def boom(*a, **k):
        raise RuntimeError(
            f"x https://api.gg.deals/v1/prices?key=FAKEKEY y FAKEKEY {TOKEN}"
        )

    monkeypatch.setattr(ctx.steam, "search", boom)
    result = await call(create_server(ctx), "find_game", title="portal")
    assert result.is_error is True
    err = body(result)
    assert err["code"] == "UPSTREAM_ERROR"
    assert "FAKEKEY" not in result.content[0].text
    assert TOKEN not in result.content[0].text
    assert "***" in err["message"]


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("is_good_price", {"game": "620", "price": "abc", "channel": "retail"}),
        ("is_good_price", {"game": "620", "price": "-1", "channel": "retail"}),
        ("is_good_price", {"game": "620", "price": "NaN", "channel": "retail"}),
        ("is_good_price", {"game": "620", "price": "Infinity", "channel": "retail"}),
        ("deal_verdict", {"game": "620", "near_pct": 1.5}),
        ("deal_verdict", {"game": "620", "near_pct": -0.1}),
        ("deal_verdict", {"game": "620", "near_pct": "nan"}),
        ("price_check_list", {"games": ["620"], "near_pct": "2"}),
        ("evaluate_bundle", {"title": "   "}),
        ("find_game", {"title": "x", "limit": -1}),
        ("edition_value", {"game": "620", "max_records": -1}),
        ("similar_deals", {"game": "620", "limit": -1}),
        ("similar_deals", {"game": "620", "max_records": -5}),
        ("evaluate_bundle", {"max_records": -1}),
        ("bundles_ending_soon", {"days": -1}),
        ("bundles_ending_soon", {"max_tier_price": "-3"}),
        ("similar_deals", {"game": "620", "max_price": "x"}),
    ],
)
async def test_bad_input_is_a_structured_error_with_no_requests(tmp_path, tool, args):
    w = world()
    result = await call(create_server(make_ctx(tmp_path, w)), tool, **args)
    assert result.is_error is True
    assert body(result)["code"] == "INVALID_INPUT"
    assert w.gg_requests == [] and w.steam_requests == []


async def test_valid_boundary_values_pass(tmp_path):
    w = world()
    server = create_server(make_ctx(tmp_path, w))
    async with Client(server) as client:
        zero = {"game": "620", "price": 0, "channel": "retail"}
        r = await client.call_tool("is_good_price", zero)
        assert not r.is_error
        r = await client.call_tool("deal_verdict", {"game": "620", "near_pct": 1})
        assert not r.is_error


async def test_run_stdio_wires_redaction_background_load_and_run(tmp_path, monkeypatch):
    ctx = playnite_ctx(tmp_path, world())
    ctx.key = KeyLookup("FAKEKEY", "env", tmp_path / ".env")
    calls = []
    monkeypatch.setattr(server_mod, "build_context", lambda: ctx)
    monkeypatch.setattr(
        server_mod, "install_log_redaction", lambda secrets: calls.append(list(secrets))
    )
    monkeypatch.setattr(
        ctx.owned, "start_background_load", lambda force=False: calls.append("load")
    )
    monkeypatch.setattr(
        server_mod.MCPServer,
        "run",
        lambda self, transport="stdio": calls.append(transport),
    )
    server_mod.run_stdio()
    assert calls == [["FAKEKEY", TOKEN], "load", "stdio"]


def test_context_close_closes_only_clients_it_created(tmp_path):
    cache = Cache(tmp_path / "c.sqlite3")
    own = AppContext(
        SteamClient(cache),
        cache,
        QuotaLedger(cache.path),
        KeyLookup("FAKEKEY", "env", tmp_path / ".env"),
    )
    gg = own.gg
    own.close()
    assert gg._http.is_closed and own.steam._http.is_closed

    injected = make_ctx(tmp_path, world())
    injected.close()
    assert not injected.steam._http.is_closed
    assert not injected._gg._http.is_closed


def test_run_stdio_closes_clients_even_when_run_fails(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, world())
    closed = []
    monkeypatch.setattr(ctx, "close", lambda: closed.append(True))
    monkeypatch.setattr(server_mod, "build_context", lambda: ctx)
    monkeypatch.setattr(server_mod, "install_log_redaction", lambda s: None)

    def boom(self, transport="stdio"):
        raise RuntimeError("stop")

    monkeypatch.setattr(server_mod.MCPServer, "run", boom)
    with pytest.raises(RuntimeError):
        server_mod.run_stdio()
    assert closed == [True]


def test_main_module_exposes_main():
    assert callable(entry.main)


def test_owned_source_token_value_and_close(tmp_path):
    cache = Cache(tmp_path / "c.sqlite3")
    lookup = KeyLookup(TOKEN, "env", tmp_path / ".env")
    own = OwnedSource("http://bridge.invalid", lookup, cache)
    assert own.token_value() == TOKEN
    own.close()  # nothing created yet: no-op
    http = own._client()
    own.close()
    assert http.is_closed


async def test_null_price_is_invalid_input_and_sends_nothing(tmp_path):
    w = world()
    server = create_server(make_ctx(tmp_path, w))
    result = await call(
        server, "is_good_price", game="620", price=None, channel="retail"
    )
    assert result.is_error is True
    assert body(result)["code"] == "INVALID_INPUT"
    assert w.gg_requests == [] and w.steam_requests == []


def _cache_bytes(ctx) -> bytes:
    data = b""
    for suffix in ("", "-wal", "-shm"):
        part = ctx.cache.path.with_name(ctx.cache.path.name + suffix)
        if part.exists():
            data += part.read_bytes()
    return data.lower()


async def test_find_game_url_with_key_never_reaches_steam_or_cache(tmp_path):
    w = world()
    ctx = playnite_ctx(tmp_path, w)
    pasted = "https://api.gg.deals/v1/prices/by-steam-app-id/?ids=620&key=FAKEKEY"
    for title in (pasted, f"portal FAKEKEY {TOKEN}"):
        result = await call(create_server(ctx), "find_game", title=title)
        assert result.is_error is not True
    assert w.steam_requests
    for request in w.steam_requests:
        text = str(request.url)
        assert "FAKEKEY" not in text and TOKEN not in text
    cached = _cache_bytes(ctx)
    assert b"fakekey" not in cached and TOKEN.lower().encode() not in cached
    assert "FAKEKEY" not in json.dumps(body(result))


async def test_title_secret_is_scrubbed_in_game_tools_too(tmp_path):
    w = world()
    ctx = make_ctx(tmp_path, w)
    result = await call(create_server(ctx), "deal_verdict", game="portal FAKEKEY")
    assert w.steam_requests
    assert all("FAKEKEY" not in str(r.url) for r in w.steam_requests)
    assert b"fakekey" not in _cache_bytes(ctx)
    assert "FAKEKEY" not in json.dumps(body(result))


async def test_evaluate_bundle_has_no_page_token_and_title_is_required(tmp_path):
    server = create_server(make_ctx(tmp_path, world()))
    async with Client(server) as client:
        tool = next(
            t for t in (await client.list_tools()).tools if t.name == "evaluate_bundle"
        )
        assert "page_token" not in tool.input_schema["properties"]
        assert "token" not in (tool.description or "")
        result = await client.call_tool("evaluate_bundle", {})
    assert result.is_error is True
    assert body(result)["code"] == "INVALID_INPUT"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("deal_verdict", {"game": "  "}),
        ("lookup_prices", {"id_type": "app", "ids": []}),
        ("lookup_prices", {"id_type": "app", "ids": ["x1"]}),
        ("edition_value", {"game": "sub:5"}),
        ("similar_deals", {"game": "bundle:7"}),
    ],
)
async def test_input_errors_are_invalid_input_not_not_found(tmp_path, tool, args):
    result = await call(create_server(make_ctx(tmp_path, world())), tool, **args)
    assert result.is_error is True
    assert body(result)["code"] == "INVALID_INPUT"


async def test_status_explains_url_without_token(tmp_path):
    ctx = make_ctx(tmp_path, world())
    ctx.owned = OwnedSource(
        "http://bridge.invalid", KeyLookup(None, None, tmp_path / ".env"), ctx.cache
    )
    out = body(await call(create_server(ctx), "status"))
    assert out["playnite"]["configured"] is False
    assert out["playnite"]["error"] == (
        "PLAYNITE_BRIDGE_URL is set but no playnite_token was found"
    )


# -- Steam account: wishlist, owned games, secrets ------------------------------


def steam_ctx(tmp_path, w, fake, key=None, profile=None):
    from test_steam_account import SID, STEAM_KEY, account

    ctx = make_ctx(tmp_path, w)
    ctx.steam_account = account(
        tmp_path / "steam",
        fake,
        profile=profile or SID,
        key=STEAM_KEY if key is None else key,
    )
    return ctx


def wishlist_world():
    w = world()
    w.prices["by-steam-app-id"]["1145350"] = gp("Hades II", "hades-ii", "29.99", "20")
    w.prices["by-steam-app-id"]["400"] = gp("Portal", "portal", "9.99", "2.00")
    w.prices["by-steam-app-id"]["220"] = gp("Half-Life 2", "half-life-2", "9.99", "3")
    return w


async def test_price_check_wishlist_caps_and_drops_owned(tmp_path):
    from test_steam_account import SID, FakeSteam

    w = wishlist_world()
    fake = FakeSteam()  # wishlist 1145350, 620, 400, 220; Steam owns 620, 400, 70
    server = create_server(steam_ctx(tmp_path, w, fake))
    result = await call(
        server, "price_check_wishlist", exclude_owned=True, max_records=1
    )
    assert not result.is_error
    data = body(result)
    assert data["wishlist"] == {"steam_id": SID, "size": 4}
    assert [r["game"]["title"] for r in data["results"]] == ["Hades II"]
    assert data["results"][0]["owned"]["owned_per"] == "steam"
    excluded = [e["game"]["appid"] for e in data["excluded_owned"]]
    assert excluded == [620, 400]  # dropped before pricing, outside the cap
    assert data["not_checked_over_cap"] == [{"input": "220", "appid": 220}]
    assert "max_records is 1" in data["not_checked_note"]
    assert w.gg_ids("by-steam-app-id") == [["1145350"]]


async def test_price_check_wishlist_private_says_how_to_fix(tmp_path):
    from test_steam_account import FakeSteam, fixture

    fake = FakeSteam()
    fake.wishlist = fixture("wishlist_empty.json")
    fake.profile = fixture("profile_friendsonly.xml")
    server = create_server(steam_ctx(tmp_path, wishlist_world(), fake))
    result = await call(server, "price_check_wishlist")
    assert result.is_error
    err = body(result)
    assert err["code"] == "NOT_FOUND"
    assert "steamcommunity.com/my/edit/settings" in err["message"]
    assert "Game details" in err["message"]


async def test_price_check_wishlist_without_profile(tmp_path):
    server = create_server(make_ctx(tmp_path, wishlist_world()))
    result = await call(server, "price_check_wishlist")
    assert result.is_error
    assert body(result)["code"] == "MISSING_STEAM_ID"


async def test_steam_key_never_in_any_output(tmp_path, caplog):
    import httpx2
    from test_steam_account import STEAM_KEY, FakeSteam

    caplog.set_level(logging.DEBUG)
    ctx = steam_ctx(tmp_path, wishlist_world(), FakeSteam())
    server_mod.install_log_redaction(server_mod.secrets_of(ctx))
    assert STEAM_KEY in server_mod.secrets_of(ctx)
    server = create_server(ctx)
    texts = []
    for name, args in [
        ("status", {}),
        ("refresh_owned", {}),
        ("deal_verdict", {"game": "620"}),
        ("price_check_wishlist", {"exclude_owned": True}),
    ]:
        texts.append((await call(server, name, **args)).content[0].text)
    fake = FakeSteam()
    fake.fail = httpx2.ConnectError(f"https://api.steampowered.com/?key={STEAM_KEY}")
    broken = create_server(steam_ctx(tmp_path / "b", wishlist_world(), fake))
    for name in ("status", "refresh_owned", "price_check_wishlist"):
        texts.append((await call(broken, name)).content[0].text)
    joined = " ".join(texts)
    assert STEAM_KEY not in joined
    assert STEAM_KEY not in caplog.text
    data = json.loads(texts[0])
    assert data["steam_account"]["key_configured"] is True
    assert json.loads(texts[1])["steam_refreshed"] is True
    assert json.loads(texts[2])["owned"]["owned_per"] == "steam"
