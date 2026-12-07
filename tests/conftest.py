from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from indialens.config import Settings
from indialens.server import App, build_app


def make_settings(tmp_path: Path, api_key: str | None = "test-key") -> Settings:
    return Settings(
        data_gov_api_key=api_key, mandi_resource_id="mandi-res", aqi_resource_id="aqi-res",
        db_path=tmp_path / "test.db", page_size=2, user_agent="indialens-tests",
        gold_import_duty_pct=6.0, telegram_bot_token=None, telegram_chat_id=None,
    )


Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def make_app(tmp_path: Path) -> Callable[..., App]:
    """Build the real app wired to a fake network (httpx.MockTransport)."""
    def _make(handler: Handler | None = None, api_key: str | None = "test-key") -> App:
        def default(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"unexpected network call: {request.url}")
        return build_app(make_settings(tmp_path, api_key), transport=httpx.MockTransport(handler or default))
    return _make


def mandi_row(market: str, modal: float, day: str = "07/12/2026", commodity: str = "Tomato",
              state: str = "Kerala", district: str | None = None) -> dict:
    """A raw record shaped like the data.gov.in mandi API response."""
    return {"state": state, "district": district or market, "market": market, "commodity": commodity,
            "variety": "Local", "grade": "FAQ", "arrival_date": day,
            "min_price": str(modal * 0.9), "max_price": str(modal * 1.1), "modal_price": str(modal)}
