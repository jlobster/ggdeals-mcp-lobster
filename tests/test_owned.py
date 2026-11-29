import json
import logging
import threading
from pathlib import Path

import httpx2
import pytest
from conftest import mock_http

from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.credentials import KeyLookup
from ggdeals_mcp_lobster.owned import (
    DETAIL_SOURCES,
    FAMILY_SOURCES,
    HUMBLE_KEY_LABEL,
    HUMBLE_KEYS_PLUGIN,
    LIST_TTL,
    STEAM_LIBRARY_PLUGIN,
    OwnedSource,
    OwnedUnavailable,
    classify,
    normalize_title,
)

FIX = Path(__file__).parent / "fixtures" / "playnite"
PAGE1 = json.loads((FIX / "games_page1.json").read_text(encoding="utf-8"))
PAGE2 = json.loads((FIX / "games_page2.json").read_text(encoding="utf-8"))
DETAILS = json.loads((FIX / "details.json").read_text(encoding="utf-8"))
URL = "http://bridge.test:9999"
TOKEN = "PNTOKEN"

G_PORTAL2, G_HUMBLE, G_EPIC, G_FAMILY, G_APRIL = (g["id"] for g in PAGE1["games"])
G_HIDDEN = PAGE2["games"][0]["id"]


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Bridge:
    """A fake Playnite Bridge recording every request."""

    def __init__(self):
        self.games = [*PAGE1["games"], *PAGE2["games"]]
        self.details = dict(DETAILS)
        self.requests: list[httpx2.Request] = []
        self.fail: Exception | int | None = None
        self.page_size = 5

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if isinstance(self.fail, Exception):
            raise self.fail
        if isinstance(self.fail, int):
            return httpx2.Response(self.fail, json={"error": "nope"})
        path = request.url.path
        if path == "/api/games":
            offset = int(request.url.params["offset"])
            page = self.games[offset : offset + self.page_size]
            return httpx2.Response(
                200,
                json={
                    "total": len(self.games),
                    "offset": offset,
                    "limit": 5000,
                    "games": page,
                },
            )
        guid = path.rsplit("/", 1)[-1]
        game = next((g for g in self.games if g["id"] == guid), None)
        if game is None:
            return httpx2.Response(404, json={})
        doc = self.details.get(guid, {**game, "gameId": "1", "pluginId": "x"})
        return httpx2.Response(200, json=doc)

    @property
    def list_requests(self):
        return [r for r in self.requests if r.url.path == "/api/games"]

    @property
    def detail_guids(self):
        return [
            r.url.path.rsplit("/", 1)[-1]
            for r in self.requests
            if r.url.path != "/api/games"
        ]


def make(tmp_path, bridge=None, clock=None, url=URL, token=TOKEN):
    bridge = bridge or Bridge()
    clock = clock or Clock()
    cache = Cache(tmp_path / "c.sqlite3", clock=clock)
    src = OwnedSource(
        url,
        KeyLookup(token, "env" if token else None, tmp_path / ".env"),
        cache,
        http=mock_http(bridge.handler),
        clock=clock,
    )
    return src, bridge, cache, clock


def test_not_configured_returns_none_and_no_http(tmp_path):
    def boom(request):
        raise AssertionError("no HTTP expected")

    cache = Cache(tmp_path / "c.sqlite3")
    lookup = KeyLookup(None, None, tmp_path / ".env")
    for url, key in (
        (None, lookup),
        (URL, lookup),
        (None, KeyLookup("t", "env", Path())),
    ):
        src = OwnedSource(url, key, cache, http=mock_http(boom))
        assert src.configured is False
        assert src.load() is None
        assert src.load(force=True) is None
        assert src.flags(620, "x") is None
        assert src.current() is None
        assert src.status().configured is False


def test_pages_until_total(tmp_path):
    src, bridge, *_ = make(tmp_path)
    assert src.load() is not None
    reqs = bridge.list_requests
    assert [r.url.params["offset"] for r in reqs] == ["0", "5"]
    assert all(r.url.params["hidden"] == "true" for r in reqs)
    assert all(r.url.params["limit"] == "5000" for r in reqs)
    assert all(r.headers["Authorization"] == f"Bearer {TOKEN}" for r in bridge.requests)


def test_details_only_for_steam_family_sources(tmp_path):
    src, bridge, *_ = make(tmp_path)
    src.load()
    assert sorted(bridge.detail_guids) == sorted(
        [G_PORTAL2, G_HUMBLE, G_FAMILY, G_HIDDEN]
    )


def test_constants():
    assert DETAIL_SOURCES == {"Steam", "Steam Family Sharing", "Steam Family Group"}
    assert FAMILY_SOURCES < DETAIL_SOURCES


