"""Steam-backed discovery: title search and deals on games like a seed game.

Steam finds and ranks candidates (no GG.deals records); GG.deals prices them.
"""

from decimal import Decimal
from typing import Any

from ..context import AppContext
from ..errors import SteamUnavailable, ToolError
from ..gameref import GameRef
from ..models import ResultMeta
from ..pricing import (
    DEFAULT_NEAR_PCT,
    ChannelChoice,
    qualifying_channels,
    sort_key,
    verdicts,
)
from ..resolve import confirm_appid, resolve
from ..steam import StoreItem
from .ratings import dollars, fetch_store, owned_for, owned_gap, ratings_for
from .verdict import best_dict, channels_dict, merge_meta, meta_dict

_NO_SLUG_MATCH = "no confirmed Steam match for slug"
_SEED_TAGS = 5  # tags that define "similar"
_QUERY_TAG_STEPS = (3, 2, 1)  # AND-ed tag sets, widest filter first


# -- shared with editions ------------------------------------------------------


def resolve_seed(
    ctx: AppContext, ref: GameRef, tool: str
) -> tuple[int, str, ResultMeta]:
    """The single Steam app a Steam-backed tool needs: (appid, how, lookup meta).

    A slug costs one GG.deals record for its title, then needs an exact Steam
    name match. Everything else is NOT_FOUND with the reason.
    """
    resolved = resolve(ref, ctx.steam)
    if resolved.id_type in ("sub", "bundle"):
        raise ToolError("NOT_FOUND", f"{tool} needs a single Steam app")
    if resolved.appid is not None:
        return resolved.appid, resolved.resolved_from, ResultMeta()
    result = ctx.gg.prices("slug", [resolved.id])
    prices = result.items.get(resolved.id)
    if result.unfetched:
        raise ToolError(
            "QUOTA_INSUFFICIENT",
            "no GG.deals quota left to look this slug up; try again after the reset time",
            result.meta.reset_at,
        )
    appid = None if prices is None else confirm_appid(prices.title, ctx.steam)
    if appid is None:
        raise ToolError("NOT_FOUND", f"{_NO_SLUG_MATCH}; {tool} needs a Steam app ID")
    return appid, resolved.resolved_from, result.meta


# -- find_game -----------------------------------------------------------------


def find_game(ctx: AppContext, title: str, limit: int = 10) -> dict[str, Any]:
    failure: SteamUnavailable | None = None
    found = []
    try:
        found = ctx.steam.search(title, limit)
    except SteamUnavailable as exc:
        failure = exc
    if failure is not None:
        raise ToolError("STEAM_UNAVAILABLE", failure.user_message("title search"))
    return {
        "matches": [
            {
                "appid": m.appid,
                "name": m.name,
                "type": m.type,
                "steam_price": dollars(m.price_cents),
                "metacritic": m.metascore,
                "windows": m.windows,
            }
            for m in found
        ],
        "meta": meta_dict(ResultMeta()),
    }


# -- similar_deals ---------------------------------------------------------------


def _candidates(
    ctx: AppContext, tagids: list[int], count: int
) -> tuple[list[int], list[int]]:
    """Discounted games sharing the seed's tags, relaxing the AND filter stepwise.

    Returns (appids in first-seen order, tag set of the last query that ran).
    """
    merged: dict[int, None] = {}
    used: list[int] = []
    tried: list[list[int]] = []
    for n in _QUERY_TAG_STEPS:
        subset = tagids[:n]
        if not subset or subset in tried:
            continue
        tried.append(subset)
        used = subset
        for appid in ctx.steam.query_discounted(subset, count):
            merged.setdefault(appid)
        if len(merged) >= count:
            break
    return list(merged), used


def _passes_ratings(
    ratings: dict[str, Any], min_review_pct: int | None, min_reviews: int | None
) -> bool | None:
    """True/False against the floors; None when a needed rating is missing."""
    if min_review_pct is not None:
        if ratings["review_pct"] is None:
            return None
        if ratings["review_pct"] < min_review_pct:
            return False
    if min_reviews is not None:
        if ratings["review_count"] is None:
            return None
        if ratings["review_count"] < min_reviews:
            return False
    return True


def _seed_item(ctx: AppContext, appid: int) -> StoreItem:
    failure: SteamUnavailable | None = None
    item: StoreItem | None = None
    try:
        item = ctx.steam.items([appid]).get(appid)
    except SteamUnavailable as exc:
        failure = exc
    if failure is not None:
        raise ToolError(
            "STEAM_UNAVAILABLE", failure.user_message("similar-game search")
        )
    if item is None:
        raise ToolError("NOT_FOUND", "Steam has no store data for the seed game")
    if not item.tagids:
        raise ToolError("NOT_FOUND", "the seed game has no Steam tags to match on")
    return item


