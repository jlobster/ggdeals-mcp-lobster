"""GG.deals API client: batching, caching, quota reservation and key redaction.

The API key travels only in the request query string. It is never returned,
logged, cached or placed in an exception message. Pagination URLs from the API
embed the key, so only their parsed cursor and offset are kept, behind a token.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Generic, Literal, TypeVar
from urllib.parse import parse_qs, urlparse

import httpx2
from pydantic import BaseModel, ValidationError

from . import __version__
from .cache import Cache
from .errors import ToolError
from .models import Bundle, GameBundles, GamePrices, ResultMeta
from .quota import QuotaLedger
from .redact import redact_text

IdType = Literal["app", "sub", "bundle", "slug"]
T = TypeVar("T", bound=BaseModel)

_SOURCE = "ggdeals"
_REGION = "us"
_PATHS = {
    "app": "by-steam-app-id",
    "sub": "by-steam-sub-id",
    "bundle": "by-steam-bundle-id",
    "slug": "by-slug",
}
_BATCH = 100
_TTL_PRICES = 3600
_TTL_BUNDLES = 21600
_TTL_ACTIVE_PAGE = 1800
_TTL_TOKEN = 3600
_TIMEOUT = 15.0
_FIRST_PAGE = "first"


@dataclass
class FetchResult(Generic[T]):
    items: dict[str, T | None]
    unfetched: list[str]
    meta: ResultMeta


@dataclass
class ActivePage:
    bundles: list[Bundle]
    total_count: int
    next_token: str | None
    previous_token: str | None


@dataclass
class _Tally:
    spent: int = 0
    from_cache: int = 0
    quota_limited: bool = False
    reset_at: str | None = None


def reset_iso(raw: str | None) -> str | None:
    if raw is None:
        return None
    try:
        return datetime.fromtimestamp(float(raw), UTC).isoformat()
    except (ValueError, OverflowError, OSError):
        return raw


def _int_or_none(raw: str | None) -> int | None:
    try:
        return None if raw is None else int(raw)
    except ValueError:
        return None


def _make_token(cursor: str, offset: str) -> str:
    return hashlib.sha256(f"{cursor}:{offset}".encode()).hexdigest()[:16]


class GGDealsClient:
    def __init__(
        self,
        api_key: str,
        cache: Cache,
        quota: QuotaLedger,
        http: httpx2.Client | None = None,
        base_url: str = "https://api.gg.deals/v1",
    ) -> None:
        self._key = api_key
        self._cache = cache
        self._quota = quota
        self._base_url = base_url.rstrip("/")
        self._owns_http = http is None
        self._http = http or httpx2.Client(timeout=_TIMEOUT, follow_redirects=False)
        self._headers = {"User-Agent": f"ggdeals-mcp-lobster/{__version__}"}

    def close(self) -> None:
        """Close the HTTP client, but only if this object created it."""
        if self._owns_http:
            self._http.close()

    # -- HTTP ---------------------------------------------------------------

    def _safe(self, text: str) -> str:
        return redact_text(text, self._key)

    def _get(self, path: str, params: dict[str, str]) -> tuple[Any, str | None]:
        """GET one endpoint; return (data, reset_at). Never leaks the key."""
        query = {"key": self._key, "region": _REGION, **params}
        failure: str | None = None
        response = None
        try:
            response = self._http.get(
                f"{self._base_url}/{path}",
                params=query,
                headers=self._headers,
                timeout=_TIMEOUT,
                follow_redirects=False,
            )
        except httpx2.HTTPError as exc:
            failure = self._safe(
                f"GG.deals request failed: {type(exc).__name__}: {exc}"
            )
        # Raised outside the except block so no exception context keeps the URL.
        if response is None:
            raise ToolError("UPSTREAM_ERROR", failure or "GG.deals request failed")

        reset_raw = response.headers.get("x-ratelimit-reset")
        self._quota.observe(
            _int_or_none(response.headers.get("x-ratelimit-limit")),
            _int_or_none(response.headers.get("x-ratelimit-remaining")),
            reset_raw,
        )
        reset_at = reset_iso(reset_raw)
        status = response.status_code
        if status == 429:
            raise ToolError(
                "RATE_LIMITED",
                self._safe("GG.deals rate limit reached; retry after the reset time"),
                reset_at,
            )
        if status in (401, 403):
            raise ToolError(
                "AUTH_ERROR",
                self._safe(f"GG.deals rejected the API key (HTTP {status})"),
            )
        if not 200 <= status < 300:
            raise ToolError(
                "UPSTREAM_ERROR", self._safe(f"GG.deals returned HTTP {status}")
            )
        try:
            body = response.json()
        except ValueError:
            body = None
        if body is None:
            raise ToolError(
                "UPSTREAM_ERROR", "GG.deals returned a response that is not JSON"
            )
        if not isinstance(body, dict) or not body.get("success", True):
            raise ToolError("UPSTREAM_ERROR", "GG.deals reported a failed request")
        return body.get("data"), reset_at

    def _meta(self, tally: _Tally) -> ResultMeta:
        return ResultMeta(
            records_spent=tally.spent,
            records_from_cache=tally.from_cache,
            quota_remaining=self._quota.available(),
            quota_limited=tally.quota_limited,
            reset_at=tally.reset_at,
        )

    # -- prices and bundles by ID ------------------------------------------

    def prices(
        self, id_type: IdType, ids: Sequence[str | int]
    ) -> FetchResult[GamePrices]:
        return self._fetch("prices", GamePrices, _TTL_PRICES, id_type, ids)

    def bundles(
        self, id_type: IdType, ids: Sequence[str | int]
    ) -> FetchResult[GameBundles]:
        return self._fetch("bundles", GameBundles, _TTL_BUNDLES, id_type, ids)

    def _fetch(
        self,
        endpoint: str,
        model: type[T],
        ttl: int,
        id_type: IdType,
        ids: Sequence[str | int],
    ) -> FetchResult[T]:
        ordered = list(dict.fromkeys(str(i) for i in ids))
        cache_endpoint = f"{endpoint}/{id_type}"
        tally = _Tally()
        items: dict[str, T | None] = {}
        missing: list[str] = []
        for item_id in ordered:
            hit = self._cache.get(_SOURCE, cache_endpoint, _REGION, item_id, ttl)
            if hit is None:
                missing.append(item_id)
                continue
            try:
                items[item_id] = (
                    None if hit.value is None else model.model_validate(hit.value)
                )
                tally.from_cache += 1
            except ValidationError:
                missing.append(item_id)

        param = "slugs" if id_type == "slug" else "ids"
        path = f"{endpoint}/{_PATHS[id_type]}/"
        unfetched: list[str] = []
        for start in range(0, len(missing), _BATCH):
            batch = missing[start : start + _BATCH]
            granted = self._quota.reserve(len(batch))
            if granted < len(batch):
                tally.quota_limited = True
                unfetched.extend(batch[granted:])
                batch = batch[:granted]
            if batch:
                tally.spent += len(batch)
                data, reset_at = self._get(path, {param: ",".join(batch)})
                tally.reset_at = reset_at or tally.reset_at
                self._store(cache_endpoint, model, batch, data, items)
            if tally.quota_limited:
                unfetched.extend(missing[start + _BATCH :])
                break

        ordered_items = {i: items[i] for i in ordered if i in items}
        return FetchResult(ordered_items, unfetched, self._meta(tally))

    def _store(
        self,
        endpoint: str,
        model: type[T],
        batch: list[str],
        data: Any,
        items: dict[str, T | None],
    ) -> None:
        if not isinstance(data, dict):
            raise ToolError("UPSTREAM_ERROR", "GG.deals returned unexpected data")
        for item_id in batch:
            raw = data.get(item_id)  # absent behaves exactly like an explicit null
            parsed: T | None = None
            invalid = False
            try:
                parsed = None if raw is None else model.model_validate(raw)
            except ValidationError:
                invalid = True
            if invalid:
                raise ToolError(
                    "UPSTREAM_ERROR", "GG.deals returned data in an unexpected shape"
                )
            items[item_id] = parsed
            value = (
                None
                if parsed is None
                else parsed.model_dump(mode="json", by_alias=True)
            )
            self._cache.put(_SOURCE, endpoint, _REGION, item_id, value)

    # -- active bundles ------------------------------------------------------

    def _store_token(self, url: str | None) -> str | None:
        """Keep only the cursor and offset of a pagination URL; return its token."""
        if not url:
            return None
        query = parse_qs(urlparse(url).query)
        if not query.get("cursor"):
            return None
        cursor = query["cursor"][0]
        offset = (query.get("offset") or ["0"])[0]
        token = _make_token(cursor, offset)
        self._cache.put(
            _SOURCE,
            "active_token",
            _REGION,
            token,
            {"cursor": cursor, "offset": offset},
        )
        return token

    def active_page(self, token: str | None = None) -> tuple[ActivePage, ResultMeta]:
        cache_id = token or _FIRST_PAGE
        params: dict[str, str] = {}
        if token is not None:
            hit = self._cache.get(_SOURCE, "active_token", _REGION, token, _TTL_TOKEN)
            value = hit.value if hit else None
            if not isinstance(value, dict) or "cursor" not in value:
                raise ToolError(
                    "NOT_FOUND", "page token expired; start from the first page"
                )
            params = {"cursor": str(value["cursor"]), "offset": str(value["offset"])}

        tally = _Tally()
        cached = self._cache.get(
            _SOURCE, "active_page", _REGION, cache_id, _TTL_ACTIVE_PAGE
        )
        if cached is not None:
            try:
                page = self._page_from_cache(cached.value)
            except (ValidationError, KeyError, TypeError):
                page = None
            if page is not None:
                tally.from_cache = 1
                return page, self._meta(tally)

        if self._quota.reserve(1) < 1:
            raise ToolError(
                "QUOTA_INSUFFICIENT",
                "No GG.deals quota left to fetch another page; try again shortly",
            )
        tally.spent = 1
        data, tally.reset_at = self._get("bundles/active/", params)
        if not isinstance(data, dict):
            raise ToolError("UPSTREAM_ERROR", "GG.deals returned unexpected data")
        bundles: list[Bundle] = []
        total = 0
        invalid = False
        try:
            bundles = [Bundle.model_validate(b) for b in data.get("bundles") or []]
            total = int(data.get("totalCount") or len(bundles))
        except (ValidationError, ValueError, TypeError):
            invalid = True
        if invalid:
            raise ToolError(
                "UPSTREAM_ERROR", "GG.deals returned data in an unexpected shape"
            )
        page = ActivePage(
            bundles,
            total,
            self._store_token(data.get("next")),
            self._store_token(data.get("previous")),
        )
        self._cache.put(
            _SOURCE,
            "active_page",
            _REGION,
            cache_id,
            {
                "bundles": [b.model_dump(mode="json", by_alias=True) for b in bundles],
                "totalCount": page.total_count,
                "next_token": page.next_token,
                "previous_token": page.previous_token,
            },
        )
        return page, self._meta(tally)

    @staticmethod
    def _page_from_cache(value: Any) -> ActivePage:
        return ActivePage(
            [Bundle.model_validate(b) for b in value["bundles"]],
            int(value["totalCount"]),
            value["next_token"],
            value["previous_token"],
        )

    def all_active(self) -> tuple[list[Bundle], ResultMeta]:
        bundles: list[Bundle] = []
        total = _Tally()
        token: str | None = None
        seen: set[str] = set()
        while True:
            try:
                page, meta = self.active_page(token)
            except ToolError as exc:
                if exc.code == "QUOTA_INSUFFICIENT" and bundles:
                    total.quota_limited = True
                    break
                raise
            bundles.extend(page.bundles)
            total.spent += meta.records_spent
            total.from_cache += meta.records_from_cache
            total.reset_at = meta.reset_at or total.reset_at
            token = page.next_token
            if token is None or token in seen:
                break
            seen.add(token)
        return bundles, self._meta(total)


__all__ = [
    "ActivePage",
    "FetchResult",
    "GGDealsClient",
    "IdType",
]