@pytest.mark.parametrize(
    ("source", "guid", "expected"),
    [
        ("Steam", G_PORTAL2, ("owned_on_steam", 620, None)),
        ("Steam", G_HUMBLE, ("elsewhere", 400, HUMBLE_KEY_LABEL)),
        ("Epic", None, ("elsewhere", None, "Epic")),
        ("Steam Family Sharing", G_FAMILY, ("family_shared", 977950, None)),
        ("April 2024", None, ("ignore", None, None)),
        ("Steam", G_HIDDEN, ("owned_on_steam", 247120, None)),
    ],
)
def test_classify_table(source, guid, expected):
    detail = DETAILS[guid] if guid else None
    assert classify(source, detail) == expected


def test_classify_edge_cases():
    odd = {"gameId": "abc", "pluginId": STEAM_LIBRARY_PLUGIN}
    assert classify("Steam", odd) == ("elsewhere", None, "Steam (unrecognized entry)")
    other = {"gameId": "620", "pluginId": "some-other-plugin"}
    assert classify("Steam", other) == ("elsewhere", None, "Steam (unrecognized entry)")
    assert classify("Steam", None) == ("elsewhere", None, "Steam (unrecognized entry)")
    nolink = {"gameId": "k_steam_x", "pluginId": HUMBLE_KEYS_PLUGIN, "links": []}
    assert classify("Steam", nolink) == ("elsewhere", None, HUMBLE_KEY_LABEL)
    fam = {"gameId": "nope", "pluginId": "p"}
    assert classify("Steam Family Group", fam) == ("family_shared", None, None)
    assert classify("Steam Family Group", None) == ("family_shared", None, None)
    assert classify("December 1999", None) == ("ignore", None, None)
    assert classify("April 2024 extra", None) == ("elsewhere", None, "April 2024 extra")


def test_normalize_title_symbols():
    assert normalize_title("Tom Clancy's Rainbow Six® Siege") == normalize_title(
        "Tom Clancy’s Rainbow Six Siege"
    )
    assert normalize_title("Hades II") != normalize_title("Hades")
    assert normalize_title("Game™  ©  Name") == "game name"
    assert normalize_title("“Quoted”") == '"quoted"'


def test_flags(tmp_path):
    src, *_ = make(tmp_path)
    src.load()
    f = src.flags(620, None)
    assert f.owned_on_steam and not f.family_shared and f.owned_elsewhere == []
    assert src.flags(247120, None).owned_on_steam
    f = src.flags(977950, None)
    assert f.family_shared and not f.owned_on_steam
    assert src.flags(400, None).owned_elsewhere == [HUMBLE_KEY_LABEL]
    assert src.flags(None, "hades").owned_elsewhere == ["Epic"]
    f = src.flags(None, "Hades II")
    assert not f.owned_on_steam and not f.family_shared and f.owned_elsewhere == []
    assert src.flags(None, "PORTAL  2").owned_on_steam
    assert not src.flags(4000, "Portal 2").owned_on_steam
    f = src.flags(None, "April Pick")
    assert not f.owned_on_steam and f.owned_elsewhere == []


def test_incremental_details(tmp_path):
    src, bridge, *_ = make(tmp_path)
    src.load()
    bridge.requests.clear()
    new = {
        "id": "77777777-7777-4777-8777-777777777777",
        "name": "New One",
        "source": "Steam",
        "hidden": False,
    }
    bridge.games.append(new)
    bridge.details[new["id"]] = {
        **new,
        "gameId": "730",
        "pluginId": STEAM_LIBRARY_PLUGIN,
        "links": [],
    }
    src.load(force=True)
    assert bridge.detail_guids == [new["id"]]
    assert src.flags(730, None).owned_on_steam
    bridge.requests.clear()
    bridge.games = [g for g in bridge.games if g["id"] != G_HIDDEN]
    src.load(force=True)
    assert bridge.detail_guids == []
    assert not src.flags(247120, None).owned_on_steam
    # the dropped GUID is re-fetched if it comes back
    bridge.games.append(PAGE2["games"][0])
    bridge.requests.clear()
    src.load(force=True)
    assert bridge.detail_guids == [G_HIDDEN]


def test_source_change_refetches_detail(tmp_path):
    src, bridge, *_ = make(tmp_path)
    src.load()
    bridge.requests.clear()
    for g in bridge.games:
        if g["id"] == G_FAMILY:
            g["source"] = "Steam Family Group"
    src.load(force=True)
    assert bridge.detail_guids == [G_FAMILY]


