"""Shared HTTP helpers: retries with exponential backoff, and a small TTL cache.

Every module goes through `get_json`, so retry and rate-limit behaviour is the
same everywhere and is tested in one place.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable
from typing import Any

import httpx

RETRY_STATUS = {429, 500, 502, 503, 504}


class ApiError(RuntimeError):
    """An upstream API failed in a way retrying will not fix."""


class RateLimited(ApiError):
    """The upstream API kept rate-limiting us after all retries."""


def make_client(user_agent: str, timeout: float = 20.0, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": user_agent, "Accept": "application/json"},
        timeout=timeout,
        follow_redirects=True,
        transport=transport,
    )


def get_json(
    client: httpx.Client,
    url: str,
    params: dict[str, Any] | None = None,
    *,
    retries: int = 3,
    backoff: float = 1.5,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float | None = None,
) -> Any:
    """GET a JSON document, retrying on 429/5xx, network errors and data.gov.in's in-body errors."""
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        if attempt:
            sleep(backoff * (2 ** (attempt - 1)))  # 1.5s, 3s, 6s ...
        try:
            resp = client.get(url, params=params, **({"timeout": timeout} if timeout else {}))
        except httpx.TransportError as exc:  # DNS failure, timeout, connection reset
            last_error = ApiError(f"network error calling {url}: {exc}")
            continue

        if resp.status_code in RETRY_STATUS:
            last_error = (RateLimited if resp.status_code == 429 else ApiError)(
                f"{url} returned HTTP {resp.status_code}"
            )
            continue
        if resp.status_code >= 400:
            raise ApiError(f"{url} returned HTTP {resp.status_code}: {resp.text[:200]}")

        try:
            data = resp.json()
        except ValueError as exc:
            raise ApiError(f"{url} did not return JSON") from exc

        # data.gov.in can answer HTTP 200 with {"error": "..."} in the body.
        if isinstance(data, dict) and data.get("error"):
            message = str(data["error"])
            if "rate limit" in message.lower():
                last_error = RateLimited(f"{url}: {message}")
                continue
            raise ApiError(f"{url}: {message}")
        return data

    assert last_error is not None
    raise last_error


class TTLCache:
    """Thread-safe in-memory cache. Keeps us well inside free-tier limits.

    MCP clients often call the same tool several times in one conversation;
    weather or gold prices do not change every few seconds.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._data: dict[Hashable, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def get_or_set(self, key: Hashable, ttl_seconds: float, factory: Callable[[], Any]) -> Any:
        now = self._clock()
        with self._lock:
            hit = self._data.get(key)
            if hit and hit[0] > now:
                return hit[1]
        value = factory()  # outside the lock: network calls must not block other keys
        with self._lock:
            self._data[key] = (now + ttl_seconds, value)
        return value
