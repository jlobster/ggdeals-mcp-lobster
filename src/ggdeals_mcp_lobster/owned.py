"""Optional owned-games source backed by a local Playnite Bridge (REST)."""

import logging
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Literal

import httpx2

from .cache import Cache
from .credentials import KeyLookup
from .redact import redact_text

logger = logging.getLogger(__name__)

STEAM_LIBRARY_PLUGIN = "cb91dfc9-b977-43bf-8e70-55f46e410fab"
HUMBLE_KEYS_PLUGIN = "62ac4052-e08a-4a1a-b70a-c2c0c3673bb9"
FAMILY_SOURCES = {"Steam Family Sharing", "Steam Family Group"}
DETAIL_SOURCES = {"Steam"} | FAMILY_SOURCES
HUMBLE_KEY_LABEL = "Humble (Steam key, may be unredeemed)"
UNRECOGNIZED_LABEL = "Steam (unrecognized entry)"
LIST_TTL = 43200
STALE_MAX = 604800
RETRY_BACKOFF = 300  # seconds before a failed background load is retried
DETAIL_WORKERS = 8
HTTP_TIMEOUT = 10.0

_MONTH_RE = re.compile(
    r"^(January|February|March|April|May|June|July|August|September|October"
    r"|November|December) \d{4}$"
)
_STORE_LINK_RE = re.compile(r"store\.steampowered\.com/app/(\d+)")
_QUOTES = str.maketrans(
    {"‘": "'", "’": "'", "‚": "'", "‛": "'",
     "“": '"', "”": '"', "„": '"', "‟": '"'}
)  # fmt: skip

_LIST_KEY = ("playnite", "owned", "-", "list")
_MAP_KEY = ("playnite", "details", "-", "map")  # controller ruling R2
_FOREVER = 10**9

Kind = Literal["owned_on_steam", "family_shared", "elsewhere", "ignore"]


def normalize_title(t: str) -> str:
    """NFKC, drop trademark marks, straighten quotes, case-fold, collapse spaces."""
    t = t.replace("™", "").replace("®", "").replace("©", "")
    t = unicodedata.normalize("NFKC", t).translate(_QUOTES)
    return " ".join(t.casefold().split())


def _numeric(value: object) -> int | None:
    s = str(value).strip() if value is not None else ""
    return int(s) if s.isascii() and s.isdigit() else None


def _humble_appid(detail: dict) -> int | None:
    links = detail.get("links")
    if not isinstance(links, list):
        return None
    for link in links:
        url = link.get("url") if isinstance(link, dict) else link
        if isinstance(url, str):
            m = _STORE_LINK_RE.search(url)
            if m:
                return int(m.group(1))
    return None


def classify(source: str, detail: dict | None) -> tuple[Kind, int | None, str | None]:
    """Classify one Playnite entry: (kind, Steam app ID, owned_elsewhere label)."""
    if source in FAMILY_SOURCES:
        gid = _numeric((detail or {}).get("gameId"))
        return ("family_shared", gid, None)
    if source == "Steam":
        d = detail or {}
        plugin = d.get("pluginId")
        if plugin == STEAM_LIBRARY_PLUGIN:
            gid = _numeric(d.get("gameId"))
            if gid is not None:
                return ("owned_on_steam", gid, None)
        elif plugin == HUMBLE_KEYS_PLUGIN:
            return ("elsewhere", _humble_appid(d), HUMBLE_KEY_LABEL)
        return ("elsewhere", None, UNRECOGNIZED_LABEL)
    if _MONTH_RE.match(source):
        return ("ignore", None, None)
    return ("elsewhere", None, source)


@dataclass(frozen=True)
class OwnedFlags:
    owned_on_steam: bool
    family_shared: bool
    owned_elsewhere: list[str]


@dataclass
class OwnedList:
    steam_appids: set[int]
    steam_titles: set[str]
    family_appids: set[int]
    family_titles: set[str]
    elsewhere_by_appid: dict[int, list[str]]
    elsewhere_by_title: dict[str, list[str]]
    fetched_at: float
    stale: bool = False
    incomplete: int = 0  # detail fetches that failed; 0 means complete


@dataclass
class OwnedStatus:
    configured: bool
    loading: bool
    progress: tuple[int, int] | None
    reachable: bool | None
    steam_count: int | None
    family_count: int | None
    elsewhere_count: int | None
    age_seconds: int | None
    error: str | None


