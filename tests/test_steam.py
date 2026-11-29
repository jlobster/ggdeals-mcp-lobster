import json
from pathlib import Path

import httpx2
import pytest
from conftest import mock_http

from ggdeals_mcp_lobster import __version__
from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.errors import SteamUnavailable
from ggdeals_mcp_lobster.steam import CircuitBreaker, SteamClient

FIXTURES = Path(__file__).parent / "fixtures" / "steam"


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make(tmp_path, handler, clock=None):
    cache = Cache(tmp_path / "cache.sqlite3")
    breaker = CircuitBreaker(clock=clock) if clock else None
    return SteamClient(cache, http=mock_http(handler), breaker=breaker), cache


def json_handler(body):
    return lambda request: httpx2.Response(200, json=body)


# Each service: fixture, a callable exercising the client, and a way to
# break the fixture by removing a required field.
def _drop_first_item_key(key):
    def mutate(body):
        body["items"][0].pop(key)
        return body

    return mutate


def _drop_store_item_key(key):
    def mutate(body):
        body["response"]["store_items"][0].pop(key)
        return body

    return mutate


def _drop_query_appid(body):
    body["response"]["ids"][0].pop("appid")
    return body


def _drop_appdetails_name(body):
    body["1145350"]["data"].pop("name")
    return body


SERVICES = {
    "storesearch": (
        "storesearch_hades.json",
        lambda c: c.search("hades"),
        _drop_first_item_key("name"),
    ),
    "getitems": (
        "getitems_apps.json",
        lambda c: c.items([1145350, 1145360, 620]),
        _drop_store_item_key("name"),
    ),
    "query": (
        "query_discounted.json",
        lambda c: c.query_discounted([1716], 5),
        _drop_query_appid,
    ),
    "appdetails": (
        "appdetails_1145350.json",
        lambda c: c.appdetails(1145350),
        _drop_appdetails_name,
    ),
}


def test_contract_storesearch(tmp_path):
    client, _ = make(tmp_path, json_handler(fixture("storesearch_hades.json")))
    items = client.search("hades")
    first = items[0]
    assert (first.appid, first.name, first.type) == (1145350, "Hades II", "app")
    assert first.price_cents == 2099
    assert first.metascore == 94
    assert first.windows is True
    by_id = {i.appid: i for i in items}
    assert by_id[2950840].metascore is None  # "" maps to None
    assert by_id[755800].price_cents is None  # null price stays None


def test_contract_getitems_apps(tmp_path):
    client, _ = make(tmp_path, json_handler(fixture("getitems_apps.json")))
    items = client.items([1145350, 1145360, 620])
    hades2 = items[1145350]
    assert hades2.name == "Hades II"
    assert hades2.review_pct == 95
    assert hades2.review_count > 0
    assert hades2.review_label == "Overwhelmingly Positive"
    assert hades2.tagids
    assert any(o.bundleid == 61368 for o in hades2.purchase_options)
    assert any(o.packageid == 390036 for o in hades2.purchase_options)
    assert isinstance(hades2.steam_price_cents, int)
    # Discounted app: original price and discount present.
    assert hades2.steam_price_cents == 2099
    assert hades2.steam_original_cents == 2999
    assert hades2.steam_discount_pct == 30
    assert hades2.steam_original_cents > hades2.steam_price_cents
    # Undiscounted app: both None.
    portal = items[620]
    assert portal.steam_price_cents == 999
    assert portal.steam_original_cents is None
    assert portal.steam_discount_pct is None


def test_contract_getitems_included(tmp_path):
    client, _ = make(tmp_path, json_handler(fixture("getitems_packages.json")))
    included = client.included([390036], [61368])
    assert included[("package", 390036)].included_appids == [1145350]
    bundle = included[("bundle", 61368)]
    assert bundle.kind == "bundle"
    assert bundle.name == "Hades + Hades II"
    assert 1145360 in bundle.included_appids
    assert 1145350 in bundle.included_appids


def test_contract_query(tmp_path):
    client, _ = make(tmp_path, json_handler(fixture("query_discounted.json")))
    assert client.query_discounted([1716], 5) == [
        3042580,
        3043020,
        3043370,
        3043960,
        3044420,
    ]


def test_contract_appdetails(tmp_path):
    client, _ = make(tmp_path, json_handler(fixture("appdetails_1145350.json")))
    details = client.appdetails(1145350)
    assert details.appid == 1145350
    assert details.name == "Hades II"
    assert 2950840 in details.dlc
    assert details.metacritic == 94


