"""Your Steam account: profile resolution, public wishlist, owned games.

The wishlist (IWishlistService/GetWishlist) and the profile XML need no key.
Owned games (IPlayerService/GetOwnedGames) and ResolveVanityURL need a free
Steam Web API key, which travels as the `key` query parameter. So every
failure here is a fixed string: no exception text and no URL ever reaches a
message, a log line or a cache entry.

Steam answers "no data" with HTTP 200 and `{"response": {}}`: a private
wishlist, an empty wishlist and an unknown account all look the same. That
answer is never cached and never read as "owns nothing".
"""

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx2

from . import __version__
from .cache import Cache
from .credentials import (
    SERVICE,
    STEAM_ID_ENV,
    STEAM_KEY_ENV,
    STEAM_KEY_USERNAME,
    KeyLookup,
)
from .errors import ToolError
from .owned import normalize_title

WISHLIST_URL = "https://api.steampowered.com/IWishlistService/GetWishlist/v1/"
OWNED_URL = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
VANITY_URL = "https://api.steampowered.com/ISteamUser/ResolveVanityURL/v1/"
PROFILE_XML_URL = "https://steamcommunity.com/{path}/"

PRIVACY_SETTINGS_URL = "https://steamcommunity.com/my/edit/settings"
PRIVACY_HELP = (
    "To include your wishlist, make it public: sign in at "
    f"{PRIVACY_SETTINGS_URL} (Steam: your profile, Edit Profile, Privacy "
    "Settings), set both 'My profile' and 'Game details' to Public, then "
    "try again. Before you do, note that a public 'Game details' setting also "
    "lets anyone see every game you own, your playtime and when you last "
    "played, so decide first whether you are comfortable with that."
)

OWNED_TTL = 43200  # 12 h, like the Playnite list
STALE_MAX = 604800  # a copy up to 7 days old is used when Steam fails
RETRY_BACKOFF = 300  # after a failed owned load, wait before trying again
WISHLIST_TTL = 1800
VANITY_TTL = 86400
HTTP_TIMEOUT = 10.0

_ID64_RE = re.compile(r"7656119\d{10}")
_PROFILES_RE = re.compile(r"steamcommunity\.com/profiles/(7656119\d{10})(?:/|$)")
_ID_URL_RE = re.compile(r"steamcommunity\.com/id/([A-Za-z0-9_-]{2,32})(?:/|$)")
_VANITY_RE = re.compile(r"[A-Za-z0-9_-]{2,32}")
_XML_ID_RE = re.compile(r"<steamID64>\s*(7656119\d{10})\s*</steamID64>")
_XML_PRIVACY_RE = re.compile(r"<privacyState>\s*([a-z]+)\s*</privacyState>")

_SOURCE = "steam_account"
_REGION = "-"

ProfileKind = Literal["id64", "vanity"]


def parse_profile(text: str | None) -> tuple[ProfileKind, str] | None:
    """A SteamID64, a /profiles/ or /id/ URL, or a bare vanity name."""
    s = (text or "").strip()
    if not s:
        return None
    if _ID64_RE.fullmatch(s):
        return ("id64", s)
    m = _PROFILES_RE.search(s)
    if m:
        return ("id64", m.group(1))
    m = _ID_URL_RE.search(s)
    if m:
        return ("vanity", m.group(1))
    if "/" not in s and _VANITY_RE.fullmatch(s):
        return ("vanity", s)
    return None


@dataclass
class SteamOwnedList:
    appids: set[int]
    titles: set[str]
    fetched_at: float
    stale: bool = False


class _Failure(Exception):
    """Internal: a fixed, secret-free reason, optionally with an error code."""

    def __init__(self, reason: str, code: str = "STEAM_UNAVAILABLE") -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


