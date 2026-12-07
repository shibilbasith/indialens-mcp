"""IndiaLens MCP server: thin tool wrappers around the service classes.

Tool descriptions are written for the model: they say what the data is,
what it is NOT (mandi prices are wholesale, AQI is modelled), and which tool to
call next. Errors are raised as exceptions; the SDK turns them into tool errors
the model can read and recover from.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from . import __version__
from .air import AirService
from .config import Settings, load_settings
from .datagov import DataGovClient
from .geo import Geocoder
from .http import ApiError, TTLCache, make_client
from .mandi.service import MandiService
from .metals import MetalsService
from .notify import telegram_notifier
from .pincode import PincodeService
from .store import Store
from .weather import WeatherService

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
LOCAL_READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

INSTRUCTIONS = """IndiaLens answers everyday questions about India with free public data:
mandi (wholesale market) prices, weather, air quality, gold/silver rates and pincodes.
- Mandi prices are WHOLESALE (Agmarknet), per quintal; per-kg values are given. Say so when
  answering shopping questions: shop prices are higher.
- Commodity names can be in English, Hindi, Malayalam or Tamil ("thakkali", "pyaz").
- If a tool says nothing matched, use search_commodity or list_markets to find exact names.
- Responses flagged DEMO DATA are synthetic: tell the user they are not real prices.
- Gold rates are estimates from international spot + import duty, not a jeweller's board rate."""


F = TypeVar("F", bound=Callable[..., Any])


def anticipated(fn: F) -> F:
    """Turn failures we expect (bad input, nothing found, upstream API down) into ToolError,
    whose message the model sees and can act on. Anything else is a real crash: the SDK
    logs it and hides the details from the client."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (ValueError, ApiError) as exc:
            raise ToolError(str(exc)) from exc
    return wrapper  # type: ignore[return-value]


@dataclass
class App:
    settings: Settings
    store: Store
    mandi: MandiService
    weather: WeatherService
    air: AirService
    metals: MetalsService
    pincode: PincodeService


def quiet_http_logs() -> None:
    """httpx logs full request URLs at INFO, and data.gov.in puts the API key in the URL.
    Done here (not only in the CLI) so every way of starting the server is covered."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def http_security(public_hosts: list[str] | None = None) -> TransportSecuritySettings:
    """DNS-rebinding protection that also accepts the public hostname(s) of a tunnel or proxy.

    The SDK only trusts localhost by default, so behind ngrok/Cloudflare Tunnel/a reverse proxy
    every request fails with "421 Invalid Host header". Rather than switching the check off,
    each public host is added explicitly (with and without a port) along with its https origin.
    """
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    for raw in public_hosts or []:
        host = raw.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        if host:
            hosts += [host, f"{host}:*"]
            origins += [f"https://{host}", f"http://{host}"]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                     allowed_hosts=hosts, allowed_origins=origins)


def build_app(settings: Settings | None = None, transport: httpx.BaseTransport | None = None) -> App:
    quiet_http_logs()
    settings = settings or load_settings()
    store = Store(settings.db_path)
    client = make_client(settings.user_agent, transport=transport)
    cache = TTLCache()
    geocoder = Geocoder(client, store)
    datagov = DataGovClient(client, settings.data_gov_api_key, page_size=settings.page_size)
    notifier = telegram_notifier(client, settings.telegram_bot_token, settings.telegram_chat_id)
    return App(
        settings=settings,
        store=store,
        mandi=MandiService(store, datagov, settings.mandi_resource_id, geocoder, notifier),
        weather=WeatherService(client, geocoder, cache),
        air=AirService(client, geocoder, cache, datagov, settings.aqi_resource_id),
        metals=MetalsService(client, store, cache, settings.gold_import_duty_pct),
        pincode=PincodeService(client, geocoder, cache),
    )


