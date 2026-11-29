"""SteamAccount and the Steam-over-Playnite ownership precedence (faked HTTP)."""

import json
import logging
from pathlib import Path

import httpx2
import pytest
from conftest import mock_http

from ggdeals_mcp_lobster import redact
from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.credentials import KeyLookup, find_steam_key
from ggdeals_mcp_lobster.errors import ToolError
from ggdeals_mcp_lobster.owned import OwnedFlags
from ggdeals_mcp_lobster.ownership import Ownership
from ggdeals_mcp_lobster.steam_account import (
    OWNED_TTL,
    PRIVACY_SETTINGS_URL,
    RETRY_BACKOFF,
    STALE_MAX,
    SteamAccount,
    parse_profile,
)

FIX = Path(__file__).parent / "fixtures" / "steam"
SID = "76561198000000042"
STEAM_KEY = "STEAMKEY-0123456789ABCDEF"


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


class Clock:
    def __init__(self, now=2_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeSteam:
    """Fake api.steampowered.com and steamcommunity.com."""

    def __init__(self):
        self.wishlist = fixture("wishlist.json")
        self.owned = fixture("owned_games.json")
        self.owned_status = 200
        self.vanity = fixture("resolve_vanity.json")
        self.profile = fixture("profile_public.xml")
        self.fail: Exception | None = None
        self.requests: list[httpx2.Request] = []

    def handler(self, request):
        self.requests.append(request)
        if self.fail is not None:
            raise self.fail
        path = request.url.path
        if "GetWishlist" in path:
            return httpx2.Response(200, text=self.wishlist)
        if "GetOwnedGames" in path:
            return httpx2.Response(self.owned_status, text=self.owned)
        if "ResolveVanityURL" in path:
            return httpx2.Response(200, text=self.vanity)
        if request.url.host == "steamcommunity.com":
            return httpx2.Response(200, text=self.profile)
        return httpx2.Response(404)

    def paths(self):
        return [r.url.path.rsplit("/", 3)[-3] for r in self.requests]


def account(tmp_path, fake, profile=SID, key=STEAM_KEY, clock=None):
    clock = clock or Clock()
    return SteamAccount(
        profile,
        KeyLookup(key, "keyring" if key else None, tmp_path / ".env"),
        Cache(tmp_path / "c.sqlite3", clock=clock),
        http=mock_http(fake.handler),
        clock=clock,
    )


# -- profile parsing and resolution -------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (SID, ("id64", SID)),
        (f"https://steamcommunity.com/profiles/{SID}/", ("id64", SID)),
        ("https://steamcommunity.com/id/example-user/", ("vanity", "example-user")),
        ("example_user", ("vanity", "example_user")),
        ("  example  ", ("vanity", "example")),
        ("https://example.com/x", None),
        ("", None),
        (None, None),
        ("a", None),
    ],
)
def test_parse_profile(text, expected):
    assert parse_profile(text) == expected


def test_vanity_resolves_with_key_via_resolvevanityurl(tmp_path):
    fake = FakeSteam()
    acct = account(tmp_path, fake, profile="example-user")
    assert acct.steamid() == SID
    req = fake.requests[0]
    assert "ResolveVanityURL" in req.url.path
    assert req.url.params["vanityurl"] == "example-user"
    assert req.url.params["key"] == STEAM_KEY
    # Cached: a second account object does not ask again.
    again = account(tmp_path, fake, profile="example-user")
    assert again.steamid() == SID
    assert len(fake.requests) == 1


def test_vanity_resolves_without_key_via_profile_xml(tmp_path):
    fake = FakeSteam()
    acct = account(tmp_path, fake, profile="example-user", key=None)
    assert acct.steamid() == SID
    req = fake.requests[0]
    assert req.url.host == "steamcommunity.com"
    assert req.url.path == "/id/example-user/"
    assert req.url.params["xml"] == "1"
    assert "key" not in req.url.params