def test_failed_detail_is_retried(tmp_path):
    src, bridge, *_ = make(tmp_path)
    real = bridge.handler

    def flaky(request):
        if request.url.path.endswith(G_FAMILY):
            bridge.requests.append(request)
            return httpx2.Response(500, json={})
        return real(request)

    src._http = mock_http(flaky)
    lst = src.load()
    assert 977950 not in lst.family_appids
    src._http = mock_http(real)
    bridge.requests.clear()
    lst = src.load(force=True)
    assert bridge.detail_guids == [G_FAMILY]
    assert 977950 in lst.family_appids


def test_cache_ttl_and_force_refresh(tmp_path):
    src, bridge, _, clock = make(tmp_path)
    first = src.load()
    n = len(bridge.requests)
    clock.now += LIST_TTL - 10
    again = src.load()
    assert len(bridge.requests) == n
    assert again.steam_appids == first.steam_appids
    src.load(force=True)
    assert len(bridge.list_requests) == 4
    clock.now += LIST_TTL + 10
    src.load()
    assert len(bridge.list_requests) == 6


def test_unreachable_uses_stale_cache_then_errors(tmp_path):
    src, bridge, _, clock = make(tmp_path)
    src.load()
    bridge.fail = httpx2.ConnectError("down")
    clock.now += 86400
    lst = src.load()
    assert lst.stale is True and 620 in lst.steam_appids
    assert src.status().reachable is False
    assert src.flags(620, None).owned_on_steam
    clock.now += 7 * 86400
    with pytest.raises(OwnedUnavailable) as exc:
        src.load(force=True)
    assert exc.value.reason


def test_bad_json_and_non_200_raise_without_cache(tmp_path):
    src, bridge, *_ = make(tmp_path)
    bridge.fail = 503
    with pytest.raises(OwnedUnavailable) as exc:
        src.load()
    assert "503" in exc.value.reason
    bridge.fail = None
    src._http = mock_http(lambda r: httpx2.Response(200, content=b"not json"))
    with pytest.raises(OwnedUnavailable):
        src.load()
    src._http = mock_http(lambda r: httpx2.Response(200, json={"games": "x"}))
    with pytest.raises(OwnedUnavailable):
        src.load()
    src._http = mock_http(lambda r: httpx2.Response(302, headers={"location": "/x"}))
    with pytest.raises(OwnedUnavailable):
        src.load()


def test_background_load_progress(tmp_path):
    src, bridge, *_ = make(tmp_path)
    release = threading.Event()
    entered = threading.Event()
    real = bridge.handler

    def blocking(request):
        if request.url.path != "/api/games":
            entered.set()
            assert release.wait(10)
        return real(request)

    src._http = mock_http(blocking)
    assert src.start_background_load() is True
    assert src.start_background_load() is False
    assert entered.wait(10)
    st = src.status()
    assert st.loading is True
    assert isinstance(st.progress, tuple) and st.progress[1] == 4
    assert src.flags(620, None) is None
    release.set()
    src._thread.join(10)
    assert src.status().loading is False
    assert src.status().progress is None
    assert src.flags(620, None).owned_on_steam
    assert src.start_background_load() is True
    src._thread.join(10)


