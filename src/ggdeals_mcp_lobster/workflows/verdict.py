"""Verdict, good-price, list and raw-lookup workflows.

GG.deals is the only price source; Steam supplies ratings and a labelled
display price, never a verdict input.
"""

import re
from decimal import Decimal
from typing import Any

from ..context import AppContext
from ..errors import ToolError
from ..gameref import GameRef, parse_game
from ..ggdeals import FetchResult, IdType
from ..models import GamePrices, ResultMeta
from ..pricing import (
    DEFAULT_NEAR_PCT,
    Channel,
    ChannelChoice,
    ChannelVerdict,
    best_price,
    channel_verdict,
    qualifying_channels,
    verdicts,
)
from ..resolve import ResolvedGame, confirm_appid, resolve
from .ratings import (
    fetch_store,
    owned_for,
    owned_gap,
    ratings_for,
    steam_price_for,
)

KEYSHOP_NOTE = (
    "Keyshops are third-party key resellers (grey market). "
    "US redeemability relies on GG.deals' US region filter."
)
_ID_TYPES: tuple[IdType, ...] = ("app", "sub", "bundle", "slug")
_ID = re.compile(r"[0-9]{1,10}")
_SLUG = re.compile(r"[a-z0-9-]+")
_CENT = Decimal("0.01")

Key = tuple[IdType, str]


# -- shared helpers ----------------------------------------------------------


def merge_meta(*metas: ResultMeta) -> ResultMeta:
    """Sum the counts, keep the latest quota_remaining and reset_at, OR the limit."""
    merged = ResultMeta()
    for m in metas:
        merged.records_spent += m.records_spent
        merged.records_from_cache += m.records_from_cache
        if m.quota_remaining is not None:
            merged.quota_remaining = m.quota_remaining
        if m.reset_at is not None:
            merged.reset_at = m.reset_at
        merged.quota_limited = merged.quota_limited or m.quota_limited
    return merged