class OwnedUnavailable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Failure(Exception):
    """Internal: a Bridge failure with an already-redacted reason."""


def _serialize(lst: OwnedList) -> dict[str, Any]:
    return {
        "steam_appids": sorted(lst.steam_appids),
        "steam_titles": sorted(lst.steam_titles),
        "family_appids": sorted(lst.family_appids),
        "family_titles": sorted(lst.family_titles),
        "elsewhere_by_appid": {str(k): v for k, v in lst.elsewhere_by_appid.items()},
        "elsewhere_by_title": lst.elsewhere_by_title,
        "fetched_at": lst.fetched_at,
        "incomplete": lst.incomplete,
    }


def _deserialize(value: Any) -> OwnedList | None:
    try:
        return OwnedList(
            steam_appids={int(x) for x in value["steam_appids"]},
            steam_titles={str(x) for x in value["steam_titles"]},
            family_appids={int(x) for x in value["family_appids"]},
            family_titles={str(x) for x in value["family_titles"]},
            elsewhere_by_appid={
                int(k): [str(s) for s in v]
                for k, v in value["elsewhere_by_appid"].items()
            },
            elsewhere_by_title={
                str(k): [str(s) for s in v]
                for k, v in value["elsewhere_by_title"].items()
            },
            fetched_at=float(value["fetched_at"]),
            incomplete=int(value.get("incomplete", 0)),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _add(mapping: dict, key: Any, label: str) -> None:
    labels = mapping.setdefault(key, [])
    if label not in labels:
        labels.append(label)


class OwnedSource:
    def __init__(
        self,
        url: str | None,
        token: KeyLookup,
        cache: Cache,
        http: httpx2.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._url = url.strip().rstrip("/") if url and url.strip() else None
        self._token = token
        self._cache = cache
        self._http = http
        self._owns_http = False  # True once we create the client ourselves
        self._clock = clock
        self._load_lock = threading.Lock()  # serializes whole loads
        self._state = threading.Lock()  # guards the fields below
        self._list: OwnedList | None = None
        self._cache_checked = False
        self._loading = False
        self._done = 0
        self._total = 0
        self._reachable: bool | None = None
        self._error: str | None = None
        self._thread: threading.Thread | None = None
        self._retry_at = 0.0  # no automatic reload before this clock time

    def __repr__(self) -> str:
        return f"OwnedSource(configured={self.configured})"

    def token_value(self) -> str | None:
        """The Playnite token, for log and error redaction only."""
        return self._token.key

    def close(self) -> None:
        """Close the HTTP client, but only if this object created it."""
        with self._state:
            http, owns = self._http, self._owns_http
        if http is not None and owns:
            http.close()

    @property
    def configured(self) -> bool:
        return bool(self._url and self._token.key)

    # -- HTTP ---------------------------------------------------------------

    def _client(self) -> httpx2.Client:
        with self._state:
            if self._http is None:
                self._http = httpx2.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)
                self._owns_http = True
            return self._http

    def _redact(self, text: str) -> str:
        return redact_text(text, self._token.key)[:200]

    def _get_json(self, path: str, params: dict | None = None) -> Any:
        """GET and parse JSON; raises _Failure outside any except block."""
        reason: str | None = None
        body: Any = None
        try:
            resp = self._client().get(
                f"{self._url}{path}",
                params=params,
                headers={"Authorization": f"Bearer {self._token.key}"},
            )
            if resp.status_code != 200:
                reason = f"Playnite Bridge returned HTTP {resp.status_code}"
            else:
                try:
                    body = resp.json()
                except ValueError:
                    reason = "Playnite Bridge returned invalid JSON"
        except Exception as exc:  # noqa: BLE001 - any transport failure
            reason = (
                f"Playnite Bridge request failed: {type(exc).__name__}: "
                f"{self._redact(str(exc))}"
            )
        if reason is not None:
            raise _Failure(reason)
        return body

    def _list_games(self) -> list[dict]:
        games: list[dict] = []
        offset = 0
        while True:
            page = self._get_json(
                "/api/games",
                {"hidden": "true", "limit": 5000, "offset": offset},
            )
            batch = page.get("games") if isinstance(page, dict) else None
            total = page.get("total") if isinstance(page, dict) else None
            if not isinstance(batch, list) or not isinstance(total, int):
                raise _Failure("Playnite Bridge returned an unexpected list shape")
            for g in batch:
                if isinstance(g, dict) and isinstance(g.get("id"), str):
                    games.append(g)
            offset += len(batch)
            if not batch or offset >= total:
                return games

    def _fetch_detail(self, guid: str, source: str) -> tuple[str, dict | None, str]:
        try:
            doc = self._get_json(f"/api/games/{guid}")
        except _Failure as f:
            return guid, None, str(f)
        if not isinstance(doc, dict):
            return guid, None, "Playnite Bridge returned an unexpected detail shape"
        kind, appid, label = classify(source, doc)
        return (
            guid,
            {"source": source, "kind": kind, "appid": appid, "label": label},
            "",
        )

    # -- loading ------------------------------------------------------------

    def _read_list(self, ttl: int) -> OwnedList | None:
        hit = self._cache.get(*_LIST_KEY, ttl=ttl)
        return _deserialize(hit.value) if hit else None

    def _publish(self, lst: OwnedList) -> None:
        with self._state:
            self._list = lst
            self._cache_checked = True

    def load(self, force: bool = False) -> OwnedList | None:
        if not self.configured:
            return None
        with self._load_lock:
            if not force:
                cached = self._read_list(LIST_TTL)
                if cached is not None and cached.incomplete == 0:
                    self._publish(cached)
                    return cached
            with self._state:
                self._loading = True
                self._done = self._total = 0
            reason: str | None = None
            built: OwnedList | None = None
            try:
                try:
                    built = self._build()
                except _Failure as f:
                    reason = str(f)
                except Exception as exc:
                    self._record_unexpected(exc)
                    raise
            finally:
                with self._state:
                    self._loading = False
            if built is not None:
                self._cache.put(*_LIST_KEY, _serialize(built))
                self._publish(built)
                with self._state:
                    self._reachable = True
                    self._error = (
                        f"{built.incomplete} of {self._total} details failed; "
                        "owned flags may be missing some games"
                        if built.incomplete
                        else None
                    )
                return built
            with self._state:
                self._reachable, self._error = False, reason
            stale = self._read_list(STALE_MAX)
            if stale is not None:
                stale.stale = True
                self._publish(stale)
                return stale
        raise OwnedUnavailable(reason or "Playnite Bridge unavailable")

    def _record_unexpected(self, exc: Exception) -> None:
        # Type name only: the exception text could carry a secret.
        with self._state:
            self._reachable = None
            self._error = f"unexpected error while loading ({type(exc).__name__})"

    def _build(self) -> OwnedList:
        games = self._list_games()
        hit = self._cache.get(*_MAP_KEY, ttl=_FOREVER)
        known: dict[str, dict] = (
            hit.value if hit and isinstance(hit.value, dict) else {}
        )
        details: dict[str, dict] = {}
        needed: list[tuple[str, str]] = []
        for g in games:
            source = g.get("source") if isinstance(g.get("source"), str) else ""
            if source not in DETAIL_SOURCES:
                continue
            old = known.get(g["id"])
            if isinstance(old, dict) and old.get("source") == source:
                details[g["id"]] = old
            else:
                needed.append((g["id"], source))
        with self._state:
            self._total, self._done = len(needed), 0
        failures: list[str] = []
        if needed:
            with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
                for guid, entry, why in pool.map(
                    lambda a: self._fetch_detail(*a), needed
                ):
                    with self._state:
                        self._done += 1
                    if entry is None:
                        failures.append(why)
                    else:
                        details[guid] = entry
            if len(failures) == len(needed):
                raise _Failure(failures[0])
        # Rebuilding from the current listing drops GUIDs that are gone.
        self._cache.put(*_MAP_KEY, details)

        lst = OwnedList(
            set(), set(), set(), set(), {}, {}, self._clock(), incomplete=len(failures)
        )
        for g in games:
            source = g.get("source") if isinstance(g.get("source"), str) else ""
            title = (
                normalize_title(g.get("name") or "")
                if isinstance(g.get("name"), str)
                else ""
            )
            if source in DETAIL_SOURCES:
                entry = details.get(g["id"])
                if entry is None:
                    continue  # detail failed: left out, retried next load
                kind, appid, label = entry["kind"], entry["appid"], entry["label"]
            else:
                kind, appid, label = classify(source, None)
            if kind == "owned_on_steam":
                if appid is not None:
                    lst.steam_appids.add(appid)
                if title:
                    lst.steam_titles.add(title)
            elif kind == "family_shared":
                if appid is not None:
                    lst.family_appids.add(appid)
                if title:
                    lst.family_titles.add(title)
            elif kind == "elsewhere" and label:
                if appid is not None:  # matched by app ID, else by title
                    _add(lst.elsewhere_by_appid, appid, label)
                elif title:
                    _add(lst.elsewhere_by_title, title, label)
        return lst

    def start_background_load(self, force: bool = False) -> bool:
        if not self.configured:
            return False
        with self._state:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._loading = True
            self._done = self._total = 0
            thread = threading.Thread(
                target=self._background, args=(force,), daemon=True
            )
            self._thread = thread
        thread.start()
        return True

    def _background(self, force: bool) -> None:
        loaded: OwnedList | None = None
        try:
            loaded = self.load(force)
        except OwnedUnavailable:
            pass  # recorded in status()
        except Exception as exc:  # noqa: BLE001 - never kill the thread noisily
            self._record_unexpected(exc)
            logger.warning("Playnite load failed (%s)", type(exc).__name__)
        finally:
            with self._state:
                self._loading = False
                failed = loaded is None or loaded.stale
                self._retry_at = self._clock() + RETRY_BACKOFF if failed else 0.0

    # -- reading ------------------------------------------------------------

    def current(self) -> OwnedList | None:
        """The last built list, aged on read: None past STALE_MAX, stale past LIST_TTL."""
        lst = self._raw_current()
        if lst is None:
            self._refresh_if_due()
            return None
        age = self._clock() - lst.fetched_at
        if age > LIST_TTL:
            self._refresh_if_due()
        if age > STALE_MAX:
            return None
        if age > LIST_TTL and not lst.stale:
            return replace(lst, stale=True)  # copy; shared sets are read-only
        return lst

    def _refresh_if_due(self) -> None:
        """Start a background reload when the list is missing or past LIST_TTL.

        Never blocks. After a failed load, waits RETRY_BACKOFF before retrying.
        """
        if not self.configured:
            return
        with self._state:
            if self._clock() < self._retry_at:
                return
        self.start_background_load()

    def _raw_current(self) -> OwnedList | None:
        if not self.configured:
            return None
        with self._state:
            if self._list is not None or self._cache_checked:
                return self._list
        cached = self._read_list(STALE_MAX)
        with self._state:
            if self._list is None:
                self._list = cached
                self._cache_checked = True
            return self._list

    def flags(self, appid: int | None, title: str | None) -> OwnedFlags | None:
        lst = self.current()
        if lst is None:
            return None
        norm = normalize_title(title) if title else ""
        if appid is not None:
            steam = appid in lst.steam_appids
            family = appid in lst.family_appids
        else:
            steam = bool(norm) and norm in lst.steam_titles
            family = bool(norm) and norm in lst.family_titles
        labels: list[str] = []
        sources = []
        if appid is not None:
            sources.append(lst.elsewhere_by_appid.get(appid, []))
        if norm:
            sources.append(lst.elsewhere_by_title.get(norm, []))
        for group in sources:
            for label in group:
                if label not in labels:
                    labels.append(label)
        return OwnedFlags(steam, family, labels)

    def status(self) -> OwnedStatus:
        with self._state:
            lst = self._list
            return OwnedStatus(
                configured=self.configured,
                loading=self._loading,
                progress=(self._done, self._total) if self._loading else None,
                reachable=self._reachable,
                steam_count=len(lst.steam_appids) if lst else None,
                family_count=len(lst.family_appids) if lst else None,
                elsewhere_count=(
                    len(lst.elsewhere_by_title) + len(lst.elsewhere_by_appid)
                    if lst
                    else None
                ),
                age_seconds=int(self._clock() - lst.fetched_at) if lst else None,
                error=self._error or self._config_error(),
            )

    def _config_error(self) -> str | None:
        if self._url and not self._token.key:
            return "PLAYNITE_BRIDGE_URL is set but no playnite_token was found"
        return None
