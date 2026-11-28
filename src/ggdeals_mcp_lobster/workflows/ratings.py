"""Steam-backed extras for a verdict: ratings, Steam's own price, owned flags.

None of these ever blocks or fails a price answer.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..context import AppContext
from ..errors import SteamUnavailable
from ..ggdeals import IdType
from ..owned import OwnedUnavailable
from ..steam import StoreItem

STEAM_PRICE_LABEL = "Steam store price (not used for the verdict)"
_CENT = Decimal("0.01")
_NO_SLUG_MATCH = "no confirmed Steam match for slug"
_NOT_SINGLE_APP = "ratings need a single Steam app; this is a sub/bundle"


def _empty_ratings(reason: str) -> dict[str, Any]:
    return {
        "review_pct": None,
        "review_count": None,
        "review_label": None,
        "metacritic": None,
        "rating_unavailable": reason,
    }


@dataclass
class StoreData:
    """One GetItems fetch, shared by ratings and the Steam price."""

    items: dict[int, StoreItem] = field(default_factory=dict)
    failure: str | None = None  # user-facing reason when Steam was unavailable


def fetch_store(ctx: AppContext, appids: list[int]) -> StoreData:
    """One batched GetItems call (cache first); never raises."""
    if not appids:
        return StoreData()
    items: dict[int, StoreItem] = {}
    failure: str | None = None
    try:
        items = ctx.steam.items(appids)
    except SteamUnavailable as exc:
        failure = exc.user_message("review data")
    return StoreData(items, failure)


def ratings_for(
    ctx: AppContext,
    appid: int | None,
    id_type: IdType = "slug",
    store: StoreData | None = None,
    with_metacritic: bool = True,
) -> dict[str, Any]:
    """Review summary and Metacritic; `id_type` only explains a missing appid.

    Pass `store` to reuse a fetch already made; lists skip the per-app
    Metacritic call so they stay at one Steam request.
    """
    if appid is None:
        return _empty_ratings(
            _NOT_SINGLE_APP if id_type in ("sub", "bundle") else _NO_SLUG_MATCH
        )
    store = store or fetch_store(ctx, [appid])
    if store.failure is not None:
        return _empty_ratings(store.failure)
    item = store.items.get(appid)
    if item is None:
        return _empty_ratings("Steam has no store data for this app")
    metacritic: int | None = None
    if with_metacritic:
        try:
            metacritic = ctx.steam.appdetails(appid).metacritic
        except SteamUnavailable:
            metacritic = None  # reviews still stand; Metacritic is simply absent
    return {
        "review_pct": item.review_pct,
        "review_count": item.review_count,
        "review_label": item.review_label,
        "metacritic": metacritic,
        "rating_unavailable": None,
    }


def _dollars(cents: int | None) -> str | None:
    return None if cents is None else str((Decimal(cents) / 100).quantize(_CENT))


def steam_price_for(
    ctx: AppContext, appid: int | None, store: StoreData | None = None
) -> dict[str, Any] | None:
    """Steam's own price for display only. Never feeds a verdict."""
    if appid is None:
        return None
    store = store or fetch_store(ctx, [appid])
    item = store.items.get(appid)
    if store.failure is not None or item is None or item.steam_price_cents is None:
        return None
    return {
        "price": _dollars(item.steam_price_cents),
        "original_price": _dollars(item.steam_original_cents),
        "discount_pct": item.steam_discount_pct,
        "label": STEAM_PRICE_LABEL,
    }


def owned_gap(ctx: AppContext) -> str:
    """Why a configured Playnite source has no usable list right now."""
    status = ctx.owned.status()
    if status.loading:
        if status.progress is not None:
            done, total = status.progress
            return f"owned list still loading ({done} of {total})"
        return "owned list still loading"
    return status.error or "owned list not available yet"


def owned_for(
    ctx: AppContext, appid: int | None, title: str | None
) -> dict[str, Any] | None:
    """Owned flags per Playnite. Reads the current list; never waits for a load."""
    owned = ctx.owned
    if not owned.configured:
        return None
    reason: str | None = None
    flags = None
    try:
        flags = owned.flags(appid, title)
    except OwnedUnavailable as exc:
        reason = exc.reason
    if flags is None:
        return {"owned_unavailable": reason or owned_gap(ctx)}
    out: dict[str, Any] = {
        "owned_on_steam": flags.owned_on_steam,
        "family_shared": flags.family_shared,
        "owned_elsewhere": list(flags.owned_elsewhere),
        "source": "per Playnite",
    }
    lst = owned.current()
    if lst is not None and lst.stale:
        out["stale"] = True  # Playnite was unreachable; this is an older copy
        age = owned.status().age_seconds
        if age is not None:
            out["owned_list_age_hours"] = age // 3600
    if lst is not None and lst.incomplete:
        out["incomplete"] = lst.incomplete  # entries whose details failed to load
    return out
