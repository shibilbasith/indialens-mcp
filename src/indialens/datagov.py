"""Client for the data.gov.in Open Government Data API (free key from data.gov.in).

Used by two modules: mandi prices and CPCB air quality.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import httpx

from .http import ApiError, get_json

BASE_URL = "https://api.data.gov.in/resource/{resource_id}"
# data.gov.in often takes 30-60 s per page under load (seen in testing), so allow much longer
# than the default 20 s used for the other APIs.
REQUEST_TIMEOUT_S = 120.0


class MissingApiKey(ApiError):
    pass


class DataGovClient:
    def __init__(
        self,
        client: httpx.Client,
        api_key: str | None,
        *,
        page_size: int = 1000,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.client = client
        self.api_key = api_key
        self.page_size = page_size
        self._sleep_kw = {"sleep": sleep} if sleep else {}

    def iter_records(
        self,
        resource_id: str,
        filters: dict[str, str] | None = None,
        max_records: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield raw records page by page (offset pagination) until the API runs out."""
        if not self.api_key:
            raise MissingApiKey(
                "DATA_GOV_IN_API_KEY is not set. Get a free key at https://data.gov.in (My Account -> API key)."
            )
        offset, seen = 0, 0
        while True:
            params: dict[str, Any] = {
                "api-key": self.api_key, "format": "json", "limit": self.page_size, "offset": offset,
            }
            for field, value in (filters or {}).items():
                if value:
                    params[f"filters[{field}]"] = value
            page = get_json(self.client, BASE_URL.format(resource_id=resource_id), params,
                            timeout=REQUEST_TIMEOUT_S, **self._sleep_kw)
            records = page.get("records") or []
            for record in records:
                yield record
                seen += 1
                if max_records is not None and seen >= max_records:
                    return
            total = _as_int(page.get("total"))
            offset += len(records)
            if not records or len(records) < self.page_size or (total is not None and offset >= total):
                return


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