def test_unknown_vanity_is_not_found(tmp_path):
    fake = FakeSteam()
    fake.vanity = fixture("resolve_vanity_missing.json")
    with pytest.raises(ToolError) as err:
        account(tmp_path, fake, profile="nobody-here").steamid()
    assert err.value.code == "NOT_FOUND"
    fake.profile = fixture("profile_missing.xml")
    with pytest.raises(ToolError) as err:
        account(tmp_path / "b", fake, profile="nobody-here", key=None).steamid()
    assert err.value.code == "NOT_FOUND"


def test_missing_and_invalid_profile(tmp_path):
    fake = FakeSteam()
    with pytest.raises(ToolError) as err:
        account(tmp_path, fake, profile=None).wishlist()
    assert err.value.code == "MISSING_STEAM_ID"
    assert "STEAM_ID" in err.value.message
    with pytest.raises(ToolError) as err:
        account(tmp_path, fake, profile="https://example.com/x").wishlist()
    assert err.value.code == "INVALID_INPUT"
    assert "/profiles/" not in err.value.message
    # A custom name inside a /profiles/ URL gets a hint, in the error and status.
    named = account(
        tmp_path, fake, profile="https://steamcommunity.com/profiles/somename/"
    )
    with pytest.raises(ToolError) as err:
        named.wishlist()
    assert err.value.code == "INVALID_INPUT"
    assert "steamcommunity.com/id/<name>/" in err.value.message
    assert "17-digit SteamID64" in named.status()["error"]
    assert fake.requests == []


# -- wishlist -------------------------------------------------------------------


def test_public_wishlist_in_steam_order_and_keyless(tmp_path):
    fake = FakeSteam()
    acct = account(tmp_path, fake)
    assert acct.wishlist() == [1145350, 620, 400, 220]
    req = fake.requests[0]
    assert req.url.params["steamid"] == SID
    assert "key" not in req.url.params  # the wishlist never needs the key
    assert acct.wishlist() == [1145350, 620, 400, 220]
    assert len(fake.requests) == 1  # cached


@pytest.mark.parametrize(
    ("profile_xml", "phrase"),
    [
        ("profile_friendsonly.xml", "profile is not public (it is friends-only)"),
        ("profile_public.xml", "either the wishlist is empty or your 'Game details'"),
        ("profile_missing.xml", "it is private or empty"),
    ],
)
def test_private_or_empty_wishlist_explains_how_to_make_it_public(
    tmp_path, profile_xml, phrase
):
    fake = FakeSteam()
    fake.wishlist = fixture("wishlist_empty.json")
    fake.profile = fixture(profile_xml)
    acct = account(tmp_path, fake)
    with pytest.raises(ToolError) as err:
        acct.wishlist()
    assert err.value.code == "NOT_FOUND"
    assert phrase in err.value.message
    assert PRIVACY_SETTINGS_URL in err.value.message
    assert "Game details" in err.value.message
    assert "every game you own" in err.value.message
    # Never cached: making it public takes effect on the next call.
    fake.wishlist = fixture("wishlist.json")
    assert acct.wishlist()[0] == 1145350


def test_wishlist_privacy_lookup_failure_still_explains(tmp_path):
    fake = FakeSteam()
    fake.wishlist = fixture("wishlist_empty.json")
    acct = account(tmp_path, fake)

    def handler(request):
        fake.requests.append(request)
        if request.url.host == "steamcommunity.com":
            return httpx2.Response(503)
        return httpx2.Response(200, text=fake.wishlist)

    acct._http = mock_http(handler)
    with pytest.raises(ToolError) as err:
        acct.wishlist()
    assert "private or empty" in err.value.message
    assert PRIVACY_SETTINGS_URL in err.value.message


