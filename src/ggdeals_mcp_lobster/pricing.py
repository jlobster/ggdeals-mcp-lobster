"""Channel verdict arithmetic. All money is Decimal; None is never treated as 0."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from .models import GamePrices

Channel = Literal["retail", "keyshop"]
ChannelChoice = Literal["retail", "keyshop", "either"]
Verdict = Literal["at_low", "near_low", "above", "no_data"]

DEFAULT_NEAR_PCT = Decimal("0.10")
_CHANNELS: tuple[Channel, ...] = ("retail", "keyshop")
_TENTH = Decimal("0.1")


@dataclass
class ChannelVerdict:
    channel: Channel
    current: Decimal | None
    low: Decimal | None
    pct_above_low: Decimal | None
    verdict: Verdict


def channel_verdict(
    channel: Channel,
    current: Decimal | None,
    low: Decimal | None,
    near_pct: Decimal,
) -> ChannelVerdict:
    if current is None or low is None:
        return ChannelVerdict(channel, current, low, None, "no_data")
    if low == 0:
        verdict: Verdict = "at_low" if current == 0 else "above"
        return ChannelVerdict(channel, current, low, None, verdict)
    pct = ((current - low) / low * 100).quantize(_TENTH, rounding=ROUND_HALF_UP)
    if current <= low:
        verdict = "at_low"
    elif current <= low * (1 + near_pct):
        verdict = "near_low"
    else:
        verdict = "above"
    return ChannelVerdict(channel, current, low, pct, verdict)


def verdicts(p: GamePrices, near_pct: Decimal) -> dict[Channel, ChannelVerdict]:
    return {
        "retail": channel_verdict(
            "retail", p.current_retail, p.historical_retail, near_pct
        ),
        "keyshop": channel_verdict(
            "keyshop", p.current_keyshops, p.historical_keyshops, near_pct
        ),
    }


def best_price(p: GamePrices) -> tuple[Channel, Decimal] | None:
    """Lowest current price across channels; retail wins a tie."""
    candidates: list[tuple[Channel, Decimal]] = []
    if p.current_retail is not None:
        candidates.append(("retail", p.current_retail))
    if p.current_keyshops is not None:
        candidates.append(("keyshop", p.current_keyshops))
    if not candidates:
        return None
    return min(candidates, key=lambda c: c[1])


def _in_choice(choice: ChannelChoice) -> tuple[Channel, ...]:
    return _CHANNELS if choice == "either" else (choice,)


def qualifying_channels(
    vs: dict[Channel, ChannelVerdict], choice: ChannelChoice
) -> list[Channel]:
    return [
        ch
        for ch in _in_choice(choice)
        if ch in vs and vs[ch].verdict in ("at_low", "near_low")
    ]


def sort_key(
    vs: dict[Channel, ChannelVerdict], choice: ChannelChoice
) -> tuple[int, Decimal]:
    """Lowest pct_above_low among qualifying channels; no qualifier sorts last."""
    pcts = [
        vs[ch].pct_above_low if vs[ch].pct_above_low is not None else Decimal(0)
        for ch in qualifying_channels(vs, choice)
    ]
    if not pcts:
        return (1, Decimal(0))
    return (0, min(pcts))
