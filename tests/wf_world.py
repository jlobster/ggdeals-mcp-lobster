"""A fake GG.deals plus Steam for the Steam-backed workflow tests."""

import json
from types import SimpleNamespace

import httpx2
from conftest import mock_http

from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.context import AppContext
from ggdeals_mcp_lobster.credentials import KeyLookup
from ggdeals_mcp_lobster.ggdeals import GGDealsClient
from ggdeals_mcp_lobster.owned import OwnedFlags, OwnedStatus
from ggdeals_mcp_lobster.quota import QuotaLedger
from ggdeals_mcp_lobster.steam import SteamClient

KEY = "FAKEKEY"
HEADERS = {
    "x-ratelimit-limit": "100",
    "x-ratelimit-remaining": "90",
    "x-ratelimit-reset": "1795000000",
}


def gp(title, slug, retail, keyshop, low_retail="10.00", low_keyshop="10.00"):
    return {
        "title": title,
        "url": f"https://gg.deals/game/{slug}/",
        "prices": {
            "currentRetail": retail,
            "currentKeyshops": keyshop,
            "historicalRetail": low_retail,
            "historicalKeyshops": low_keyshop,
            "currency": "USD",
        },
    }


class World:
    def __init__(self):
        self.prices: dict[str, dict[str, dict | None]] = {
            "by-steam-app-id": {},
            "by-steam-sub-id": {},
            "by-steam-bundle-id": {},
            "by-slug": {},
        }
        self.search_items: list[dict] = []
        # appid -> {name, tags, options: [{packageid|bundleid, name, final}]}
        self.apps: dict[int, dict] = {}
        # ("package"|"bundle", id) -> {name, appids}
        self.included: dict[tuple[str, int], dict] = {}
        self.dlc: dict[int, list[int]] = {}
        # list of (tag-set, ids) tried in order; first whose tag-set equals wins
        self.query_results: dict[frozenset[int], list[int]] = {}
        self.down: set[str] = set()
        self.no_details: set[int] = set()  # appdetails says success: false
        self.gg_requests: list[httpx2.Request] = []
        self.steam_requests: list[httpx2.Request] = []
        self.queries: list[list[int]] = []
        self.getitems_calls: list[list[int]] = []

    # -- GG.deals --
    def gg(self, request):
        self.gg_requests.append(request)
        name = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        raw = request.url.params.get("ids") or request.url.params.get("slugs")
        table = self.prices.get(name, {})
        data = {i: table.get(i) for i in raw.split(",")}
        return httpx2.Response(
            200, json={"success": True, "data": data}, headers=HEADERS
        )

    def gg_ids(self, name):
        out = []
        for r in self.gg_requests:
            if r.url.path.rstrip("/").endswith(name):
                raw = r.url.params.get("ids") or r.url.params.get("slugs")
                out.append(raw.split(","))
        return out

    def records(self):
        return sum(len(ids) for name in self.prices for ids in self.gg_ids(name))

    # -- Steam --
    def steam(self, request):
        self.steam_requests.append(request)
        url = str(request.url)
        for service, needle in (
            ("storesearch", "storesearch"),
            ("getitems", "GetItems"),
            ("query", "Query"),
            ("appdetails", "appdetails"),
        ):
            if needle in url and service in self.down:
                return httpx2.Response(500, text="boom")
        if "storesearch" in url:
            return httpx2.Response(200, json={"items": self.search_items})
        if "GetItems" in url:
            payload = json.loads(request.url.params["input_json"])
            ids = payload["ids"]
            if "include_included_items" in payload["data_request"]:
                return httpx2.Response(
                    200, json={"response": {"store_items": self._included(ids)}}
                )
            self.getitems_calls.append([e["appid"] for e in ids])
            rows = [self._app_row(e["appid"]) for e in ids]
            return httpx2.Response(200, json={"response": {"store_items": rows}})
        if "Query" in url:
            payload = json.loads(request.url.params["input_json"])
            groups = payload["query"]["filters"]["tagids_must_match"]
            tags = [g["tagids"][0] for g in groups]
            self.queries.append(tags)
            ids = self.query_results.get(frozenset(tags), [])
            ids = ids[: payload["query"]["count"]]
            return httpx2.Response(
                200,
                json={
                    "response": {
                        "metadata": {"total_matching_records": len(ids)},
                        "ids": [{"appid": a} for a in ids],
                    }
                },
            )
        if "appdetails" in url:
            appid = int(request.url.params["appids"])
            if appid in self.no_details:
                return httpx2.Response(200, json={str(appid): {"success": False}})
            return httpx2.Response(
                200,
                json={
                    str(appid): {
                        "success": True,
                        "data": {
                            "steam_appid": appid,
                            "name": "x",
                            "dlc": self.dlc.get(appid, []),
                        },
                    }
                },
            )
        return httpx2.Response(404)

    def _app_row(self, appid):
        cfg = self.apps.get(appid)
        if cfg is None:
            return {"id": appid, "success": 2}
        row = {
            "id": appid,
            "appid": appid,
            "name": cfg["name"],
            "tagids": cfg.get("tags", []),
            "purchase_options": [
                {
                    "packageid": o.get("packageid"),
                    "bundleid": o.get("bundleid"),
                    "purchase_option_name": o["name"],
                    "final_price_in_cents": o["final"],
                }
                for o in cfg.get("options", [])
            ],
        }
        if cfg.get("pct") is not None:
            row["reviews"] = {
                "summary_filtered": {
                    "review_count": cfg.get("count", 500),
                    "percent_positive": cfg["pct"],
                    "review_score_label": "Very Positive",
                }
            }
        return row

    def _included(self, ids):
        rows = []
        for e in ids:
            kind, ident = (
                ("package", e["packageid"])
                if "packageid" in e
                else (
                    "bundle",
                    e["bundleid"],
                )
            )
            cfg = self.included.get((kind, ident))
            if cfg is None:
                rows.append({"id": ident, "success": 2})
                continue
            rows.append(
                {
                    "id": ident,
                    "item_type": 1 if kind == "package" else 2,
                    "name": cfg["name"],
                    "included_appids": cfg["appids"],
                }
            )
        return rows


class FakeOwned:
    configured = True

    def __init__(self, steam=(), loading=False):
        self.steam = set(steam)
        self.loading = loading

    def flags(self, appid, title):
        if self.loading:
            return None
        return OwnedFlags(appid in self.steam, False, [])

    def status(self):
        return OwnedStatus(
            configured=True,
            loading=self.loading,
            progress=None,
            reachable=None,
            steam_count=None,
            family_count=None,
            elsewhere_count=None,
            age_seconds=None,
            error=None,
        )

    def current(self):
        return None if self.loading else SimpleNamespace(stale=False, incomplete=0)


def make_ctx(tmp_path, world, owned=None):
    cache = Cache(tmp_path / "c.sqlite3")
    quota = QuotaLedger(cache.path)
    ctx = AppContext(
        steam=SteamClient(cache, http=mock_http(world.steam)),
        cache=cache,
        quota=quota,
        key=KeyLookup(KEY, "env", tmp_path / "cfg" / ".env"),
        owned=owned,
    )
    ctx._gg = GGDealsClient(KEY, cache, quota, http=mock_http(world.gg))
    return ctx