def test_token_never_leaks(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    src, bridge, _cache, _ = make(tmp_path)
    bridge.fail = 401
    with pytest.raises(OwnedUnavailable) as exc:
        src.load()
    reasons = [exc.value.reason]
    assert exc.value.__context__ is None or TOKEN not in repr(exc.value.__context__)
    bridge.fail = httpx2.ConnectError(f"refused Authorization: Bearer {TOKEN}")
    with pytest.raises(OwnedUnavailable) as exc:
        src.load()
    reasons.append(exc.value.reason)
    assert exc.value.__cause__ is None and exc.value.__context__ is None
    bridge.fail = None
    src.load()
    for text in (*reasons, repr(src), repr(src.status()), caplog.text):
        assert TOKEN not in text
    blob = b"".join(p.read_bytes() for p in tmp_path.glob("c.sqlite3*") if p.is_file())
    assert blob and TOKEN.encode() not in blob
    assert URL.encode() not in blob


def test_status_reports_counts_and_age(tmp_path):
    src, _, _, clock = make(tmp_path)
    st = src.status()
    assert st.configured and not st.loading and st.progress is None
    assert st.reachable is None and st.steam_count is None and st.age_seconds is None
    src.load()
    clock.now += 120
    st = src.status()
    assert st.reachable is True and st.error is None
    assert st.steam_count == 2  # 620 and hidden 247120
    assert st.family_count == 1
    assert st.elsewhere_count == 2  # Humble key + Epic Hades
    assert st.age_seconds == 120


def test_cached_list_available_to_new_instance_without_http(tmp_path):
    src, _, cache, clock = make(tmp_path)
    src.load()
    other = OwnedSource(
        URL,
        KeyLookup(TOKEN, "env", tmp_path / ".env"),
        cache,
        http=mock_http(lambda r: (_ for _ in ()).throw(AssertionError("no HTTP"))),
        clock=clock,
    )
    assert other.current() is not None
    assert other.flags(620, None).owned_on_steam


def test_in_memory_list_ages_out(tmp_path):
    src, bridge, _, clock = make(tmp_path)
    src.load()
    assert src.current().stale is False
    clock.now += 13 * 3600
    assert src.current().stale is True
    assert src.flags(620, None).owned_on_steam
    clock.now += 7 * 86400 - 13 * 3600 + 86400
    bridge.fail = httpx2.ConnectError("down")
    with pytest.raises(OwnedUnavailable):
        src.load(force=True)
    assert src.current() is None
    assert src.flags(620, None) is None


def test_partial_failure_marks_incomplete_and_retries_on_plain_load(tmp_path):
    src, bridge, *_ = make(tmp_path)
    real = bridge.handler
    src._http = mock_http(
        lambda r: (
            httpx2.Response(500, json={}) if r.url.path.endswith(G_FAMILY) else real(r)
        )
    )
    lst = src.load()
    assert lst.incomplete == 1
    assert src.status().error == (
        "1 of 4 details failed; owned flags may be missing some games"
    )
    src._http = mock_http(real)
    bridge.requests.clear()
    lst = src.load()  # plain load re-lists because the cached list is incomplete
    assert bridge.detail_guids == [G_FAMILY]
    assert lst.incomplete == 0 and 977950 in lst.family_appids
    assert src.status().error is None
    bridge.requests.clear()
    src.load()
    assert bridge.requests == []


def test_humble_key_with_link_matches_by_appid_not_title(tmp_path):
    src, *_ = make(tmp_path)
    lst = src.load()
    assert lst.elsewhere_by_appid == {400: [HUMBLE_KEY_LABEL]}
    assert "portal" not in lst.elsewhere_by_title
    assert src.flags(None, "Portal").owned_elsewhere == []
    assert src.flags(400, None).owned_elsewhere == [HUMBLE_KEY_LABEL]


def test_unexpected_error_is_recorded_without_its_text(tmp_path):
    src, _, cache, _ = make(tmp_path)
    cache.put("playnite", "details", "-", "map", {G_PORTAL2: {"source": "Steam"}})
    with pytest.raises(KeyError):
        src.load()
    st = src.status()
    assert st.reachable is None
    assert st.error == "unexpected error while loading (KeyError)"
    assert "kind" not in st.error
    assert src.start_background_load() is True
    src._thread.join(10)
    st = src.status()
    assert st.loading is False and st.reachable is None
    assert st.error == "unexpected error while loading (KeyError)"


def test_stale_list_triggers_one_background_load(tmp_path):
    src, bridge, _, clock = make(tmp_path)
    src.load()
    loads = len(bridge.list_requests)
    assert src.current().stale is False
    assert len(bridge.list_requests) == loads  # fresh: no reload
    clock.now += 13 * 3600
    assert src.current().stale is True  # served at once, never blocks
    src._thread.join(10)
    assert len(bridge.list_requests) > loads
    after = len(bridge.list_requests)
    assert src.current().stale is False  # the reload published a fresh list
    assert len(bridge.list_requests) == after


def test_missing_list_is_loaded_in_background_and_failure_backs_off(tmp_path):
    src, bridge, _, clock = make(tmp_path)
    bridge.fail = httpx2.ConnectError("down")
    assert src.current() is None  # triggers a background load
    src._thread.join(10)
    first = len(bridge.list_requests)
    assert first == 1
    assert src.current() is None
    clock.now += 299
    assert src.current() is None
    assert len(bridge.list_requests) == first  # inside the backoff window
    bridge.fail = None
    clock.now += 2  # 301 s after the failure
    assert src.current() is None  # this call starts the retry
    src._thread.join(10)
    assert len(bridge.list_requests) > first
    assert src.flags(620, None).owned_on_steam


def test_failed_refresh_of_stale_list_backs_off(tmp_path):
    src, bridge, _, clock = make(tmp_path)
    src.load()
    clock.now += 13 * 3600
    bridge.fail = httpx2.ConnectError("down")
    assert src.current().stale is True
    src._thread.join(10)
    seen = len(bridge.list_requests)
    clock.now += 60
    assert src.current().stale is True
    assert len(bridge.list_requests) == seen