def similar_deals(
    ctx: AppContext,
    ref: GameRef,
    channel: ChannelChoice = "either",
    near_pct: Decimal = DEFAULT_NEAR_PCT,
    min_review_pct: int | None = None,
    min_reviews: int | None = None,
    max_price: Decimal | None = None,
    limit: int = 10,
    max_records: int = 50,
    exclude_owned: bool = True,
) -> dict[str, Any]:
    _ = ctx.gg  # fail on a missing key before any Steam lookup
    seed_id, how, seed_meta = resolve_seed(ctx, ref, "similar_deals")
    seed = _seed_item(ctx, seed_id)
    cap = max(max_records, 0)
    out: dict[str, Any] = {
        "seed": {"appid": seed_id, "name": seed.name, "resolved_from": how}
    }

    failure: SteamUnavailable | None = None
    found: list[int] = []
    used: list[int] = []
    try:
        found, used = _candidates(ctx, seed.tagids, cap + 1)
    except SteamUnavailable as exc:
        failure = exc
    if failure is not None:
        raise ToolError(
            "STEAM_UNAVAILABLE", failure.user_message("similar-game search")
        )

    # Drop the seed, then games already owned on Steam, before any GG.deals call.
    drop_owned = exclude_owned and ctx.owned.configured
    if exclude_owned and not ctx.owned.configured:
        out["owned_unavailable"] = "Playnite not configured"
    candidates: list[int] = []
    owned_count = 0
    for appid in found:
        if appid == seed_id:
            continue
        if drop_owned:
            flags = ctx.owned.flags(appid, None)
            if flags is None:
                out["owned_unavailable"] = owned_gap(ctx)
                drop_owned = False  # no list yet: nothing can be dropped
            elif flags.owned_on_steam:
                owned_count += 1
                continue
        candidates.append(appid)

    # One batched GetItems call: tags to rank by, ratings to filter by.
    store = fetch_store(ctx, candidates)
    if store.failure is not None:
        raise ToolError("STEAM_UNAVAILABLE", store.failure)
    wanted = set(seed.tagids[:_SEED_TAGS])

    def shared(appid: int) -> int:
        item = store.items.get(appid)
        return len(wanted & set(item.tagids)) if item else 0

    ranked = sorted(candidates, key=lambda a: -shared(a))  # stable: merge order
    to_price, beyond = ranked[:cap], ranked[cap:]

    rows: list[tuple[tuple, dict[str, Any]]] = []
    no_rating = 0
    not_fetched = 0
    metas = [seed_meta]
    if to_price:
        result = ctx.gg.prices("app", [str(a) for a in to_price])
        metas.append(result.meta)
        not_fetched = len(result.unfetched)
        for appid in to_price:
            prices = result.items.get(str(appid))
            if prices is None:
                continue
            vs = verdicts(prices, near_pct)
            qualifying = qualifying_channels(vs, channel)
            if not qualifying:
                continue
            if max_price is not None:
                current = [c for ch in qualifying if (c := vs[ch].current) is not None]
                if not current or min(current) > max_price:
                    continue
            ratings = ratings_for(ctx, appid, "app", store, with_metacritic=False)
            passed = _passes_ratings(ratings, min_review_pct, min_reviews)
            if passed is None:
                no_rating += 1
                continue
            if not passed:
                continue
            entry = {
                "appid": appid,
                "title": prices.title,
                "url": prices.url,
                "qualifying_channels": qualifying,
                "channels": channels_dict(vs),
                "best": best_dict(prices),
                "shared_tags": shared(appid),
                "ratings": ratings,
                "owned": owned_for(ctx, appid, prices.title),
            }
            order = (
                sort_key(vs, channel),
                -(ratings["review_pct"] if ratings["review_pct"] is not None else -1),
                prices.title.casefold(),
            )
            rows.append((order, entry))
    rows.sort(key=lambda row: row[0])

    out.update(
        {
            "tags_used": used,
            "results": [entry for _, entry in rows[: max(limit, 0)]],
            "considered": len(to_price),
            "not_priced_beyond_cap": len(beyond),
            "not_priced_quota": not_fetched,
            "excluded_no_rating": no_rating,
            "excluded_owned_count": owned_count,
            "meta": meta_dict(merge_meta(*metas)),
        }
    )
    return out