@pytest.mark.parametrize(
    ("status", "text"), [(500, "oops"), (200, "<html>"), (200, '{"x": 1}')]
)
def test_wishlist_bad_answers_are_steam_unavailable(tmp_path, status, text):
    def handler(request):
        return httpx2.Response(status, text=text)

    acct = SteamAccount(
        SID,
        KeyLookup(None, None, tmp_path / ".env"),
        Cache(tmp_path / "c.sqlite3"),
        http=mock_http(handler),
    )
    with pytest.raises(ToolError) as err:
        acct.wishlist()
    assert err.value.code == "STEAM_UNAVAILABLE"


# -- owned games ----------------------------------------------------------------


def test_owned_list_parsed_with_titles(tmp_path):
    fake = FakeSteam()
    acct = account(tmp_path, fake)
    lst = acct.owned()
    assert lst.appids == {620, 400, 70}
    assert "portal" in lst.titles  # normalized, trademark sign dropped
    req = fake.requests[0]
    assert req.url.params["key"] == STEAM_KEY
    assert req.url.params["steamid"] == SID
    assert req.url.params["include_appinfo"] == "1"
    acct.owned()
    assert len(fake.requests) == 1  # in memory
    fresh = account(tmp_path, fake)
    assert fresh.owned().appids == {620, 400, 70}
    assert len(fake.requests) == 1  # from the cache file


def test_owned_needs_key_and_profile(tmp_path):
    fake = FakeSteam()
    assert account(tmp_path, fake, key=None).owned() is None
    assert account(tmp_path, fake, profile=None).owned() is None
    assert fake.requests == []


def test_empty_owned_answer_is_unavailable_not_owns_nothing(tmp_path):
    fake = FakeSteam()
    fake.owned = '{"response":{}}'
    acct = account(tmp_path, fake)
    assert acct.owned() is None
    assert "Game details" in acct.owned_error()
    fake.owned = '{"response":{"game_count":0}}'
    assert account(tmp_path / "b", fake).owned() is None


def test_rejected_key_is_reported(tmp_path):
    fake = FakeSteam()
    fake.owned_status = 403
    acct = account(tmp_path, fake)
    assert acct.owned() is None
    assert "rejected the Steam Web API key" in acct.owned_error()


def test_owned_failure_backs_off_then_uses_stale_copy(tmp_path):
    fake = FakeSteam()
    clock = Clock()
    acct = account(tmp_path, fake, clock=clock)
    assert acct.owned() is not None
    clock.now += OWNED_TTL + 10
    fake.fail = httpx2.ConnectError("boom")
    lst = acct.owned()
    assert lst is not None and lst.stale
    calls = len(fake.requests)
    acct.owned()
    assert len(fake.requests) == calls  # within RETRY_BACKOFF: no new request
    clock.now += RETRY_BACKOFF + 1
    acct.owned()
    assert len(fake.requests) == calls + 1
    clock.now += STALE_MAX
    assert acct.owned() is None


def test_refresh_owned_bypasses_cache(tmp_path):
    fake = FakeSteam()
    acct = account(tmp_path, fake)
    acct.owned()
    assert acct.refresh_owned() is True
    assert len(fake.requests) == 2
    fake.owned_status = 500
    assert acct.refresh_owned() is False


def test_status_never_contains_the_key(tmp_path):
    fake = FakeSteam()
    acct = account(tmp_path, fake)
    acct.owned()
    st = acct.status()
    assert st["steam_id"] == SID
    assert st["key_configured"] is True
    assert st["key_source"] == "keyring"
    assert st["owned_count"] == 3
    assert STEAM_KEY not in json.dumps(st)
    nokey = account(tmp_path, fake, key=None).status()
    assert "owned games need a Steam Web API key" in nokey["note"]


