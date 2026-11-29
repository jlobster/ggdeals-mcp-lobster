"""Steam store client: strict parsing, a per-service circuit breaker, caching.

The Steam store services are undocumented and keyless. Any non-200 status,
redirect, non-JSON body, timeout or validation failure trips a per-service
breaker and raises SteamUnavailable. Exceptions are raised outside the
`except` blocks and carry no URL.
"""

import json
import time
from collections.abc import Callable
from typing import Any, Literal, TypeVar

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import __version__
from .cache import Cache
from .errors import SteamNoDetails, SteamService, SteamUnavailable

_SOURCE = "steam"
_REGION = "us"
_TTL_DETAILS = 86400
_TTL_SEARCH = 3600
_TIMEOUT = 10.0
_GETITEMS_CHUNK = 100
_CONTEXT = {"language": "english", "country_code": "US"}

_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
_GETITEMS_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
_QUERY_URL = "https://api.steampowered.com/IStoreQueryService/Query/v1/"
_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"

T = TypeVar("T", bound=BaseModel)


# ---- Public models (only the fields we use) ----


class SearchItem(BaseModel):
    appid: int
    name: str
    type: str
    price_cents: int | None
    metascore: int | None
    windows: bool


class PurchaseOption(BaseModel):
    packageid: int | None
    bundleid: int | None
    name: str
    price_cents: int | None


class StoreItem(BaseModel):
    appid: int
    name: str
    tagids: list[int]
    review_pct: int | None
    review_count: int | None
    review_label: str | None
    purchase_options: list[PurchaseOption]
    steam_price_cents: int | None
    steam_original_cents: int | None
    steam_discount_pct: int | None


class IncludedItem(BaseModel):
    kind: Literal["package", "bundle"]
    id: int
    name: str
    included_appids: list[int]


class AppDetails(BaseModel):
    appid: int
    name: str
    dlc: list[int]
    metacritic: int | None


# ---- Wire models: strict about what we need, tolerant of extra fields ----


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _cents(value: Any) -> Any:
    # Steam sends some prices as strings ("999"), some as integers.
    if isinstance(value, str):
        return int(value)
    return value


class _SearchPrice(_Wire):
    final: int


class _SearchPlatforms(_Wire):
    windows: bool


class _SearchRow(_Wire):
    id: int
    name: str
    type: str
    price: _SearchPrice | None = None
    platforms: _SearchPlatforms
    metascore: str | None = None


class _SearchResponse(_Wire):
    items: list[_SearchRow]


class _Summary(_Wire):
    review_count: int | None = None
    percent_positive: int | None = None
    review_score_label: str | None = None


class _Reviews(_Wire):
    summary_filtered: _Summary | None = None


class _WireOption(_Wire):
    packageid: int | None = None
    bundleid: int | None = None
    purchase_option_name: str
    final_price_in_cents: int | None = None

    _norm = field_validator("final_price_in_cents", mode="before")(_cents)


class _Best(_Wire):
    final_price_in_cents: int | None = None
    original_price_in_cents: int | None = None
    discount_pct: int | None = None

    _norm = field_validator(
        "final_price_in_cents", "original_price_in_cents", mode="before"
    )(_cents)


class _StoreRow(_Wire):
    id: int
    item_type: int | None = None
    success: int = 1
    name: str
    appid: int | None = None
    tagids: list[int] = Field(default_factory=list)
    reviews: _Reviews | None = None
    purchase_options: list[_WireOption] = Field(default_factory=list)
    best_purchase_option: _Best | None = None
    included_appids: list[int] = Field(default_factory=list)


class _FailedRow(_Wire):
    success: int


class _GetItemsResponse(_Wire):
    class _Body(_Wire):
        store_items: list[dict[str, Any]] | None = None

    response: _Body


class _QueryId(_Wire):
    appid: int


class _QueryMetadata(_Wire):
    total_matching_records: int


class _QueryResponse(_Wire):
    class _Body(_Wire):
        metadata: _QueryMetadata
        ids: list[_QueryId] | None = None

    response: _Body


class _Metacritic(_Wire):
    score: int


class _DetailsData(_Wire):
    steam_appid: int
    name: str
    dlc: list[int] = Field(default_factory=list)
    metacritic: _Metacritic | None = None


class _DetailsEntry(_Wire):
    success: bool
    data: _DetailsData | None = None


# ---- Circuit breaker ----