def _s(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def meta_dict(meta: ResultMeta) -> dict[str, Any]:
    return meta.model_dump(mode="json")


def _game(resolved: ResolvedGame, prices: GamePrices) -> dict[str, Any]:
    return {
        "title": prices.title,
        "url": prices.url,
        "resolved_from": resolved.resolved_from,
        "matched_by": resolved.matched_by,
    }


def channels_dict(vs: dict[Channel, ChannelVerdict]) -> dict[str, Any]:
    return {
        ch: {
            "current": _s(v.current),
            "historical_low": _s(v.low),
            "pct_above_low": _s(v.pct_above_low),
            "verdict": v.verdict,
        }
        for ch, v in vs.items()
    }


def best_dict(prices: GamePrices) -> dict[str, str] | None:
    best = best_price(prices)
    return None if best is None else {"channel": best[0], "price": str(best[1])}


def _price_one(
    ctx: AppContext, resolved: ResolvedGame
) -> tuple[GamePrices, ResultMeta]:
    """Price one resolved game, or raise NOT_FOUND / QUOTA_INSUFFICIENT."""
    result = ctx.gg.prices(resolved.id_type, [resolved.id])
    if result.unfetched:
        raise ToolError(
            "QUOTA_INSUFFICIENT",
            "no GG.deals quota left for this lookup; try again after the reset time",
            result.meta.reset_at,
        )
    prices = result.items.get(resolved.id)
    if prices is None:
        raise ToolError(
            "NOT_FOUND", f"GG.deals has no prices for {resolved.resolved_from}"
        )
    return prices, result.meta


def _clean_ids(id_type: IdType, ids: list[str]) -> list[str]:
    """Validate raw lookup IDs; never echo a bad value (it may hold a key)."""
    if not ids:
        raise ToolError("INVALID_INPUT", "give at least one ID or slug")
    cleaned: list[str] = []
    for index, raw in enumerate(ids, start=1):
        text = str(raw).strip()
        if id_type == "slug":
            ok = bool(_SLUG.fullmatch(text.lower()))
            value = text.lower()
        else:
            ok = bool(_ID.fullmatch(text))
            value = str(int(text)) if ok else ""
        if not ok:
            expected = "a GG.deals slug" if id_type == "slug" else "a numeric Steam ID"
            raise ToolError("INVALID_INPUT", f"item {index} is not {expected}")
        cleaned.append(value)
    return cleaned


# -- deal_verdict ------------------------------------------------------------


def deal_verdict(
    ctx: AppContext, ref: GameRef, near_pct: Decimal = DEFAULT_NEAR_PCT
) -> dict[str, Any]:
    _ = ctx.gg  # fail on a missing key before any Steam lookup
    resolved = resolve(ref, ctx.steam)
    prices, meta = _price_one(ctx, resolved)
    appid = resolved.appid
    if appid is None and resolved.id_type == "slug":
        appid = confirm_appid(prices.title, ctx.steam)
    store = fetch_store(ctx, [appid] if appid is not None else [])  # one fetch
    out: dict[str, Any] = {
        "game": _game(resolved, prices),
        "currency": prices.currency,
        "channels": channels_dict(verdicts(prices, near_pct)),
        "best": best_dict(prices),
        "keyshop_note": KEYSHOP_NOTE,
        "ratings": ratings_for(ctx, appid, resolved.id_type, store),
    }
    steam_price = steam_price_for(ctx, appid, store)
    if steam_price is not None:
        out["steam_price"] = steam_price
    owned = owned_for(ctx, appid, prices.title)
    if owned is not None:
        out["owned"] = owned
    out["meta"] = meta_dict(meta)
    return out


# -- is_good_price -----------------------------------------------------------


def is_good_price(
    ctx: AppContext, ref: GameRef, price: Decimal, channel: Channel
) -> dict[str, Any]:
    _ = ctx.gg
    resolved = resolve(ref, ctx.steam)
    prices, meta = _price_one(ctx, resolved)
    low = (
        prices.historical_retail if channel == "retail" else prices.historical_keyshops
    )
    v = channel_verdict(channel, price, low, DEFAULT_NEAR_PCT)
    return {
        "game": _game(resolved, prices),
        "channel": channel,
        "your_price": str(price),
        "historical_low": _s(v.low),
        "pct_above_low": _s(v.pct_above_low),
        "verdict": v.verdict,
        "meta": meta_dict(meta),
    }


# -- price_check_list --------------------------------------------------------


def _rank(
    vs: dict[Channel, ChannelVerdict], choice: ChannelChoice, title: str
) -> tuple[int, int, Decimal, str]:
    """Qualifiers first, then lowest % above low in the chosen channels.

    Games with no comparable low in those channels go last, by title.
    """
    chosen = list(vs) if choice == "either" else [choice]
    pcts: list[Decimal] = []
    for ch in chosen:
        v = vs[ch]
        if v.pct_above_low is not None:
            pcts.append(v.pct_above_low)
        elif v.verdict == "at_low":
            pcts.append(Decimal(0))  # a zero low that is matched
    qualifies = bool(qualifying_channels(vs, choice))
    return (
        0 if qualifies else 1,
        0 if pcts else 1,
        min(pcts) if pcts else Decimal(0),
        title.casefold(),
    )


def _fetch_groups(
    ctx: AppContext, groups: dict[IdType, list[ResolvedGame]]
) -> tuple[dict[Key, GamePrices | None], set[Key], ResultMeta]:
    """One prices call per ID type."""
    priced: dict[Key, GamePrices | None] = {}
    unfetched: set[Key] = set()
    metas: list[ResultMeta] = []
    for id_type in _ID_TYPES:
        members = groups.get(id_type)
        if not members:
            continue
        result = ctx.gg.prices(id_type, [m.id for m in members])
        metas.append(result.meta)
        for item_id, item in result.items.items():
            priced[(id_type, item_id)] = item
        unfetched.update((id_type, item_id) for item_id in result.unfetched)
    return priced, unfetched, merge_meta(*metas)


def _resolve_all(
    ctx: AppContext,
    refs: list[GameRef],
    drop_owned: bool,
    unpriced: list[dict[str, Any]],
    excluded: list[dict[str, Any]],
    cap: int | None = None,
    over_cap: list[dict[str, Any]] | None = None,
) -> list[ResolvedGame]:
    """Resolve titles first; a failure is that entry's problem, not the list's.

    With `cap`, games past the first `cap` kept ones go to `over_cap` unpriced.
    Owned games are dropped first, so they never use up the cap.
    """
    kept: list[ResolvedGame] = []
    seen: set[Key] = set()
    for ref in refs:
        failure: ToolError | None = None
        resolved: ResolvedGame | None = None
        try:
            resolved = resolve(ref, ctx.steam)
        except ToolError as exc:
            failure = exc
        if resolved is None:
            reason = failure.message if failure else "could not resolve"
            unpriced.append({"input": ref.value, "reason": reason})
            continue
        key = (resolved.id_type, resolved.id)
        if key in seen:
            continue
        seen.add(key)
        if drop_owned and resolved.appid is not None:
            flags = ctx.ownership.flags(resolved.appid, None)
            if flags is not None and flags.owned_on_steam:
                excluded.append(
                    {
                        "game": {
                            "appid": resolved.appid,
                            "resolved_from": resolved.resolved_from,
                        },
                        "matched_by": resolved.matched_by,
                        "owned": owned_for(ctx, resolved.appid, None),
                    }
                )
                continue  # no record is spent on a game already owned
        if cap is not None and len(kept) >= cap:
            if over_cap is not None:
                skipped: dict[str, Any] = {"input": ref.value}
                if resolved.appid is not None:
                    skipped["appid"] = resolved.appid
                over_cap.append(skipped)
            continue
        kept.append(resolved)
    return kept


def price_check_list(
    ctx: AppContext,
    refs: list[GameRef],
    channel: ChannelChoice = "either",
    near_pct: Decimal = DEFAULT_NEAR_PCT,
    exclude_owned: bool = False,
    max_records: int | None = None,
) -> dict[str, Any]:
    _ = ctx.gg
    unpriced: list[dict[str, Any]] = []
    over_cap: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    out: dict[str, Any] = {}
    drop_owned = exclude_owned and ctx.ownership.configured
    if (exclude_owned and not drop_owned) or (
        drop_owned and ctx.ownership.flags(None, None) is None
    ):
        out["owned_unavailable"] = owned_gap(ctx)

    to_price = _resolve_all(
        ctx, refs, drop_owned, unpriced, excluded, max_records, over_cap
    )
    groups: dict[IdType, list[ResolvedGame]] = {}
    for resolved in to_price:
        groups.setdefault(resolved.id_type, []).append(resolved)
    priced, unfetched, meta = _fetch_groups(ctx, groups)

    ranked: list[tuple[tuple, dict[str, Any], ResolvedGame]] = []
    total = Decimal(0)
    counted = 0
    for resolved in to_price:
        key = (resolved.id_type, resolved.id)
        prices = priced.get(key)
        if key in unfetched or prices is None:
            reason = (
                "not fetched: GG.deals quota exhausted; retry after the reset time"
                if key in unfetched
                else "not found on GG.deals"
            )
            unpriced.append({"input": resolved.resolved_from, "reason": reason})
            continue
        owned = owned_for(ctx, resolved.appid, prices.title)
        vs = verdicts(prices, near_pct)
        entry: dict[str, Any] = {
            "game": {
                "title": prices.title,
                "url": prices.url,
                "resolved_from": resolved.resolved_from,
            },
            "matched_by": resolved.matched_by,
            "currency": prices.currency,
            "channels": channels_dict(vs),
            "qualifying_channels": qualifying_channels(vs, channel),
            "best": best_dict(prices),
        }
        if owned is not None:
            entry["owned"] = owned
        if drop_owned and owned is not None and owned.get("owned_on_steam"):
            excluded.append(entry)  # ownership matched by title, after pricing
            continue
        best = best_price(prices)
        if best is not None:
            total += best[1]
            counted += 1
        ranked.append((_rank(vs, channel, prices.title), entry, resolved))

    ranked.sort(key=lambda row: row[0])
    # Ratings for the whole list come from one batched GetItems call.
    store = fetch_store(ctx, [r.appid for _, _, r in ranked if r.appid is not None])
    for _, entry, resolved in ranked:
        entry["ratings"] = ratings_for(
            ctx, resolved.appid, resolved.id_type, store, with_metacritic=False
        )
    out.update(
        {
            "results": [entry for _, entry, _ in ranked],
            "unpriced": unpriced,
            "excluded_owned": excluded,
            "total_best": str(total.quantize(_CENT)) if counted else None,
            "total_best_note": (
                "sum of each priced game's lowest price across retail and "
                "keyshop; games without a price are not counted "
                f"({counted} of {len(ranked) + len(unpriced)} priced)"
            ),
            "meta": meta_dict(meta),
        }
    )
    if max_records is not None:
        out["not_checked_over_cap"] = over_cap
        if over_cap:
            out["not_checked_note"] = (
                f"{len(over_cap)} games were not priced because max_records is "
                f"{max_records}; raise it (quota allowing) to price more"
            )
    return out


# -- price_check_wishlist ----------------------------------------------------


def price_check_wishlist(
    ctx: AppContext,
    channel: ChannelChoice = "either",
    near_pct: Decimal = DEFAULT_NEAR_PCT,
    exclude_owned: bool = False,
    max_records: int = 100,
) -> dict[str, Any]:
    """price_check_list over the configured Steam account's public wishlist.

    Games are taken in Steam's wishlist order; the first `max_records` that
    are not dropped as owned are priced.
    """
    _ = ctx.gg  # fail on a missing GG.deals key before contacting Steam
    account = ctx.steam_account
    appids = account.wishlist()
    refs = [parse_game(str(appid)) for appid in appids]
    out = price_check_list(
        ctx, refs, channel, near_pct, exclude_owned, max(max_records, 0)
    )
    return {
        "wishlist": {"steam_id": account.steamid(), "size": len(appids)},
        **out,
    }


# -- raw lookups -------------------------------------------------------------


def _dump(result: FetchResult[Any]) -> dict[str, Any]:
    return {
        "items": {
            item_id: (
                None if item is None else item.model_dump(mode="json", by_alias=True)
            )
            for item_id, item in result.items.items()
        },
        "unfetched": list(result.unfetched),
        "meta": meta_dict(result.meta),
    }


def lookup_prices(ctx: AppContext, id_type: IdType, ids: list[str]) -> dict[str, Any]:
    gg = ctx.gg
    return _dump(gg.prices(id_type, _clean_ids(id_type, ids)))


def lookup_bundles(ctx: AppContext, id_type: IdType, ids: list[str]) -> dict[str, Any]:
    gg = ctx.gg
    return _dump(gg.bundles(id_type, _clean_ids(id_type, ids)))
