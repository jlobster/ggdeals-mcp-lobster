"""edition_value: every Steam purchase option for a game, priced against its parts."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ..context import AppContext
from ..errors import SteamNoDetails, SteamUnavailable, ToolError
from ..gameref import GameRef
from ..ggdeals import IdType
from ..models import GamePrices, ResultMeta
from ..pricing import best_price
from .discovery import resolve_seed
from .verdict import best_dict, merge_meta, meta_dict

_BEYOND = "not priced: beyond max_records"
_QUOTA = "not priced: GG.deals quota exhausted"
_UNKNOWN = "not on GG.deals"


@dataclass
class _Prices:
    """Prices fetched under one shared record budget, in call order."""

    ctx: AppContext
    budget: int
    metas: list[ResultMeta]
    found: dict[tuple[IdType, int], GamePrices | None]
    reasons: dict[tuple[IdType, int], str]
    beyond: int = 0

    def fetch(self, id_type: IdType, ids: list[int]) -> None:
        take, skip = ids[: self.budget], ids[self.budget :]
        self.budget -= len(take)
        self.beyond += len(skip)
        for ident in skip:
            self.reasons[(id_type, ident)] = _BEYOND
        if not take:
            return
        result = self.ctx.gg.prices(id_type, [str(i) for i in take])
        self.metas.append(result.meta)
        for ident in take:
            key = (id_type, ident)
            if str(ident) in result.unfetched:
                self.reasons[key] = _QUOTA
                continue
            self.found[key] = result.items.get(str(ident))
            if self.found[key] is None:
                self.reasons[key] = _UNKNOWN

    def best(self, id_type: IdType, ident: int) -> tuple[dict | None, Decimal | None]:
        prices = self.found.get((id_type, ident))
        picked = None if prices is None else best_price(prices)
        if picked is None:
            return None, None
        return best_dict(prices), picked[1]  # type: ignore[arg-type]

    def why(self, id_type: IdType, ident: int) -> str:
        return self.reasons.get((id_type, ident), "no current price")


def _unique(values: list[int]) -> list[int]:
    return list(dict.fromkeys(values))


def edition_value(
    ctx: AppContext, ref: GameRef, max_records: int = 30
) -> dict[str, Any]:
    _ = ctx.gg  # fail on a missing key before any Steam lookup
    appid, how, seed_meta = resolve_seed(ctx, ref, "edition_value")

    failure: SteamUnavailable | None = None
    no_details = False
    item = None
    try:
        item = ctx.steam.items([appid]).get(appid)
    except SteamUnavailable as exc:
        failure = exc
    if failure is None and item is None:
        raise ToolError("NOT_FOUND", "Steam has no store data for this game")
    options = item.purchase_options if item else []
    packages = _unique([o.packageid for o in options if o.packageid])
    bundles = _unique([o.bundleid for o in options if o.bundleid])
    included: dict = {}
    content_ids: list[int] = []
    dlc: list[int] = []
    names: dict[int, str] = {}
    if failure is None:
        try:
            included = ctx.steam.included(packages, bundles) if options else {}
            content_ids = _unique(
                [a for inc in included.values() for a in inc.included_appids]
            )
            names = {a: s.name for a, s in ctx.steam.items(content_ids).items()}
            dlc = ctx.steam.appdetails(appid).dlc
        except SteamNoDetails:
            no_details = True  # Steam answered: delisted or unknown, not an outage
        except SteamUnavailable as exc:
            failure = exc
    if no_details:
        raise ToolError("NOT_FOUND", "Steam has no store data for this game")
    if failure is not None:
        raise ToolError(
            "STEAM_UNAVAILABLE",
            failure.user_message(f"edition lookup ({failure.service})"),
        )
    assert item is not None

    # One budget across sub, bundle, then app lookups, in that order.
    priced = _Prices(ctx, max(max_records, 0), [seed_meta], {}, {})
    priced.fetch("sub", packages)
    priced.fetch("bundle", bundles)
    dlc_ids = [d for d in _unique(dlc) if d not in content_ids and d != appid]
    priced.fetch("app", content_ids + dlc_ids)

    out_options = []
    for opt in options:
        kind, ident, id_type = (
            ("package", opt.packageid, "sub")
            if opt.packageid
            else ("bundle", opt.bundleid, "bundle")
        )
        if ident is None:
            continue
        inc = included.get((kind, ident))
        contents: list[dict[str, Any]] = []
        unpriced: list[dict[str, Any]] = []
        total = Decimal(0)
        counted = 0
        for content in inc.included_appids if inc else []:
            best, amount = priced.best("app", content)
            name = names.get(content)
            contents.append({"appid": content, "name": name, "best": best})
            if amount is None:
                unpriced.append(
                    {
                        "appid": content,
                        "name": name,
                        "reason": priced.why("app", content),
                    }
                )
            else:
                total += amount
                counted += 1
        best, amount = priced.best(id_type, ident)  # type: ignore[arg-type]
        cheaper: bool | None = None
        if amount is not None and contents and not unpriced:
            cheaper = amount < total  # an unpriced part is never counted as free
        entry: dict[str, Any] = {
            "kind": kind,
            "id": ident,
            "name": opt.name,
            "best": best,
            "contents": contents,
            "contents_sum": str(total) if contents and not unpriced else None,
            "priced_contents_sum": str(total) if counted else None,
            "priced_contents": f"{counted} of {len(contents)}",
            "unpriced_contents": unpriced,
            "cheaper_than_contents": cheaper,
        }
        if best is None:
            entry["unpriced_reason"] = priced.why(id_type, ident)  # type: ignore[arg-type]
        out_options.append(entry)

    dlc_out = []
    for d in dlc_ids:
        best, _amount = priced.best("app", d)
        row: dict[str, Any] = {"appid": d, "best": best}
        if best is None:
            row["unpriced_reason"] = priced.why("app", d)
        dlc_out.append(row)

    return {
        "game": {"appid": appid, "name": item.name, "resolved_from": how},
        "options": out_options,
        "dlc": dlc_out,
        "beyond_max_records": priced.beyond,
        "meta": meta_dict(merge_meta(*priced.metas)),
    }