class CircuitBreaker:
    def __init__(
        self, cooldown: float = 600, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._cooldown = cooldown
        self._clock = clock
        self._tripped: dict[str, float] = {}

    def check(self, service: SteamService) -> None:
        at = self._tripped.get(service)
        if at is not None and self._clock() - at <= self._cooldown:
            raise SteamUnavailable(
                service, "temporarily disabled after a recent failure"
            )

    def trip(self, service: SteamService) -> None:
        self._tripped[service] = self._clock()


# ---- Client ----


class SteamClient:
    def __init__(
        self,
        cache: Cache,
        http: httpx2.Client | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self._cache = cache
        self._owns_http = http is None
        self._http = http or httpx2.Client(timeout=_TIMEOUT, follow_redirects=False)
        self._breaker = breaker or CircuitBreaker()
        self._headers = {"User-Agent": f"ggdeals-mcp-lobster/{__version__}"}

    def close(self) -> None:
        """Close the HTTP client, but only if this object created it."""
        if self._owns_http:
            self._http.close()

    # -- transport --

    def _fail(self, service: SteamService, reason: str) -> SteamUnavailable:
        self._breaker.trip(service)
        return SteamUnavailable(service, reason)

    def _get_json(
        self,
        service: SteamService,
        url: str,
        params: dict[str, Any],
        model: type[T] | None = None,
    ) -> Any:
        """GET and decode JSON; with `model`, return the validated model."""
        self._breaker.check(service)
        failure: str | None = None
        body: Any = None
        try:
            response = self._http.get(
                url,
                params=params,
                headers=self._headers,
                timeout=_TIMEOUT,
                follow_redirects=False,
            )
        except httpx2.HTTPError:
            failure = "request failed or timed out"
        else:
            if response.status_code != 200:
                failure = f"unexpected HTTP status {response.status_code}"
            else:
                try:
                    body = response.json()
                except ValueError:
                    failure = "response was not JSON"
        if failure is None and model is not None:
            try:
                body = model.model_validate(body)
            except ValidationError:
                failure = "response did not match the expected shape"
        if failure is not None:
            raise self._fail(service, failure)
        return body

    # -- cache helpers --

    def _cached(self, endpoint: str, key: str, ttl: int, model: type[T]) -> T | None:
        hit = self._cache.get(_SOURCE, endpoint, _REGION, key, ttl)
        if hit is None:
            return None
        try:
            return model.model_validate(hit.value)
        except ValidationError:
            return None

    def _store(self, endpoint: str, key: str, value: BaseModel) -> None:
        self._cache.put(_SOURCE, endpoint, _REGION, key, value.model_dump())

    # -- services --

    def search(self, term: str, limit: int = 10) -> list[SearchItem]:
        key = f"{term.casefold()}|{limit}"
        cached = self._cache.get(_SOURCE, "search", _REGION, key, _TTL_SEARCH)
        if cached is not None:
            try:
                return [SearchItem.model_validate(v) for v in cached.value]
            except ValidationError:
                pass
        data = self._get_json(
            "storesearch",
            _SEARCH_URL,
            {"term": term, "l": "english", "cc": "US"},
            _SearchResponse,
        )
        items = [
            SearchItem(
                appid=row.id,
                name=row.name,
                type=row.type,
                price_cents=row.price.final if row.price else None,
                metascore=(
                    int(row.metascore)
                    if row.metascore and row.metascore.isdigit()
                    else None
                ),
                windows=row.platforms.windows,
            )
            for row in data.items[:limit]
        ]
        self._cache.put(
            _SOURCE, "search", _REGION, key, [i.model_dump() for i in items]
        )
        return items

    def _getitems(
        self, ids: list[dict[str, int]], data_request: dict[str, Any]
    ) -> list[_StoreRow]:
        payload = {"ids": ids, "context": _CONTEXT, "data_request": data_request}
        data = self._get_json(
            "getitems",
            _GETITEMS_URL,
            {"input_json": json.dumps(payload, separators=(",", ":"))},
            _GetItemsResponse,
        )
        if data.response.store_items is None and ids:
            # Requested IDs but no store_items key at all: drift, not "no results".
            raise self._fail("getitems", "response did not match the expected shape")
        rows: list[_StoreRow] = []
        invalid = False
        for raw in data.response.store_items or []:
            try:
                if _FailedRow.model_validate(raw).success != 1:
                    continue  # an unknown or unavailable ID: absent, not an error
            except ValidationError:
                pass
            try:
                rows.append(_StoreRow.model_validate(raw))
            except ValidationError:
                invalid = True
                break
        if invalid:
            raise self._fail("getitems", "response did not match the expected shape")
        return rows

    def items(self, appids: list[int]) -> dict[int, StoreItem]:
        result: dict[int, StoreItem] = {}
        missing: list[int] = []
        for appid in dict.fromkeys(appids):
            item = self._cached("item", str(appid), _TTL_DETAILS, StoreItem)
            if item is None:
                missing.append(appid)
            else:
                result[appid] = item
        rows: list[_StoreRow] = []
        # IDs travel in the URL: 217 worked in one call (2026-11-29), but a
        # long wishlist with a raised cap could exceed it, so chunk at 100.
        for start in range(0, len(missing), _GETITEMS_CHUNK):
            rows += self._getitems(
                [{"appid": a} for a in missing[start : start + _GETITEMS_CHUNK]],
                {
                    "include_reviews": True,
                    "include_tag_count": 20,
                    "include_all_purchase_options": True,
                },
            )
        if missing:
            for row in rows:
                summary = row.reviews.summary_filtered if row.reviews else None
                best = row.best_purchase_option
                item = StoreItem(
                    appid=row.appid if row.appid is not None else row.id,
                    name=row.name,
                    tagids=row.tagids,
                    review_pct=summary.percent_positive if summary else None,
                    review_count=summary.review_count if summary else None,
                    review_label=summary.review_score_label if summary else None,
                    purchase_options=[
                        PurchaseOption(
                            packageid=o.packageid,
                            bundleid=o.bundleid,
                            name=o.purchase_option_name,
                            price_cents=o.final_price_in_cents,
                        )
                        for o in row.purchase_options
                    ],
                    steam_price_cents=best.final_price_in_cents if best else None,
                    steam_original_cents=best.original_price_in_cents if best else None,
                    steam_discount_pct=best.discount_pct if best else None,
                )
                if item.appid in missing:
                    result[item.appid] = item
                    self._store("item", str(item.appid), item)
        return {a: result[a] for a in appids if a in result}

    def included(
        self, packageids: list[int], bundleids: list[int]
    ) -> dict[tuple[str, int], IncludedItem]:
        result: dict[tuple[str, int], IncludedItem] = {}
        wanted = [("package", p) for p in dict.fromkeys(packageids)] + [
            ("bundle", b) for b in dict.fromkeys(bundleids)
        ]
        missing: list[tuple[str, int]] = []
        for kind, ident in wanted:
            item = self._cached(
                f"included_{kind}", str(ident), _TTL_DETAILS, IncludedItem
            )
            if item is None:
                missing.append((kind, ident))
            else:
                result[(kind, ident)] = item
        if missing:
            ids = [
                {"packageid": i} if k == "package" else {"bundleid": i}
                for k, i in missing
            ]
            rows = self._getitems(ids, {"include_included_items": True})
            kinds = {1: "package", 2: "bundle"}
            for row in rows:
                kind = kinds.get(row.item_type or 0)
                if kind is None or (kind, row.id) not in missing:
                    continue
                item = IncludedItem(
                    kind=kind,  # type: ignore[arg-type]
                    id=row.id,
                    name=row.name,
                    included_appids=row.included_appids,
                )
                result[(kind, row.id)] = item
                self._store(f"included_{kind}", str(row.id), item)
        return result

    def query_discounted(self, tagids: list[int], count: int) -> list[int]:
        """Return appids of discounted games; every tag must match.

        Pass fewer tags to widen the result.
        """
        key = f"{','.join(str(t) for t in sorted(tagids))}|{count}"
        cached = self._cache.get(_SOURCE, "query", _REGION, key, _TTL_SEARCH)
        if (
            cached is not None
            and isinstance(cached.value, list)
            and all(isinstance(v, int) for v in cached.value)
        ):
            return list(cached.value)
        payload = {
            "query": {
                "start": 0,
                "count": count,
                "filters": {
                    "price_filters": {"only_discounted": True},
                    "type_filters": {"include_games": True},
                    "released_only": True,
                    # One group per tag: tags within a group are OR-ed, groups are AND-ed.
                    "tagids_must_match": [{"tagids": [t]} for t in tagids],
                },
            },
            "context": _CONTEXT,
            "data_request": {},
        }
        data = self._get_json(
            "query",
            _QUERY_URL,
            {"input_json": json.dumps(payload, separators=(",", ":"))},
            _QueryResponse,
        )
        if data.response.ids is None and data.response.metadata.total_matching_records:
            # Matches reported but no ids key: drift. Never cache an empty list for it.
            raise self._fail("query", "response did not match the expected shape")
        ids = [row.appid for row in data.response.ids or []]
        self._cache.put(_SOURCE, "query", _REGION, key, ids)
        return ids

    def appdetails(self, appid: int) -> AppDetails:
        cached = self._cached("appdetails", str(appid), _TTL_DETAILS, AppDetails)
        if cached is not None:
            return cached
        body = self._get_json(
            "appdetails",
            _APPDETAILS_URL,
            {"appids": str(appid), "cc": "us", "l": "english"},
        )
        entry: _DetailsEntry | None = None
        if isinstance(body, dict):
            try:
                entry = _DetailsEntry.model_validate(body.get(str(appid)))
            except ValidationError:
                entry = None
        if entry is None or (entry.success and entry.data is None):
            raise self._fail("appdetails", "response did not match the expected shape")
        if not entry.success or entry.data is None:
            # Steam has no details for this app (delisted or unknown). Not an outage.
            raise SteamNoDetails("appdetails", "no details for this app")
        details = AppDetails(
            appid=entry.data.steam_appid,
            name=entry.data.name,
            dlc=entry.data.dlc,
            metacritic=entry.data.metacritic.score if entry.data.metacritic else None,
        )
        self._store("appdetails", str(appid), details)
        return details
