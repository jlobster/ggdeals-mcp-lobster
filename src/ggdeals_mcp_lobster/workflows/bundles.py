"""Bundle workflows: per-game bundle check, bundle evaluator, ending soon.

GG.deals bundle games carry no Steam app ID, so owned counting is by exact
normalized title. Pagination URLs never reach this layer.
"""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from ..bundles_math import (
    bundle_status,
    cheapest_tier_with,
    ordered_tiers,
    per_game_cost,
    slug_from_url,
    tier_games,
)
from ..context import AppContext
from ..errors import ToolError
from ..gameref import GameRef
from ..models import Bundle, BundleTierGame, GamePrices, ResultMeta
from ..owned import OwnedUnavailable
from ..pricing import ChannelChoice, best_price
from ..resolve import resolve
from .ratings import owned_gap
from .verdict import merge_meta, meta_dict

_TENTH = Decimal("0.1")
_MAX_CANDIDATES = 10
_SOFT_CODES = ("RATE_LIMITED", "QUOTA_INSUFFICIENT")


# -- helpers -----------------------------------------------------------------


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _s(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _ref(b: Bundle) -> dict[str, Any]:
    return {"title": b.title, "url": b.url}


def _discount(price: Decimal, value_sum: Decimal | None) -> str | None:
    if not value_sum:
        return None
    pct = (1 - price / value_sum) * 100
    return str(pct.quantize(_TENTH, rounding=ROUND_HALF_UP))


def _value(prices: list[Decimal], picks: int | None) -> Decimal | None:
    """Sum of all prices, or of the top N for a build-your-own tier."""
    if not prices:
        return None
    chosen = prices if picks is None else sorted(prices, reverse=True)[:picks]
    return sum(chosen, Decimal(0))


def _tier_value(
    prices: list[Decimal], total: int, picks: int | None
) -> tuple[Decimal | None, Decimal | None, str, str]:
    """(full value or None, priced-only value, "k of n", basis text).

    The full value exists only when every game counted for the tier is priced;
    otherwise it is None and the priced-only sum stands on its own.
    """
    partial = _value(prices, picks)
    if picks is None:
        complete = len(prices) == total
        label = f"{len(prices)} of {total}"
        basis = (
            "all games"
            if complete
            else f"partial: {total - len(prices)} of {total} games unpriced"
        )
    else:
        complete = len(prices) >= picks
        label = f"{min(len(prices), picks)} of {picks}"
        basis = (
            f"top {picks} picks"
            if complete
            else f"partial: only {len(prices)} of {picks} picks priced"
        )
    return (partial if complete else None), partial, label, basis


def _standalone(
    prices: GamePrices | None, channel: ChannelChoice
) -> tuple[str, Decimal] | None:
    if prices is None:
        return None
    if channel == "either":
        return best_price(prices)
    value = prices.current_retail if channel == "retail" else prices.current_keyshops
    return None if value is None else (channel, value)


def _owned_steam_titles(
    ctx: AppContext, games: list[BundleTierGame]
) -> tuple[list[str] | None, str | None]:
    """(titles owned on Steam per Playnite, reason the list is unavailable).

    Both None when Playnite is not configured.
    """
    if not ctx.owned.configured:
        return None, None
    owned: list[str] = []
    for game in games:
        reason: str | None = None
        flags = None
        try:
            flags = ctx.owned.flags(None, game.title)
        except OwnedUnavailable as exc:
            reason = exc.reason
        if flags is None:
            return None, reason or owned_gap(ctx)
        if flags.owned_on_steam:
            owned.append(game.title)
    return owned, None


def _cross_check(
    ctx: AppContext,
) -> tuple[list[Bundle] | None, bool, ResultMeta | None, bool]:
    """One all_active() call: (bundles, complete, meta, failed).

    The cross-check is optional: a quota or upstream failure degrades the
    answer (end_unknown) instead of failing the tool.
    """
    failure: ToolError | None = None
    try:
        bundles, meta = ctx.gg.all_active()
    except ToolError as exc:
        if exc.code not in (*_SOFT_CODES, "UPSTREAM_ERROR", "AUTH_ERROR"):
            raise
        failure = exc
    if failure is not None:
        soft = failure.code in _SOFT_CODES
        skipped = ResultMeta(
            quota_limited=soft, reset_at=failure.reset_at if soft else None
        )
        return None, False, skipped, not soft
    return bundles, not meta.quota_limited, meta, False


# -- bundle_check ------------------------------------------------------------


def bundle_check(
    ctx: AppContext,
    ref: GameRef,
    channel: ChannelChoice = "either",
    now: datetime | None = None,
) -> dict[str, Any]:
    now = _now(now)
    _ = ctx.gg  # fail on a missing key before any Steam lookup
    resolved = resolve(ref, ctx.steam)
    fetched = ctx.gg.bundles(resolved.id_type, [resolved.id])
    if fetched.unfetched:
        raise ToolError(
            "QUOTA_INSUFFICIENT",
            "no GG.deals quota left for this lookup; try again after the reset time",
            fetched.meta.reset_at,
        )
    game = fetched.items.get(resolved.id)
    if game is None:
        raise ToolError(
            "NOT_FOUND", f"GG.deals has no bundle data for {resolved.resolved_from}"
        )
    metas = [fetched.meta]

    active: list[Bundle] = []
    upcoming: list[Bundle] = []
    ended: list[Bundle] = []
    for b in game.bundles:
        status = bundle_status(b, now)
        {"active": active, "upcoming": upcoming, "ended": ended}[status].append(b)

    standalone: tuple[str, Decimal] | None = None
    if active:
        priced = ctx.gg.prices(resolved.id_type, [resolved.id])
        metas.append(priced.meta)
        standalone = _standalone(priced.items.get(resolved.id), channel)

    live: list[Bundle] | None = None
    live_complete = False
    cross_failed = False
    if any(b.date_to is None for b in active):
        live, live_complete, cross_meta, cross_failed = _cross_check(ctx)
        if cross_meta is not None:
            metas.append(cross_meta)
    live_titles = {b.title.casefold() for b in live or []}

    def end_status(b: Bundle) -> str:
        if b.date_to is not None:
            return "scheduled"
        if b.title.casefold() in live_titles:
            return "active"
        return "possibly_ended" if live_complete else "end_unknown"

    active_out = []
    for b in active:
        i = cheapest_tier_with(b, game.url)
        entry: dict[str, Any] = {
            "bundle": _ref(b),
            "end_status": end_status(b),
            "cheapest_tier_price": None,
            "cheapest_tier_index": i,
            "per_game_cost": None,
            "ends": _iso(b.date_to),
            "vs_standalone": None,
        }
        if i is not None:
            price = ordered_tiers(b)[i].price
            entry["cheapest_tier_price"] = str(price)
            entry["per_game_cost"] = _s(per_game_cost(b, i))
            if standalone is not None:
                entry["vs_standalone"] = {
                    "standalone_channel": standalone[0],
                    "standalone_price": str(standalone[1]),
                    "saving": str(standalone[1] - price),
                }
            members = tier_games(b, i)
            owned, why = _owned_steam_titles(ctx, members)
            if owned is not None:
                entry["owned_in_tier"] = {
                    "owned_on_steam": len(owned),
                    "of": len(members),
                }
            elif why is not None:
                entry["owned_unavailable"] = why
        active_out.append(entry)

    upcoming_out = []
    for b in upcoming:
        i = cheapest_tier_with(b, game.url)
        upcoming_out.append(
            {
                "bundle": _ref(b),
                "starts": _iso(b.date_from),
                "cheapest_tier_price": (
                    None if i is None else str(ordered_tiers(b)[i].price)
                ),
            }
        )

    ever = [
        ordered_tiers(b)[i].price
        for b in [*active, *ended]
        if (i := cheapest_tier_with(b, game.url)) is not None
    ]
    ended_dates = [b.date_to for b in ended if b.date_to is not None]
    return {
        "game": {
            "title": game.title,
            "url": game.url,
            "resolved_from": resolved.resolved_from,
            "matched_by": resolved.matched_by,
        },
        "active": active_out,
        "upcoming": upcoming_out,
        "history": {
            "count": len(ended),
            "last_seen": _iso(max(ended_dates)) if ended_dates else None,
            "cheapest_tier_ever": _s(min(ever)) if ever else None,
        },
        "meta": {
            **meta_dict(merge_meta(*metas)),
            **(
                {
                    "cross_check_failed": True,
                    "cross_check_note": (
                        "the active-bundle cross-check failed, so open-ended "
                        "bundles show end_unknown"
                    ),
                }
                if cross_failed
                else {}
            ),
        },
    }


# -- bundles_ending_soon -----------------------------------------------------


def bundles_ending_soon(
    ctx: AppContext,
    days: int = 7,
    max_tier_price: Decimal | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = _now(now)
    horizon = now + timedelta(days=days)
    bundles, meta = ctx.gg.all_active()
    rows: list[tuple[datetime, dict[str, Any]]] = []
    for b in bundles:
        if bundle_status(b, now) != "active" or b.date_to is None:
            continue
        if b.date_to > horizon:
            continue
        tiers = ordered_tiers(b)
        cheapest = tiers[0] if tiers else None
        if max_tier_price is not None and (
            cheapest is None or cheapest.price > max_tier_price
        ):
            continue
        top = len(tiers) - 1
        if not tiers:
            count = 0
        elif tiers[top].games_count is not None:
            count = tiers[top].games_count
        else:
            count = len(tier_games(b, top))
        rows.append(
            (
                b.date_to,
                {
                    "title": b.title,
                    "url": b.url,
                    "ends": _iso(b.date_to),
                    "cheapest_tier_price": (
                        None if cheapest is None else str(cheapest.price)
                    ),
                    "game_count": count,
                    "currency": None if cheapest is None else cheapest.currency,
                },
            )
        )
    rows.sort(key=lambda row: (row[0], row[1]["title"].casefold()))
    return {"bundles": [row for _, row in rows], "meta": meta_dict(meta)}


# -- evaluate_bundle ---------------------------------------------------------


def _find_bundle(
    ctx: AppContext, title: str | None, now: datetime
) -> tuple[Bundle, ResultMeta]:
    if title is None:
        raise ToolError("INVALID_INPUT", "give a bundle title")
    pool, meta = ctx.gg.all_active()
    seen: set[str] = set()
    live: list[Bundle] = []
    for b in pool:
        key = b.url or b.title.casefold()
        if bundle_status(b, now) == "active" and key not in seen:
            seen.add(key)
            live.append(b)
    wanted = title.strip().casefold()
    exact = [b for b in live if b.title.casefold() == wanted]
    live = (
        exact if len(exact) == 1 else [b for b in live if wanted in b.title.casefold()]
    )
    if not live:
        if meta.quota_limited:
            raise ToolError(
                "QUOTA_INSUFFICIENT",
                "the active bundle list was only partly read before GG.deals "
                "quota ran out, so the bundle may exist; retry after the reset time",
                meta.reset_at,
            )
        raise ToolError(
            "NOT_FOUND",
            "no active bundle matches; try bundles_ending_soon to see titles",
        )
    if len(live) > 1:
        names = "; ".join(sorted({b.title for b in live})[:_MAX_CANDIDATES])
        raise ToolError(
            "NOT_FOUND", f"more than one active bundle matches; pick one of: {names}"
        )
    return live[0], meta


def evaluate_bundle(
    ctx: AppContext,
    title: str | None = None,
    max_records: int = 60,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = _now(now)
    bundle, meta = _find_bundle(ctx, title, now)
    tiers = ordered_tiers(bundle)

    # Every distinct game across tiers, in first-seen order.
    games: dict[str, BundleTierGame] = {}
    for t in tiers:
        for g in t.games:
            games.setdefault(g.url, g)
    slug_of = {url: slug_from_url(url) for url in games}
    slugs = list(dict.fromkeys(s for s in slug_of.values() if s))[: max(max_records, 0)]

    values: dict[str, Decimal] = {}
    reasons: dict[str, str] = {}
    metas = [meta]
    if slugs:
        result = ctx.gg.prices("slug", slugs)
        metas.append(result.meta)
        for slug in slugs:
            item = result.items.get(slug)
            best = None if item is None else best_price(item)
            if slug in result.unfetched:
                reasons[slug] = "not fetched: GG.deals quota exhausted"
            elif best is None:
                reasons[slug] = "no current price"
            else:
                values[slug] = best[1]
    covered = set(slugs)

    def reason(game: BundleTierGame) -> str | None:
        slug = slug_of[game.url]
        if slug is None:
            return "no GG.deals slug"
        if slug not in covered:
            return "beyond max_records"
        return reasons.get(slug)

    out_tiers = []
    for i, tier in enumerate(tiers):
        members = tier_games(bundle, i)
        priced = [(g, values[slug_of[g.url]]) for g in members if reason(g) is None]
        value_sum, priced_sum, priced_label, basis = _tier_value(
            [v for _, v in priced], len(members), tier.games_count
        )
        entry: dict[str, Any] = {
            "index": i,
            "price": str(tier.price),
            "games_count": tier.games_count,
            "game_count": len(members),
            "value_sum": _s(value_sum),
            "priced_value_sum": _s(priced_sum),
            "priced_games": priced_label,
            "value_basis": basis,
            "unpriced_games": [
                {"title": g.title, "reason": reason(g)}
                for g in members
                if reason(g) is not None
            ],
            "discount_pct": _discount(tier.price, value_sum),
        }
        owned, why = _owned_steam_titles(ctx, members)
        if why is not None:
            entry["owned_unavailable"] = why
        if owned is not None:
            owned_set = set(owned)
            unowned = [v for g, v in priced if g.title not in owned_set]
            unowned_total = sum(1 for g in members if g.title not in owned_set)
            u_sum, u_priced, u_label, u_basis = _tier_value(
                unowned, unowned_total, tier.games_count
            )
            entry["unowned_value_sum"] = _s(u_sum)
            entry["unowned_priced_value_sum"] = _s(u_priced)
            entry["unowned_priced_games"] = u_label
            entry["unowned_value_basis"] = u_basis
            entry["unowned_discount_pct"] = _discount(tier.price, u_sum)
            entry["owned_games"] = owned
        out_tiers.append(entry)

    return {
        "bundle": {
            **_ref(bundle),
            "starts": _iso(bundle.date_from),
            "ends": _iso(bundle.date_to),
            "build_your_own": any(t.games_count is not None for t in tiers),
        },
        "tiers": out_tiers,
        "meta": meta_dict(merge_meta(*metas)),
    }