def create_server(app: App) -> MCPServer:
    mcp = MCPServer(name="IndiaLens", title="IndiaLens: daily life in India", version=__version__,
                    instructions=INSTRUCTIONS)
    quiet_http_logs()  # in case the SDK reconfigured logging

    # ---- mandi prices ---------------------------------------------------------

    @mcp.tool(annotations=LOCAL_READ)
    @anticipated
    def search_commodity(query: str) -> dict[str, Any]:
        """Find the official Agmarknet commodity name for what the user said, in English, Hindi,
        Malayalam or Tamil (e.g. 'thakkali', 'pyaz', 'ladies finger'). Returns matches with how many
        markets report them, the latest date and varieties."""
        return app.mandi.search_commodity(query)

    @mcp.tool(annotations=READ)
    @anticipated
    def get_mandi_prices(commodity: str, state: str | None = None, district: str | None = None,
                         market: str | None = None, date: str | None = None,
                         include_suspect: bool = False, limit: int = 25) -> dict[str, Any]:
        """Wholesale mandi prices for a commodity on the latest available day (or `date`, YYYY-MM-DD),
        optionally filtered by state, district or market. Prices per quintal and per kg, cheapest
        first, plus a summary. Rows failing data-quality checks are hidden unless include_suspect."""
        return app.mandi.get_prices(commodity, state, district, market, date, include_suspect, limit)

    @mcp.tool(annotations=READ)
    @anticipated
    def find_cheapest_markets(commodity: str, state: str | None = None, near: str | None = None,
                              radius_km: float = 50, limit: int = 10) -> dict[str, Any]:
        """Cheapest mandis for a commodity using each market's latest report. Use `near` (a town or
        district) with radius_km for 'near me' questions; distances are straight-line.
        Example: commodity='tomato', state='Kerala', near='Kochi'."""
        return app.mandi.find_cheapest_markets(commodity, state, near, radius_km, limit)

    @mcp.tool(annotations=READ)
    @anticipated
    def compare_markets(commodity: str, markets: list[str], state: str | None = None) -> dict[str, Any]:
        """Compare one commodity's latest price across named markets (or districts), side by side,
        with the price gap between the cheapest and the costliest."""
        return app.mandi.compare_markets(commodity, markets, state)

    @mcp.tool(annotations=LOCAL_READ)
    @anticipated
    def get_price_trend(commodity: str, state: str | None = None, district: str | None = None,
                        market: str | None = None, days: int = 30) -> dict[str, Any]:
        """Price history for a commodity: daily median price per kg over the last `days`, % change,
        period low/high/average, and whether today's price is unusual. History grows as IndiaLens
        ingests each day's data."""
        return app.mandi.price_trend(commodity, state, district, market, days)

    @mcp.tool(annotations=LOCAL_READ)
    @anticipated
    def list_markets(state: str, district: str | None = None, commodity: str | None = None) -> dict[str, Any]:
        """List mandis in a state (optionally one district, or only those reporting a commodity),
        with their latest report date. Use it to get exact market names."""
        return app.mandi.list_markets(state, district, commodity)

    @mcp.tool(annotations=WRITE)
    @anticipated
    def create_price_alert(commodity: str, direction: str, threshold_rs_per_kg: float,
                           state: str | None = None, district: str | None = None) -> dict[str, Any]:
        """Create a mandi price alert: direction 'below' or 'above' a threshold in Rs per kg,
        optionally limited to a state/district. Checked after each data ingestion; sends a Telegram
        message if the server owner configured a bot."""
        return app.mandi.create_alert(commodity, direction, threshold_rs_per_kg, state, district)

    @mcp.tool(annotations=LOCAL_READ)
    @anticipated
    def list_price_alerts() -> list[dict[str, Any]]:
        """List active mandi price alerts, including when each last fired and at what price."""
        return app.mandi.list_alerts()

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    @anticipated
    def delete_price_alert(alert_id: int) -> dict[str, Any]:
        """Deactivate (stop) a mandi price alert by its id. Use list_price_alerts to find the id."""
        return {"alert_id": alert_id, "deleted": app.mandi.delete_alert(alert_id)}

    # ---- weather & air ----------------------------------------------------------

    @mcp.tool(annotations=READ)
    @anticipated
    def get_weather(place: str, state: str | None = None, days: int = 3) -> dict[str, Any]:
        """Current weather and a 1-7 day forecast for an Indian place: temperature, feels-like,
        rain amount and chance, UV index, sunrise/sunset. Pass `state` to disambiguate names."""
        return app.weather.forecast(place, state, days)

    @mcp.tool(annotations=READ)
    @anticipated
    def get_air_quality(place: str, state: str | None = None) -> dict[str, Any]:
        """Air quality for an Indian place: India National AQI (computed from 24-hour PM2.5/PM10),
        category and health advice, plus readings from CPCB monitoring stations within 25 km when
        available. The AQI is modelled and indicative; station readings are measured."""
        return app.air.air_quality(place, state)

    @mcp.tool(annotations=READ)
    @anticipated
    def compare_air_quality(places: list[str], state: str | None = None) -> dict[str, Any]:
        """Compare India National AQI across up to 10 places, cleanest first."""
        return app.air.compare(places, state)

    # ---- gold & silver ----------------------------------------------------------

    @mcp.tool(annotations=READ)
    @anticipated
    def get_gold_silver_rates() -> dict[str, Any]:
        """Today's estimated gold rates in India for 24K/22K/18K/14K (per gram, per 8 g pavan,
        per 10 g) and silver (per gram, per kg), before GST and making charges."""
        return app.metals.rates()

    @mcp.tool(annotations=READ)
    @anticipated
    def estimate_jewellery_price(weight_g: float, karat: int = 22, making_charge_pct: float | None = None,
                                 making_charge_per_gram: float | None = None,
                                 board_rate_per_gram: float | None = None) -> dict[str, Any]:
        """Estimate a gold jewellery bill: gold value + making charges + 3% GST. Give the jeweller's
        board rate per gram for the chosen karat if the user knows it, otherwise IndiaLens estimates
        it. Making charge: a percent or Rs per gram (defaults to an assumed 10%)."""
        return app.metals.estimate_jewellery(weight_g, karat, making_charge_pct, making_charge_per_gram,
                                             board_rate_per_gram)

    @mcp.tool(annotations=LOCAL_READ)
    @anticipated
    def get_metal_price_history(metal: str = "gold", days: int = 30) -> dict[str, Any]:
        """How the India gold or silver estimate has moved over recent days, from IndiaLens's
        stored daily snapshots."""
        return app.metals.history(metal, days)

    # ---- pincodes ----------------------------------------------------------------

    @mcp.tool(annotations=READ)
    @anticipated
    def lookup_pincode(pincode: str) -> dict[str, Any]:
        """Post offices, district and state for a 6-digit Indian pincode."""
        return app.pincode.lookup(pincode)

    @mcp.tool(annotations=READ)
    @anticipated
    def find_pincode(place: str) -> dict[str, Any]:
        """Find pincodes by post office or locality name (e.g. 'Kakkanad')."""
        return app.pincode.search(place)

    @mcp.tool(annotations=READ)
    @anticipated
    def distance_between_pincodes(pincode_a: str, pincode_b: str) -> dict[str, Any]:
        """Approximate distance between two pincodes: straight-line km and a rough road estimate."""
        return app.pincode.distance(pincode_a, pincode_b)

    # ---- housekeeping --------------------------------------------------------------

    @mcp.tool(annotations=LOCAL_READ)
    @anticipated
    def data_status() -> dict[str, Any]:
        """How fresh IndiaLens's stored data is: price rows, date range, markets, recent ingestion
        runs, and whether the live data.gov.in API key is configured."""
        return app.mandi.status()

    return mcp
