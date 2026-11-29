"""Turn a GameRef into a concrete GG.deals lookup, echoing how it was read."""

from dataclasses import dataclass
from typing import Literal

from .errors import SteamUnavailable, ToolError
from .gameref import GameRef
from .ggdeals import IdType
from .steam import SearchItem, SteamClient


@dataclass
class ResolvedGame:
    id_type: IdType
    id: str
    appid: int | None
    matched_by: Literal["id", "url", "slug", "title"]
    resolved_from: str


def _is_url(raw: str) -> bool:
    """True when a non-title ref came from a URL rather than a bare ID or prefix."""
    return not (raw.isascii() and raw.isdigit()) and not raw.lower().startswith(
        ("sub:", "bundle:", "slug:")
    )


def exact_appid(title: str, steam: SteamClient) -> int | None:
    """The appid only for an exact case-insensitive name match, else None.

    Raises SteamUnavailable when the search itself fails.
    """
    wanted = title.casefold()
    for item in steam.search(title):
        if item.name.casefold() == wanted:
            return item.appid
    return None


def confirm_appid(title: str, steam: SteamClient) -> int | None:
    """Like exact_appid, but a failed search reads as no match."""
    try:
        return exact_appid(title, steam)
    except SteamUnavailable:
        return None


def _pick(title: str, items: list[SearchItem]) -> SearchItem | None:
    wanted = title.casefold()
    for item in items:
        if item.name.casefold() == wanted:
            return item
    for item in items:
        if item.type == "app":
            return item
    return None


def resolve(ref: GameRef, steam: SteamClient) -> ResolvedGame:
    if ref.kind in ("app", "sub", "bundle", "slug"):
        by_url = _is_url(ref.raw)
        if ref.kind == "slug":
            how = "GG.deals URL" if by_url else "slug"
            matched = "slug"
        else:
            how = "Steam URL" if by_url else ref.kind
            matched = "url" if by_url else "id"
        return ResolvedGame(
            ref.kind,
            ref.value,
            int(ref.value) if ref.kind == "app" else None,
            matched,  # type: ignore[arg-type]
            f"{how} → {ref.kind} {ref.value}",
        )

    unavailable = False
    items: list[SearchItem] = []
    try:
        items = steam.search(ref.value)
    except SteamUnavailable:
        unavailable = True
    if unavailable:
        raise ToolError(
            "STEAM_UNAVAILABLE",
            "title search is unavailable right now; pass a Steam app ID, "
            "Steam URL or GG.deals slug instead",
        )
    item = _pick(ref.value, items)
    if item is None:
        raise ToolError(
            "NOT_FOUND",
            f'no Steam app matches title "{ref.value}"; try find_game, or pass '
            "a Steam app ID, Steam URL or GG.deals slug",
        )
    return ResolvedGame(
        "app",
        str(item.appid),
        item.appid,
        "title",
        f'title "{ref.value}" → {item.name} (app {item.appid})',
    )
