"""Weather from Open-Meteo (free, no key, uses national weather-service models)."""

from __future__ import annotations

from typing import Any

import httpx

from .geo import Geocoder
from .http import TTLCache, get_json

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# WMO weather interpretation codes -> words.
WMO = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "heavy freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow",
    77: "snow grains", 80: "light showers", 81: "showers", 82: "violent showers", 85: "snow showers",
    86: "heavy snow showers", 95: "thunderstorm", 96: "thunderstorm with hail", 99: "severe thunderstorm with hail",
}


class WeatherService:
    def __init__(self, client: httpx.Client, geocoder: Geocoder, cache: TTLCache) -> None:
        self.client = client
        self.geocoder = geocoder
        self.cache = cache

    def forecast(self, place: str, state: str | None = None, days: int = 3) -> dict[str, Any]:
        loc = self.geocoder.geocode(place, state)
        if loc is None:
            raise ValueError(f"Could not find the place '{place}'. Try a town or district name.")
        days = max(1, min(days, 7))
        key = ("weather", round(loc["lat"], 2), round(loc["lon"], 2), days)
        data = self.cache.get_or_set(key, 600, lambda: get_json(self.client, FORECAST_URL, {
            "latitude": loc["lat"], "longitude": loc["lon"], "timezone": "Asia/Kolkata", "forecast_days": days,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,"
                       "wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                     "precipitation_probability_max,uv_index_max,sunrise,sunset",
        }))
        cur, daily = data.get("current", {}), data.get("daily", {})
        out_days = []
        for i, day in enumerate(daily.get("time", [])):
            def pick(field: str) -> Any:
                values = daily.get(field) or []
                return values[i] if i < len(values) else None
            out_days.append({
                "date": day, "conditions": WMO.get(pick("weather_code"), "unknown"),
                "max_c": pick("temperature_2m_max"), "min_c": pick("temperature_2m_min"),
                "rain_mm": pick("precipitation_sum"), "rain_chance_pct": pick("precipitation_probability_max"),
                "uv_index_max": pick("uv_index_max"),
                "sunrise": (pick("sunrise") or "")[-5:], "sunset": (pick("sunset") or "")[-5:],
            })
        return {
            "place": {"name": loc["name"], "district": loc["district"], "state": loc["state"]},
            "now": {
                "time": cur.get("time"), "conditions": WMO.get(cur.get("weather_code"), "unknown"),
                "temperature_c": cur.get("temperature_2m"), "feels_like_c": cur.get("apparent_temperature"),
                "humidity_pct": cur.get("relative_humidity_2m"), "rain_mm": cur.get("precipitation"),
                "wind_kmh": cur.get("wind_speed_10m"),
            },
            "daily": out_days,
            "source": "Open-Meteo (open-meteo.com), CC BY 4.0; model forecast, not an IMD warning",
        }