def test_transport_error_with_key_in_message_never_leaks(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    redact.install_log_redaction([STEAM_KEY])
    fake = FakeSteam()
    fake.fail = httpx2.ConnectError(
        f"failed https://api.steampowered.com/x?key={STEAM_KEY}&steamid={SID}"
    )
    acct = account(tmp_path, fake)
    assert acct.owned() is None
    with pytest.raises(ToolError) as err:
        acct.wishlist()
    text = " ".join(
        [acct.owned_error() or "", err.value.message, json.dumps(acct.status())]
    )
    assert STEAM_KEY not in text
    assert "key=" not in text
    assert STEAM_KEY not in caplog.text
    assert STEAM_KEY not in repr(acct)


def test_find_steam_key_order(tmp_path):
    env = {"STEAM_WEB_API_KEY": "from-env"}

    def ring(service, username):
        assert username == "steam_web_api_key"
        return "from-ring"

    found = find_steam_key(environ=env, config_dir=tmp_path, keyring_get=ring)
    assert (found.key, found.source) == ("from-ring", "keyring")
    found = find_steam_key(
        environ=env, config_dir=tmp_path, keyring_get=lambda s, u: None
    )
    assert (found.key, found.source) == ("from-env", "env")


# -- precedence -----------------------------------------------------------------


class FakePlaynite:
    configured = True

    def __init__(self, steam=(), family=(), elsewhere=None):
        self.steam = set(steam)
        self.family = set(family)
        self.elsewhere = elsewhere or {}

    def flags(self, appid, title):
        return OwnedFlags(
            appid in self.steam, appid in self.family, self.elsewhere.get(appid, [])
        )

    def current(self):
        return None

    def status(self):
        raise AssertionError("not needed")


def test_steam_overrides_playnite_for_owned_on_steam(tmp_path):
    fake = FakeSteam()  # Steam owns 620, 400, 70
    playnite = FakePlaynite(steam={999, 620}, family={5}, elsewhere={999: ["Epic"]})
    own = Ownership(playnite, account(tmp_path, fake))
    # Playnite says owned (stale entry); Steam says not: Steam wins.
    got = own.describe(999, None)
    assert got["owned_on_steam"] is False
    assert got["owned_per"] == "steam"
    assert got["owned_elsewhere"] == ["Epic"]  # still Playnite's
    assert got["family_and_elsewhere_per"] == "playnite"
    # Steam owns it, Playnite agrees or not: owned.
    assert own.describe(400, None)["owned_on_steam"] is True
    assert own.describe(5, None)["family_shared"] is True
    # Title match against Steam's names when there is no app ID.
    assert own.flags(None, "Portal").owned_on_steam is True


def test_playnite_decides_when_steam_unavailable(tmp_path):
    fake = FakeSteam()
    fake.owned_status = 500
    own = Ownership(FakePlaynite(steam={999}), account(tmp_path, fake))
    got = own.describe(999, None)
    assert got["owned_on_steam"] is True
    assert got["owned_per"] == "playnite"
    assert "HTTP status 500" in got["steam_unavailable"]


def test_steam_only_has_no_playnite_fields(tmp_path):
    from ggdeals_mcp_lobster.owned import OwnedSource

    unconfigured = OwnedSource(None, KeyLookup(None, None, tmp_path), Cache(tmp_path))
    own = Ownership(unconfigured, account(tmp_path, FakeSteam()))
    assert own.configured
    assert own.describe(620, None) == {"owned_on_steam": True, "owned_per": "steam"}


def test_failed_vanity_lookup_backs_off_per_game(tmp_path):
    fake = FakeSteam()
    fake.fail = httpx2.ConnectError("down")
    clock = Clock()
    acct = account(tmp_path, fake, profile="example-user", clock=clock)
    own = Ownership(FakePlaynite(steam={1}), acct)
    for appid in range(10):
        own.flags(appid, None)
    assert len(fake.requests) == 1
    assert own.describe(1, None)["owned_per"] == "playnite"
    fake.fail = None
    clock.now += RETRY_BACKOFF + 1
    assert own.flags(620, None).owned_per == "steam"
