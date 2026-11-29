"""Owned-game flags from Steam and Playnite combined.

Precedence: when the Steam owned list is available, it alone decides
`owned_on_steam` (`owned_per: "steam"`). Playnite decides it only when Steam is
not configured or not available (`owned_per: "playnite"`). `family_shared` and
`owned_elsewhere` always come from Playnite, since GetOwnedGames lists only
games the account itself owns.
"""

from dataclasses import dataclass
from typing import Any, Literal

from .owned import OwnedFlags, OwnedSource, OwnedUnavailable, normalize_title
from .steam_account import SteamAccount, SteamOwnedList

NOT_CONFIGURED = (
    "no owned-games source configured (set up Steam owned games or Playnite; "
    "see the status tool)"
)


@dataclass(frozen=True)
class CombinedFlags:
    owned_on_steam: bool
    owned_per: Literal["steam", "playnite"]
    playnite: OwnedFlags | None  # family_shared and owned_elsewhere live here
    steam_list: SteamOwnedList | None


class Ownership:
    def __init__(self, playnite: OwnedSource, steam: SteamAccount) -> None:
        self.playnite = playnite
        self.steam = steam

    @property
    def configured(self) -> bool:
        return bool(self.playnite.configured or self.steam.owned_configured)

    def _playnite_flags(
        self, appid: int | None, title: str | None
    ) -> tuple[OwnedFlags | None, str | None]:
        if not self.playnite.configured:
            return None, None
        try:
            return self.playnite.flags(appid, title), None
        except OwnedUnavailable as exc:
            return None, exc.reason

    def flags(self, appid: int | None, title: str | None) -> CombinedFlags | None:
        """None when no configured source has a list right now."""
        steam_list = self.steam.owned() if self.steam.owned_configured else None
        pn, _ = self._playnite_flags(appid, title)
        if steam_list is not None:
            if appid is not None:
                on_steam = appid in steam_list.appids
            else:
                norm = normalize_title(title) if title else ""
                on_steam = bool(norm) and norm in steam_list.titles
            return CombinedFlags(on_steam, "steam", pn, steam_list)
        if pn is not None:
            return CombinedFlags(pn.owned_on_steam, "playnite", pn, None)
        return None

    def playnite_gap(self) -> str:
        status = self.playnite.status()
        if status.loading:
            if status.progress is not None:
                done, total = status.progress
                return f"owned list still loading ({done} of {total})"
            return "owned list still loading"
        return status.error or "owned list not available yet"

    def gap(self) -> str:
        """Why no owned flags are available right now."""
        if not self.configured:
            return NOT_CONFIGURED
        steam = (
            self.steam.owned_error() or "owned list not available"
            if self.steam.owned_configured
            else None
        )
        playnite = self.playnite_gap() if self.playnite.configured else None
        if steam is not None and playnite is not None:
            return f"Steam: {steam}; Playnite: {playnite}"
        return steam or playnite or NOT_CONFIGURED

    def describe(self, appid: int | None, title: str | None) -> dict[str, Any] | None:
        """The `owned` block of a result; None when nothing is configured."""
        if not self.configured:
            return None
        flags = self.flags(appid, title)
        if flags is None:
            return {"owned_unavailable": self.gap()}
        out: dict[str, Any] = {
            "owned_on_steam": flags.owned_on_steam,
            "owned_per": flags.owned_per,
        }
        if flags.owned_per == "steam":
            lst = flags.steam_list
            if lst is not None and lst.stale:
                out["stale"] = True  # Steam failed; this is an older copy
                age = self.steam.status().get("owned_age_seconds")
                if age is not None:
                    out["owned_list_age_hours"] = age // 3600
        elif self.steam.owned_configured:
            out["steam_unavailable"] = (
                self.steam.owned_error() or "Steam owned list not available"
            )
        pn = flags.playnite
        if pn is not None:
            out["family_shared"] = pn.family_shared
            out["owned_elsewhere"] = list(pn.owned_elsewhere)
            out["family_and_elsewhere_per"] = "playnite"
            lst = self.playnite.current()
            if flags.owned_per == "playnite" and lst is not None and lst.stale:
                out["stale"] = True  # Playnite was unreachable; an older copy
                age = self.playnite.status().age_seconds
                if age is not None:
                    out["owned_list_age_hours"] = age // 3600
            if lst is not None and lst.incomplete:
                out["incomplete"] = lst.incomplete
        elif self.playnite.configured:
            out["playnite_unavailable"] = self.playnite_gap()
        return out
