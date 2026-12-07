import httpx
import pytest

from indialens.datagov import DataGovClient, MissingApiKey
from indialens.http import ApiError, RateLimited, TTLCache, get_json, make_client


def client_for(handler):
    return make_client("test", transport=httpx.MockTransport(handler))


def test_paginates_until_total():
    calls = []

    def handler(request):
        offset = int(request.url.params["offset"])
        calls.append(offset)
        records = [{"n": i} for i in range(offset, min(offset + 2, 5))]
        return httpx.Response(200, json={"total": 5, "records": records})

    dg = DataGovClient(client_for(handler), "k", page_size=2)
    assert [r["n"] for r in dg.iter_records("res")] == [0, 1, 2, 3, 4]
    assert calls == [0, 2, 4]


def test_sends_filters_and_key():
    seen = {}

    def handler(request):
        seen.update(request.url.params)
        return httpx.Response(200, json={"total": 0, "records": []})

    list(DataGovClient(client_for(handler), "secret").iter_records("res", {"state.keyword": "Kerala", "x": ""}))
    assert seen["api-key"] == "secret"
    assert seen["filters[state.keyword]"] == "Kerala"
    assert "filters[x]" not in seen  # empty filters are not sent


def test_missing_key_explains_how_to_get_one():
    with pytest.raises(MissingApiKey, match="data.gov.in"):
        list(DataGovClient(client_for(lambda r: None), None).iter_records("res"))


def test_retries_rate_limit_in_body_then_succeeds():
    """data.gov.in answers HTTP 200 with {"error": "Rate limit exceeded"}."""
    responses = iter([httpx.Response(200, json={"error": "Rate limit exceeded"}),
                      httpx.Response(429), httpx.Response(200, json={"ok": True})])
    sleeps = []
    data = get_json(client_for(lambda r: next(responses)), "https://x.test", sleep=sleeps.append)
    assert data == {"ok": True}
    assert sleeps == [1.5, 3.0]  # exponential backoff


def test_gives_up_after_retries():
    with pytest.raises(RateLimited):
        get_json(client_for(lambda r: httpx.Response(429)), "https://x.test", retries=2, sleep=lambda s: None)


def test_client_errors_are_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(403, text="forbidden")

    with pytest.raises(ApiError, match="403"):
        get_json(client_for(handler), "https://x.test", sleep=lambda s: None)
    assert len(calls) == 1


def test_ttl_cache_expires():
    now = [0.0]
    cache, calls = TTLCache(clock=lambda: now[0]), []
    factory = lambda: calls.append(1) or len(calls)  # noqa: E731
    assert cache.get_or_set("k", 10, factory) == 1
    assert cache.get_or_set("k", 10, factory) == 1   # cached
    now[0] = 11
    assert cache.get_or_set("k", 10, factory) == 2   # expired, refetched


def test_api_key_never_reaches_logs(make_app, caplog):
    """data.gov.in takes the key as a URL parameter; httpx logs URLs at INFO.
    Checked through the server factory, so it holds however the server is started."""
    import logging

    from indialens.server import create_server

    logging.getLogger("httpx").setLevel(logging.INFO)          # as the MCP SDK's logging setup may leave it
    app = make_app(lambda r: httpx.Response(200, json={"total": 0, "records": []}), api_key="SUPER-SECRET")
    create_server(app)
    with caplog.at_level(logging.INFO):
        list(app.mandi.datagov.iter_records("res"))
    assert "SUPER-SECRET" not in caplog.text
