"""End-to-end over the real MCP protocol, with an in-process client (no subprocess)."""

import pytest
from mcp import Client

from indialens.demo import seed_demo
from indialens.server import create_server

EXPECTED_TOOLS = {
    "search_commodity", "get_mandi_prices", "find_cheapest_markets", "compare_markets", "get_price_trend",
    "list_markets", "create_price_alert", "list_price_alerts", "delete_price_alert", "get_weather",
    "get_air_quality", "compare_air_quality", "get_gold_silver_rates", "estimate_jewellery_price",
    "get_metal_price_history", "lookup_pincode", "find_pincode", "distance_between_pincodes", "data_status",
}


@pytest.fixture
def server(make_app):
    app = make_app(api_key=None)
    seed_demo(app.store)
    return create_server(app)


@pytest.mark.anyio
async def test_lists_all_tools_with_descriptions(server):
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == EXPECTED_TOOLS
    assert all(t.description and len(t.description) > 40 for t in tools)
    read_only = {t.name for t in tools if t.annotations and t.annotations.read_only_hint}
    assert "get_mandi_prices" in read_only and "create_price_alert" not in read_only


@pytest.mark.anyio
async def test_call_tool_returns_structured_demo_data(server):
    async with Client(server) as client:
        result = await client.call_tool("get_mandi_prices", {"commodity": "thakkali", "state": "Kerala"})
    assert not result.is_error
    data = result.structured_content
    assert data["commodity"] == "Tomato"
    assert data["warning"].startswith("DEMO DATA")   # synthetic data is always labelled


@pytest.mark.anyio
async def test_errors_come_back_as_tool_errors(server):
    async with Client(server) as client:
        result = await client.call_tool("get_mandi_prices", {"commodity": "xyzzy"})
    assert result.is_error
    assert "search_commodity" in result.content[0].text   # the model is told how to recover


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_http_security_accepts_named_public_host_only():
    from indialens.server import http_security
    s = http_security(["https://abc.trycloudflare.com/", ""])
    assert s.enable_dns_rebinding_protection
    assert "abc.trycloudflare.com" in s.allowed_hosts and "localhost:*" in s.allowed_hosts
    assert "https://abc.trycloudflare.com" in s.allowed_origins
    assert not any("evil" in h for h in s.allowed_hosts)
