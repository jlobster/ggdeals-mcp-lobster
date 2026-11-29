"""Pure bundle arithmetic: status windows, tier game unions and per-game cost."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from .models import Bundle, BundleTier, BundleTierGame

BundleStatus = Literal["active", "upcoming", "ended"]

_CENT = Decimal("0.01")
_SLUG = re.compile(r"[a-z0-9-]+")
_GAME_URL = re.compile(r"https://gg\.deals/game/([^/?#]+)/?")


def bundle_status(b: Bundle, now: datetime) -> BundleStatus:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(UTC)
    if b.date_from > now:
        return "upcoming"
    if b.date_to is not None and b.date_to <= now:
        return "ended"
    return "active"


def is_active(b: Bundle, now: datetime) -> bool:
    return bundle_status(b, now) == "active"


def ordered_tiers(b: Bundle) -> list[BundleTier]:
    return sorted(b.tiers, key=lambda t: t.price)


def _is_byo(b: Bundle) -> bool:
    return any(t.games_count is not None for t in b.tiers)


def tier_games(b: Bundle, i: int) -> list[BundleTierGame]:
    tiers = ordered_tiers(b)
    if _is_byo(b):
        return list(tiers[i].games)
    seen: set[str] = set()
    out: list[BundleTierGame] = []
    for t in tiers[: i + 1]:
        for game in t.games:
            if game.url not in seen:
                seen.add(game.url)
                out.append(game)
    return out


def per_game_cost(b: Bundle, i: int) -> Decimal | None:
    tier = ordered_tiers(b)[i]
    count = tier.games_count if tier.games_count is not None else len(tier_games(b, i))
    if not count:
        return None
    return (tier.price / count).quantize(_CENT, rounding=ROUND_HALF_UP)


def cheapest_tier_with(b: Bundle, game_url: str) -> int | None:
    for i in range(len(b.tiers)):
        if any(g.url == game_url for g in tier_games(b, i)):
            return i
    return None


def slug_from_url(url: str) -> str | None:
    m = _GAME_URL.fullmatch(url)
    if m is None:
        return None
    slug = m.group(1).lower()
    return slug if _SLUG.fullmatch(slug) else None