def test_request_shapes(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        name = {
            "storesearch": "storesearch_hades.json",
            "GetItems": "getitems_apps.json",
            "Query": "query_discounted.json",
            "appdetails": "appdetails_1145350.json",
        }
        for key, fx in name.items():
            if key in request.url.path:
                return httpx2.Response(200, json=fixture(fx))
        raise AssertionError(request.url)

    client, _ = make(tmp_path, handler)
    client.search("hades", limit=3)
    client.items([1145350])
    client.query_discounted([1716, 19], 5)
    client.appdetails(1145350)
    search, getitems, query, details = seen
    assert search.url.params["term"] == "hades"
    assert search.url.params["cc"] == "US"
    assert search.url.params["l"] == "english"
    data = json.loads(getitems.url.params["input_json"])
    assert data["ids"] == [{"appid": 1145350}]
    assert data["context"] == {"language": "english", "country_code": "US"}
    assert data["data_request"]["include_reviews"] is True
    assert data["data_request"]["include_tag_count"] == 20
    assert data["data_request"]["include_all_purchase_options"] is True
    q = json.loads(query.url.params["input_json"])["query"]
    assert q["count"] == 5
    assert q["filters"]["price_filters"]["only_discounted"] is True
    assert q["filters"]["type_filters"]["include_games"] is True
    assert q["filters"]["released_only"] is True
    # One group per tag, so every tag must match.
    assert q["filters"]["tagids_must_match"] == [{"tagids": [1716]}, {"tagids": [19]}]
    assert details.url.params["appids"] == "1145350"
    assert details.url.params["cc"] == "us"
    for request in seen:
        assert request.headers["user-agent"] == f"ggdeals-mcp-lobster/{__version__}"
        assert "appreviews" not in request.url.path


def test_included_request_shape(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=fixture("getitems_packages.json"))

    client, _ = make(tmp_path, handler)
    client.included([390036], [61368])
    data = json.loads(seen[0].url.params["input_json"])
    assert data["ids"] == [{"packageid": 390036}, {"bundleid": 61368}]
    assert data["data_request"]["include_included_items"] is True


@pytest.mark.parametrize("service", list(SERVICES))
def test_html_body_raises_unavailable(tmp_path, service):
    _, call, _ = SERVICES[service]
    client, _ = make(
        tmp_path,
        lambda r: httpx2.Response(
            200, text="<html>nope</html>", headers={"content-type": "text/html"}
        ),
    )
    with pytest.raises(SteamUnavailable) as info:
        call(client)
    assert info.value.service == service


@pytest.mark.parametrize("service", list(SERVICES))
def test_redirect_raises_unavailable(tmp_path, service):
    _, call, _ = SERVICES[service]
    client, _ = make(
        tmp_path,
        lambda r: httpx2.Response(
            302, headers={"location": "https://store.steampowered.com/"}
        ),
    )
    with pytest.raises(SteamUnavailable) as info:
        call(client)
    assert info.value.service == service


@pytest.mark.parametrize("service", list(SERVICES))
def test_non_200_raises_unavailable(tmp_path, service):
    _, call, _ = SERVICES[service]
    client, _ = make(tmp_path, lambda r: httpx2.Response(500, json={}))
    with pytest.raises(SteamUnavailable):
        call(client)


@pytest.mark.parametrize("service", list(SERVICES))
def test_missing_field_raises_unavailable(tmp_path, service):
    fx, call, mutate = SERVICES[service]
    client, _ = make(tmp_path, json_handler(mutate(fixture(fx))))
    with pytest.raises(SteamUnavailable) as info:
        call(client)
    assert info.value.service == service


@pytest.mark.parametrize("service", list(SERVICES))
def test_timeout_raises_unavailable(tmp_path, service):
    _, call, _ = SERVICES[service]

    def handler(request):
        raise httpx2.ReadTimeout("timed out", request=request)

    client, _ = make(tmp_path, handler)
    with pytest.raises(SteamUnavailable) as info:
        call(client)
    assert info.value.service == service
    # Neither the cause nor the context may carry the URL-bearing httpx2 error.
    assert info.value.__cause__ is None
    assert info.value.__context__ is None
    assert "http" not in str(info.value)


def test_breaker_skips_service_for_600s(tmp_path):
    calls = []
    clock = Clock()

    def handler(request):
        calls.append(request)
        return httpx2.Response(200, text="<html></html>")

    client, _ = make(tmp_path, handler, clock)
    with pytest.raises(SteamUnavailable):
        client.search("hades")
    assert len(calls) == 1
    clock.now += 599
    with pytest.raises(SteamUnavailable, match="temporarily disabled"):
        client.search("hades")
    assert len(calls) == 1
    clock.now += 2  # 601 s after the failure
    with pytest.raises(SteamUnavailable):
        client.search("hades")
    assert len(calls) == 2


def test_breaker_recovers_after_cooldown(tmp_path):
    clock = Clock()
    state = {"fail": True}

    def handler(request):
        if state["fail"]:
            return httpx2.Response(500)
        return httpx2.Response(200, json=fixture("storesearch_hades.json"))

    client, _ = make(tmp_path, handler, clock)
    with pytest.raises(SteamUnavailable):
        client.search("hades")
    state["fail"] = False
    clock.now += 601
    assert client.search("hades")


def test_breaker_is_per_service(tmp_path):
    clock = Clock()

    def handler(request):
        if "storesearch" in request.url.path:
            return httpx2.Response(500)
        return httpx2.Response(200, json=fixture("appdetails_1145350.json"))

    client, _ = make(tmp_path, handler, clock)
    with pytest.raises(SteamUnavailable):
        client.search("hades")
    assert client.appdetails(1145350).name == "Hades II"
    with pytest.raises(SteamUnavailable, match="temporarily disabled"):
        client.search("hades")


def test_circuit_breaker_unit():
    clock = Clock()
    breaker = CircuitBreaker(clock=clock)
    breaker.check("query")
    breaker.trip("query")
    with pytest.raises(SteamUnavailable) as info:
        breaker.check("query")
    assert info.value.reason == "temporarily disabled after a recent failure"
    breaker.check("getitems")


def test_results_cached(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        for key, fx in (
            ("storesearch", "storesearch_hades.json"),
            ("GetItems", "getitems_apps.json"),
            ("Query", "query_discounted.json"),
            ("appdetails", "appdetails_1145350.json"),
        ):
            if key in request.url.path:
                return httpx2.Response(200, json=fixture(fx))
        raise AssertionError(request.url)

    client, _ = make(tmp_path, handler)
    first = [
        client.search("hades"),
        client.items([1145350, 1145360, 620]),
        client.query_discounted([1716], 5),
        client.appdetails(1145350),
    ]
    assert len(calls) == 4
    second = [
        client.search("hades"),
        client.items([1145350, 1145360, 620]),
        client.query_discounted([1716], 5),
        client.appdetails(1145350),
    ]
    assert len(calls) == 4
    assert second == first


def test_items_fetches_only_uncached_ids(tmp_path):
    seen = []

    def handler(request):
        seen.append(json.loads(request.url.params["input_json"])["ids"])
        return httpx2.Response(200, json=fixture("getitems_apps.json"))

    client, _ = make(tmp_path, handler)
    client.items([1145350])
    client.items([1145350, 620])
    assert seen == [[{"appid": 1145350}], [{"appid": 620}]]


def test_included_cache_keyed_by_kind(tmp_path):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx2.Response(200, json=fixture("getitems_packages.json"))

    client, _ = make(tmp_path, handler)
    first = client.included([390036], [61368])
    second = client.included([390036], [61368])
    assert len(calls) == 1
    assert second == first


def test_getitems_skips_unsuccessful_rows(tmp_path):
    body = fixture("getitems_apps.json")
    body["response"]["store_items"].append({"id": 999, "success": 2})
    client, _ = make(tmp_path, json_handler(body))
    items = client.items([1145350, 999])
    assert list(items) == [1145350]


def test_getitems_missing_store_items_trips(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(200, json={"response": {}})

    client, _ = make(tmp_path, handler)
    with pytest.raises(SteamUnavailable):
        client.items([1145350])
    with pytest.raises(SteamUnavailable, match="temporarily disabled"):
        client.items([620])
    assert len(calls) == 1


def test_getitems_empty_store_items_is_fine(tmp_path):
    client, _ = make(tmp_path, json_handler({"response": {"store_items": []}}))
    assert client.items([1145350]) == {}


def test_query_missing_ids_with_nonzero_total_trips(tmp_path):
    body = fixture("query_discounted.json")
    del body["response"]["ids"]
    client, cache = make(tmp_path, json_handler(body))
    with pytest.raises(SteamUnavailable):
        client.query_discounted([1716], 5)
    with pytest.raises(SteamUnavailable, match="temporarily disabled"):
        client.query_discounted([1716], 5)
    assert cache.get("steam", "query", "us", "1716|5", 3600) is None


def test_query_zero_total_without_ids_is_empty(tmp_path):
    body = {"response": {"metadata": {"total_matching_records": 0}}}
    client, _ = make(tmp_path, json_handler(body))
    assert client.query_discounted([1716], 5) == []


def test_appdetails_success_false_raises_without_tripping(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        appid = request.url.params["appids"]
        if appid == "1":
            return httpx2.Response(200, json={"1": {"success": False}})
        return httpx2.Response(200, json=fixture("appdetails_1145350.json"))

    client, _ = make(tmp_path, handler)
    with pytest.raises(SteamUnavailable, match="no details"):
        client.appdetails(1)
    assert client.appdetails(1145350).name == "Hades II"
    assert len(calls) == 2


def test_search_tolerates_null_metascore(tmp_path):
    body = fixture("storesearch_hades.json")
    body["items"][0]["metascore"] = None
    client, _ = make(tmp_path, json_handler(body))
    assert client.search("hades")[0].metascore is None


def test_items_chunks_long_id_lists(tmp_path):
    calls = []

    def handler(request):
        payload = json.loads(request.url.params["input_json"])
        ids = [i["appid"] for i in payload["ids"]]
        calls.append(len(ids))
        rows = [{"id": a, "appid": a, "name": f"g{a}"} for a in ids]
        return httpx2.Response(200, json={"response": {"store_items": rows}})

    client = SteamClient(Cache(tmp_path / "c.sqlite3"), http=mock_http(handler))
    got = client.items(list(range(1, 251)))
    assert len(got) == 250
    assert calls == [100, 100, 50]
