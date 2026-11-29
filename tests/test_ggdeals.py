import json
from pathlib import Path

import httpx2
import pytest
from conftest import mock_http

from ggdeals_mcp_lobster.cache import Cache
from ggdeals_mcp_lobster.errors import ToolError
from ggdeals_mcp_lobster.ggdeals import GGDealsClient
from ggdeals_mcp_lobster.quota import QuotaLedger

FIXTURES = Path(__file__).parent / "fixtures" / "ggdeals"
KEY = "FAKEKEY"
HEADERS = {
    "x-ratelimit-limit": "100",
    "x-ratelimit-remaining": "90",
    "x-ratelimit-reset": "1795000000",
}


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make(tmp_path, handler):
    cache = Cache(tmp_path / "cache.sqlite3")
    quota = QuotaLedger(tmp_path / "cache.sqlite3")
    client = GGDealsClient(KEY, cache, quota, http=mock_http(handler))
    return client, cache, quota


def ok(body, status=200):
    return httpx2.Response(status, json=body, headers=HEADERS)


def null_data(request):
    ids = request.url.params["ids"].split(",")
    return ok({"success": True, "data": {i: None for i in ids}})


def test_sends_region_us_and_key(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return ok(fixture("prices_by_app.json"))

    client, _, _ = make(tmp_path, handler)
    result = client.prices("app", [1, 1001, 1002])
    req = seen[0]
    assert req.url.path == "/v1/prices/by-steam-app-id/"
    assert req.url.params["region"] == "us"
    assert req.url.params["key"] == KEY
    assert req.url.params["ids"] == "1,1001,1002"
    assert req.headers["user-agent"].startswith("ggdeals-mcp-lobster/")
    assert result.items["1"] is None
    assert result.items["1001"].title == "Example Quest"
    assert result.meta.records_spent == 3
    assert result.meta.region == "us"


def test_slug_uses_slugs_param(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return ok({"success": True, "data": {"a-game": None}})

    client, _, _ = make(tmp_path, handler)
    client.bundles("slug", ["a-game"])
    assert seen[0].url.path == "/v1/bundles/by-slug/"
    assert seen[0].url.params["slugs"] == "a-game"


def test_dedupes_and_uses_cache(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return ok(fixture("prices_by_app.json"))

    client, _, _ = make(tmp_path, handler)
    first = client.prices("app", [1, "1001", 1001, 1002])
    assert first.meta.records_spent == 3
    second = client.prices("app", [1, 1001, 1002])
    assert len(calls) == 1
    assert second.meta.records_from_cache == 3
    assert second.meta.records_spent == 0


def test_batches_over_100(tmp_path, monkeypatch):
    sizes = []

    def handler(request):
        sizes.append(len(request.url.params["ids"].split(",")))
        return null_data(request)

    client, _, quota = make(tmp_path, handler)
    calls = []

    def reserve(n):
        calls.append(n)
        return n

    monkeypatch.setattr(quota, "reserve", reserve)
    result = client.prices("app", list(range(1, 151)))
    assert calls == [100, 50]
    assert sizes == [100, 50]
    assert result.unfetched == []
    assert not result.meta.quota_limited


def test_partial_result_when_quota_short(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return null_data(request)

    client, _, quota = make(tmp_path, handler)
    quota.record(95)
    result = client.prices("app", list(range(1, 11)))
    assert len(seen) == 1
    assert len(seen[0].url.params["ids"].split(",")) == 5
    assert result.unfetched == ["6", "7", "8", "9", "10"]
    assert result.meta.quota_limited
    assert result.meta.records_spent == 5


def test_no_request_when_quota_empty(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return null_data(request)

    client, _, quota = make(tmp_path, handler)
    quota.record(100)
    result = client.prices("app", [1, 2])
    assert seen == []
    assert result.unfetched == ["1", "2"]


def test_429_raises_rate_limited_with_reset(tmp_path):
    def handler(request):
        return httpx2.Response(429, json=fixture("error_429.json"), headers=HEADERS)

    client, _, _ = make(tmp_path, handler)
    with pytest.raises(ToolError) as exc:
        client.prices("app", [1])
    assert exc.value.code == "RATE_LIMITED"
    assert exc.value.reset_at is not None
    assert exc.value.reset_at.startswith("2026-")


@pytest.mark.parametrize("status", [401, 403])
def test_auth_errors(tmp_path, status):
    client, _, _ = make(tmp_path, lambda r: httpx2.Response(status, json={}))
    with pytest.raises(ToolError) as exc:
        client.prices("app", [1])
    assert exc.value.code == "AUTH_ERROR"


def test_other_status_is_upstream_error(tmp_path):
    client, _, _ = make(tmp_path, lambda r: httpx2.Response(500, text="boom"))
    with pytest.raises(ToolError) as exc:
        client.prices("app", [1])
    assert exc.value.code == "UPSTREAM_ERROR"


def test_transport_error_message_is_redacted(tmp_path):
    def handler(request):
        raise httpx2.ConnectError(f"failed for {request.url}", request=request)

    client, _, _ = make(tmp_path, handler)
    with pytest.raises(ToolError) as exc:
        client.prices("app", [1])
    assert exc.value.code == "UPSTREAM_ERROR"
    assert "FAKEKEY" not in str(exc.value.message)
    assert exc.value.__cause__ is None
    assert exc.value.__context__ is None


def test_null_item_cached_and_counted(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return ok({"success": True, "data": {"1": None}})

    client, _, _ = make(tmp_path, handler)
    first = client.prices("app", [1])
    assert first.items == {"1": None}
    assert first.meta.records_spent == 1
    second = client.prices("app", [1])
    assert second.items == {"1": None}
    assert second.meta.records_from_cache == 1
    assert len(calls) == 1


def page_handler(seen):
    def handler(request):
        seen.append(request)
        if request.url.params.get("offset") == "2":
            return ok(fixture("active_page2.json"))
        return ok(fixture("active_page1.json"))

    return handler


def test_active_page_hides_next_url(tmp_path):
    client, _, _ = make(tmp_path, page_handler([]))
    page, meta = client.active_page()
    assert page.next_token
    assert page.previous_token is None
    assert page.total_count == 3
    assert [b.title for b in page.bundles] == ["Active One", "Active Two"]
    assert "FAKEKEY" not in repr(page)
    assert "cursor" not in repr(page)
    assert meta.records_spent == 1


def test_active_token_roundtrip_fetches_next_url(tmp_path):
    seen = []
    client, _, _ = make(tmp_path, page_handler(seen))
    page, _ = client.active_page()
    page2, _ = client.active_page(page.next_token)
    assert seen[1].url.params["cursor"] == "abc123"
    assert seen[1].url.params["offset"] == "2"
    assert seen[1].url.params["region"] == "us"
    assert seen[1].url.params["key"] == KEY
    assert page2.next_token is None
    assert page2.previous_token
    assert [b.title for b in page2.bundles] == ["Active Three"]


def test_unknown_token_not_found(tmp_path):
    client, _, _ = make(tmp_path, page_handler([]))
    with pytest.raises(ToolError) as exc:
        client.active_page("deadbeefdeadbeef")
    assert exc.value.code == "NOT_FOUND"
    assert "expired" in exc.value.message


def test_all_active_follows_pages(tmp_path):
    client, _, _ = make(tmp_path, page_handler([]))
    bundles, meta = client.all_active()
    assert [b.title for b in bundles] == ["Active One", "Active Two", "Active Three"]
    assert meta.records_spent == 2


def test_active_page_cached_second_call(tmp_path):
    seen = []
    client, _, _ = make(tmp_path, page_handler(seen))
    client.active_page()
    page, meta = client.active_page()
    assert len(seen) == 1
    assert meta.records_from_cache == 1
    assert page.next_token


def test_active_page_no_quota_does_not_send(tmp_path):
    seen = []
    client, _, quota = make(tmp_path, page_handler(seen))
    quota.record(100)
    with pytest.raises(ToolError) as exc:
        client.active_page()
    assert exc.value.code == "QUOTA_INSUFFICIENT"
    assert seen == []


def test_cache_file_never_contains_key(tmp_path):
    pages = page_handler([])

    def handler(request):
        if "/prices/" in request.url.path:
            return ok(fixture("prices_by_app.json"))
        return pages(request)

    client, _, _ = make(tmp_path, handler)
    page, _ = client.active_page()
    client.active_page(page.next_token)
    client.prices("app", [1, 1001])
    blobs = b""
    for path in tmp_path.glob("cache.sqlite3*"):
        blobs += path.read_bytes()
    assert blobs
    assert b"FAKEKEY" not in blobs


def test_short_grant_on_second_batch(tmp_path, monkeypatch):
    sizes = []

    def handler(request):
        sizes.append(len(request.url.params["ids"].split(",")))
        return null_data(request)

    client, _, quota = make(tmp_path, handler)
    grants = iter([100, 20])
    monkeypatch.setattr(quota, "reserve", lambda n: next(grants))
    result = client.prices("app", list(range(1, 151)))
    assert sizes == [100, 20]
    assert result.unfetched == [str(i) for i in range(121, 151)]
    assert result.meta.quota_limited
    assert result.meta.records_spent == 120


def test_cache_keyed_by_id_type(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        title = "App Game" if "app-id" in request.url.path else "Sub Pack"
        game = {
            "title": title,
            "url": "https://gg.deals/game/x/",
            "prices": {"currency": "USD"},
        }
        return ok({"success": True, "data": {"7877": game}})

    client, _, _ = make(tmp_path, handler)
    a = client.prices("app", [7877])
    s = client.prices("sub", [7877])
    assert len(calls) == 2
    assert a.items["7877"].title == "App Game"
    assert s.items["7877"].title == "Sub Pack"


def test_absent_id_cached_as_none(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return ok({"success": True, "data": {}})

    client, _, _ = make(tmp_path, handler)
    first = client.prices("app", [5])
    assert first.items == {"5": None}
    second = client.prices("app", [5])
    assert second.items == {"5": None}
    assert second.meta.records_from_cache == 1
    assert len(calls) == 1


def test_next_url_without_cursor_gives_no_token(tmp_path):
    body = fixture("active_page1.json")
    body["data"]["next"] = (
        "https://api.gg.deals/v1/bundles/active/?key=FAKEKEY&offset=2"
    )
    client, _, _ = make(tmp_path, lambda r: ok(body))
    page, _ = client.active_page()
    assert page.next_token is None


def test_validation_error_has_no_context(tmp_path):
    client, _, _ = make(
        tmp_path, lambda r: ok({"success": True, "data": {"1": {"title": 5}}})
    )
    with pytest.raises(ToolError) as exc:
        client.prices("app", [1])
    assert exc.value.__context__ is None
    assert exc.value.__cause__ is None