class SteamAccount:
    def __init__(
        self,
        profile: str | None,
        key: KeyLookup,
        cache: Cache,
        http: httpx2.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._profile_raw = profile.strip() if profile and profile.strip() else None
        self._profile = parse_profile(self._profile_raw)
        self._key = key
        self._cache = cache
        self._http = http
        self._owns_http = False
        self._clock = clock
        self._lock = threading.Lock()  # guards the fields below and serializes loads
        self._steamid: str | None = (
            self._profile[1] if self._profile and self._profile[0] == "id64" else None
        )
        self._owned: SteamOwnedList | None = None
        self._cache_checked = False
        self._retry_at = 0.0
        self._error: str | None = None
        self._headers = {"User-Agent": f"ggdeals-mcp-lobster/{__version__}"}

    def __repr__(self) -> str:
        return (
            f"SteamAccount(profile_set={self.profile_configured}, "
            f"key_set={self.key_configured})"
        )

    # -- configuration --------------------------------------------------------

    @property
    def profile_configured(self) -> bool:
        return self._profile_raw is not None

    @property
    def key_configured(self) -> bool:
        return bool(self._key.key)

    @property
    def owned_configured(self) -> bool:
        """Owned games need both a profile and a Steam Web API key."""
        return self.profile_configured and self.key_configured

    def key_value(self) -> str | None:
        """The Steam Web API key, for redaction only."""
        return self._key.key

    def close(self) -> None:
        with self._lock:
            http, owns = self._http, self._owns_http
        if http is not None and owns:
            http.close()

    # -- HTTP -----------------------------------------------------------------

    def _client(self) -> httpx2.Client:
        if self._http is None:
            self._http = httpx2.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)
            self._owns_http = True
        return self._http

    def _get(self, what: str, url: str, params: dict[str, Any]) -> httpx2.Response:
        """GET; any transport failure becomes a fixed reason (never str(exc))."""
        failed = False
        response: httpx2.Response | None = None
        try:
            response = self._client().get(
                url,
                params=params,
                headers=self._headers,
                timeout=HTTP_TIMEOUT,
                follow_redirects=False,
            )
        except Exception:  # noqa: BLE001 - the text may hold the key
            failed = True
        if failed or response is None:
            raise _Failure(f"Steam {what} request failed or timed out")
        if response.status_code in (401, 403) and "key" in params:
            raise _Failure(
                f"Steam rejected the Steam Web API key (HTTP {response.status_code})",
                "AUTH_ERROR",
            )
        if response.status_code != 200:
            raise _Failure(
                f"Steam {what} returned unexpected HTTP status {response.status_code}"
            )
        return response

    def _get_json(self, what: str, url: str, params: dict[str, Any]) -> Any:
        response = self._get(what, url, params)
        try:
            return response.json()
        except ValueError:
            pass
        raise _Failure(f"Steam {what} response was not JSON")

    # -- profile --------------------------------------------------------------

    def _profile_xml(self, path: str) -> str:
        return self._get("profile", PROFILE_XML_URL.format(path=path), {"xml": 1}).text

    def _resolve_vanity(self, vanity: str) -> str:
        hit = self._cache.get(_SOURCE, "vanity", _REGION, vanity.casefold(), VANITY_TTL)
        if hit is not None and isinstance(hit.value, str):
            return hit.value
        steamid: str | None = None
        if self.key_configured:
            body = self._get_json(
                "ResolveVanityURL",
                VANITY_URL,
                {"key": self._key.key, "vanityurl": vanity},
            )
            resp = body.get("response") if isinstance(body, dict) else None
            if isinstance(resp, dict) and resp.get("success") == 1:
                sid = str(resp.get("steamid", ""))
                steamid = sid if _ID64_RE.fullmatch(sid) else None
        else:
            m = _XML_ID_RE.search(self._profile_xml(f"id/{vanity}"))
            steamid = m.group(1) if m else None
        if steamid is None:
            raise _Failure(
                f"Steam has no profile with the custom URL name in {STEAM_ID_ENV}; "
                "use your 17-digit SteamID64 or your profile URL instead",
                "NOT_FOUND",
            )
        self._cache.put(_SOURCE, "vanity", _REGION, vanity.casefold(), steamid)
        return steamid

    def _require_steamid(self) -> str:
        if not self.profile_configured:
            raise _Failure(
                f"no Steam profile configured. Set {STEAM_ID_ENV} to your "
                "SteamID64, profile URL or custom URL name, as an environment "
                "variable or in the .env file in your user config folder "
                "(the status tool prints its path)",
                "MISSING_STEAM_ID",
            )
        if self._profile is None:
            raise _Failure(self._invalid_profile_message(), "INVALID_INPUT")
        with self._lock:
            if self._steamid is not None:
                return self._steamid
        steamid = self._resolve_vanity(self._profile[1])
        with self._lock:
            self._steamid = steamid
        return steamid

    def _invalid_profile_message(self) -> str:
        msg = (
            f"{STEAM_ID_ENV} is not a SteamID64, a steamcommunity.com profile "
            "URL or a custom URL name"
        )
        if "/profiles/" in (self._profile_raw or ""):
            msg += (
                ". A /profiles/ URL must end in your 17-digit SteamID64; for a "
                "custom URL name use https://steamcommunity.com/id/<name>/ or "
                "just the name"
            )
        return msg

    def steamid(self) -> str:
        """The SteamID64, resolving a vanity name once; raises ToolError."""
        try:
            return self._require_steamid()
        except _Failure as f:
            raise ToolError(f.code, f.reason) from None  # type: ignore[arg-type]

    def _privacy_state(self, steamid: str) -> str | None:
        """'public', 'friendsonly', 'private' or None; best effort, keyless."""
        try:
            m = _XML_PRIVACY_RE.search(self._profile_xml(f"profiles/{steamid}"))
        except _Failure:
            return None
        return m.group(1) if m else None

    # -- wishlist -------------------------------------------------------------

    def wishlist(self) -> list[int]:
        """Wishlisted app IDs in Steam's order. Raises ToolError."""
        try:
            return self._wishlist()
        except _Failure as f:
            raise ToolError(f.code, f.reason) from None  # type: ignore[arg-type]

    def _wishlist(self) -> list[int]:
        steamid = self._require_steamid()
        hit = self._cache.get(_SOURCE, "wishlist", _REGION, steamid, WISHLIST_TTL)
        if hit is not None and isinstance(hit.value, list) and hit.value:
            return [int(a) for a in hit.value]
        body = self._get_json("wishlist", WISHLIST_URL, {"steamid": steamid})
        resp = body.get("response") if isinstance(body, dict) else None
        if not isinstance(resp, dict):
            raise _Failure("Steam wishlist response did not match the expected shape")
        items = resp.get("items")
        if items is None:
            raise _Failure(self._no_wishlist_reason(steamid), "NOT_FOUND")
        if not isinstance(items, list):
            raise _Failure("Steam wishlist response did not match the expected shape")
        appids: list[int] = []
        for item in items:
            appid = item.get("appid") if isinstance(item, dict) else None
            valid = isinstance(appid, int) and not isinstance(appid, bool)
            if valid and appid > 0 and appid not in appids:
                appids.append(appid)
        if not appids:
            raise _Failure(self._no_wishlist_reason(steamid), "NOT_FOUND")
        self._cache.put(_SOURCE, "wishlist", _REGION, steamid, appids)
        return appids

    def _no_wishlist_reason(self, steamid: str) -> str:
        # Steam gives the same empty answer for private, empty and unknown;
        # the profile's privacy state narrows it down when it can be read.
        state = self._privacy_state(steamid)
        if state in ("private", "friendsonly"):
            lead = (
                "Steam returned no wishlist because your Steam profile is not "
                f"public (it is {state.replace('friendsonly', 'friends-only')})."
            )
        elif state == "public":
            lead = (
                "Steam returned no wishlist. Your profile is public, so either "
                "the wishlist is empty or your 'Game details' privacy setting "
                "is not public."
            )
        else:
            lead = (
                "Steam returned no wishlist: it is private or empty (Steam "
                "answers both the same way), or the SteamID is wrong."
            )
        return f"{lead} {PRIVACY_HELP}"

    # -- owned games ----------------------------------------------------------

    def _read_owned(self, ttl: int) -> SteamOwnedList | None:
        hit = self._cache.get(_SOURCE, "owned", _REGION, self._steamid or "", ttl)
        if hit is None or not isinstance(hit.value, dict):
            return None
        try:
            return SteamOwnedList(
                appids={int(a) for a in hit.value["appids"]},
                titles={str(t) for t in hit.value["titles"]},
                fetched_at=float(hit.value["fetched_at"]),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def _fetch_owned(self, steamid: str) -> SteamOwnedList:
        body = self._get_json(
            "owned-games",
            OWNED_URL,
            {
                "key": self._key.key,
                "steamid": steamid,
                "include_appinfo": 1,
                "include_played_free_games": 1,
            },
        )
        resp = body.get("response") if isinstance(body, dict) else None
        if not isinstance(resp, dict):
            raise _Failure(
                "Steam owned-games response did not match the expected shape"
            )
        games = resp.get("games")
        if not isinstance(games, list) or not games:
            # Never "owns nothing": that would override Playnite with nothing.
            raise _Failure(
                "Steam returned no owned-games list: the profile's 'Game "
                f"details' privacy setting is not public ({PRIVACY_SETTINGS_URL}), "
                "or the account owns no games"
            )
        appids: set[int] = set()
        titles: set[str] = set()
        for g in games:
            if not isinstance(g, dict):
                continue
            appid = g.get("appid")
            if isinstance(appid, int) and not isinstance(appid, bool):
                appids.add(appid)
            name = g.get("name")
            if isinstance(name, str) and name.strip():
                titles.add(normalize_title(name))
        if not appids:
            raise _Failure(
                "Steam owned-games response did not match the expected shape"
            )
        return SteamOwnedList(appids, titles, self._clock())

    def _load_owned(self, force: bool) -> SteamOwnedList | None:
        """Load under the lock. Returns the list, or None with _error set."""
        steamid = self._require_steamid()
        with self._lock:
            if not force:
                if self._owned is None and not self._cache_checked:
                    self._owned = self._read_owned(STALE_MAX)
                    self._cache_checked = True
                lst = self._owned
                if lst is not None and self._clock() - lst.fetched_at <= OWNED_TTL:
                    return lst
                if self._clock() < self._retry_at:
                    return self._aged(lst)
            try:
                built = self._fetch_owned(steamid)
            except _Failure as f:
                self._error = f.reason
                self._retry_at = self._clock() + RETRY_BACKOFF
                return self._aged(self._owned)
            self._cache.put(
                _SOURCE,
                "owned",
                _REGION,
                steamid,
                {
                    "appids": sorted(built.appids),
                    "titles": sorted(built.titles),
                    "fetched_at": built.fetched_at,
                },
            )
            self._owned, self._error, self._retry_at = built, None, 0.0
            self._cache_checked = True
            return built

    def _aged(self, lst: SteamOwnedList | None) -> SteamOwnedList | None:
        if lst is None:
            return None
        age = self._clock() - lst.fetched_at
        if age > STALE_MAX:
            return None
        if age > OWNED_TTL:
            return SteamOwnedList(lst.appids, lst.titles, lst.fetched_at, stale=True)
        return lst

    def owned(self) -> SteamOwnedList | None:
        """The owned list, or None (see owned_error()). Never raises."""
        if not self.owned_configured:
            return None
        with self._lock:
            if self._steamid is None and self._clock() < self._retry_at:
                return None  # a failed name lookup is not retried per game
        try:
            return self._load_owned(force=False)
        except _Failure as f:  # profile resolution failed
            with self._lock:
                self._error = f.reason
                self._retry_at = self._clock() + RETRY_BACKOFF
            return None

    def refresh_owned(self) -> bool:
        """Re-read the owned list now. True when a fresh list was loaded."""
        if not self.owned_configured:
            return False
        try:
            lst = self._load_owned(force=True)
        except _Failure as f:
            with self._lock:
                self._error = f.reason
            return False
        return lst is not None and not lst.stale and self._error is None

    def owned_error(self) -> str | None:
        with self._lock:
            return self._error

    def status(self) -> dict[str, Any]:
        """State for the status tool: never the key."""
        with self._lock:
            lst = self._owned
            out: dict[str, Any] = {
                "profile_configured": self.profile_configured,
                "steam_id": self._steamid,
                "key_configured": self.key_configured,
                "key_source": self._key.source if self.key_configured else None,
                "owned_enabled": self.owned_configured,
                "owned_count": len(lst.appids) if lst else None,
                "owned_age_seconds": (
                    int(self._clock() - lst.fetched_at) if lst else None
                ),
                "error": self._error,
            }
        if self.profile_configured and self._profile is None:
            out["error"] = self._invalid_profile_message()
        if self.profile_configured and not self.key_configured:
            out["note"] = (
                "wishlist works without a key; owned games need a Steam Web API "
                f"key (`keyring set {SERVICE} {STEAM_KEY_USERNAME}` or "
                f"{STEAM_KEY_ENV})"
            )
        return out
