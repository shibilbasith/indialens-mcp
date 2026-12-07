"""Air quality: India's National AQI computed from PM2.5/PM10, plus CPCB station readings.

Two sources, clearly labelled:
- "modelled": Open-Meteo / CAMS PM2.5 and PM10 for any place (free, no key). We
  average the last 24 hours and apply CPCB's National AQI breakpoints ourselves.
- "measured": CPCB real-time station data via data.gov.in (same free key as
  mandi prices), for stations within 25 km. CPCB publishes these unvalidated.
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Any

import httpx

from .datagov import DataGovClient
from .geo import Geocoder, haversine_km
from .http import TTLCache, get_json

AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
STATION_RADIUS_KM = 25

# CPCB National AQI breakpoints (24-hour average, ug/m3) -> AQI, as continuous segments.
# Above the top band CPCB says only "Severe (401-500)"; we extend linearly and cap at 500.
BREAKPOINTS = {
    "pm2_5": [(0, 0), (30, 50), (60, 100), (90, 200), (120, 300), (250, 400), (380, 500)],
    "pm10": [(0, 0), (50, 50), (100, 100), (250, 200), (350, 300), (430, 400), (510, 500)],
}
CATEGORIES = [
    (50, "Good", "Minimal impact."),
    (100, "Satisfactory", "Minor breathing discomfort for sensitive people."),
    (200, "Moderate", "Breathing discomfort for people with lung or heart disease, children and older adults."),
    (300, "Poor", "Breathing discomfort for most people on prolonged exposure."),
    (400, "Very Poor", "Respiratory illness on prolonged exposure; avoid outdoor exertion."),
    (500, "Severe", "Affects healthy people; serious impact on those with existing disease. Stay indoors."),
]


def sub_index(pollutant: str, concentration: float) -> int:
    points = BREAKPOINTS[pollutant]
    for (c_lo, i_lo), (c_hi, i_hi) in zip(points, points[1:]):
        if concentration <= c_hi:
            return round(i_lo + (concentration - c_lo) * (i_hi - i_lo) / (c_hi - c_lo))
    return 500


def category(aqi: int) -> tuple[str, str]:
    for upper, name, advice in CATEGORIES:
        if aqi <= upper:
            return name, advice
    return CATEGORIES[-1][1], CATEGORIES[-1][2]


class AirService:
    def __init__(self, client: httpx.Client, geocoder: Geocoder, cache: TTLCache,
                 datagov: DataGovClient | None, aqi_resource_id: str) -> None:
        self.client = client
        self.geocoder = geocoder
        self.cache = cache
        self.datagov = datagov
        self.aqi_resource_id = aqi_resource_id

    def _modelled(self, lat: float, lon: float) -> dict[str, Any]:
        key = ("aq", round(lat, 2), round(lon, 2))
        data = self.cache.get_or_set(key, 900, lambda: get_json(self.client, AQ_URL, {
            "latitude": lat, "longitude": lon, "timezone": "Asia/Kolkata",
            "hourly": "pm2_5,pm10", "past_days": 1, "forecast_days": 1,
        }))
        hourly = data.get("hourly", {})
        now = datetime.utcnow() + timedelta(hours=5, minutes=30)  # IST, matching the timezone we asked for
        window_start = now - timedelta(hours=24)
        pm25, pm10 = [], []
        for t, a, b in zip(hourly.get("time", []), hourly.get("pm2_5", []), hourly.get("pm10", [])):
            ts = datetime.fromisoformat(t)
            if window_start < ts <= now:
                if a is not None:
                    pm25.append(a)
                if b is not None:
                    pm10.append(b)
        if not pm25 and not pm10:
            raise ValueError("no recent air-quality data for this location")
        result: dict[str, Any] = {"pm2_5_24h_avg": None, "pm10_24h_avg": None}
        indices = {}
        if pm25:
            result["pm2_5_24h_avg"] = round(statistics.fmean(pm25), 1)
            indices["PM2.5"] = sub_index("pm2_5", result["pm2_5_24h_avg"])
        if pm10:
            result["pm10_24h_avg"] = round(statistics.fmean(pm10), 1)
            indices["PM10"] = sub_index("pm10", result["pm10_24h_avg"])
        aqi = max(indices.values())
        name, advice = category(aqi)
        result.update({
            "aqi": aqi, "category": name, "health_advice": advice,
            "main_pollutant": max(indices, key=indices.get), "units": "ug/m3",
        })
        return result

    def _stations(self) -> list[dict[str, Any]]:
        def load() -> list[dict[str, Any]]:
            assert self.datagov is not None
            stations: dict[str, dict[str, Any]] = {}
            for r in self.datagov.iter_records(self.aqi_resource_id):
                r = {k.lower(): v for k, v in r.items()}
                try:
                    lat, lon = float(r["latitude"]), float(r["longitude"])
                except (KeyError, TypeError, ValueError):
                    continue
                st = stations.setdefault(r.get("station", ""), {
                    "station": r.get("station"), "city": r.get("city"), "state": r.get("state"),
                    "last_update": r.get("last_update"), "lat": lat, "lon": lon, "pollutants": {},
                })
                value = r.get("avg_value", r.get("pollutant_avg"))
                if value not in (None, "", "NA"):
                    st["pollutants"][r.get("pollutant_id")] = value
            return list(stations.values())
        return self.cache.get_or_set(("cpcb-stations",), 1800, load)

    def air_quality(self, place: str, state: str | None = None) -> dict[str, Any]:
        loc = self.geocoder.geocode(place, state)
        if loc is None:
            raise ValueError(f"Could not find the place '{place}'.")
        out: dict[str, Any] = {
            "place": {"name": loc["name"], "district": loc["district"], "state": loc["state"]},
            "modelled": {**self._modelled(loc["lat"], loc["lon"]),
                         "source": "Open-Meteo / Copernicus CAMS model; India National AQI computed by IndiaLens "
                                   "from 24h PM averages (indicative, not an official CPCB figure)"},
        }
        if self.datagov and self.datagov.api_key:
            try:
                near = []
                for s in self._stations():
                    d = haversine_km(loc["lat"], loc["lon"], s["lat"], s["lon"])
                    if d <= STATION_RADIUS_KM:
                        near.append({**{k: v for k, v in s.items() if k not in ("lat", "lon")},
                                     "distance_km": round(d, 1)})
                near.sort(key=lambda s: s["distance_km"])
                out["measured"] = {
                    "stations": near[:5],
                    "source": "CPCB real-time feed via data.gov.in; pollutant values as published, unvalidated",
                } if near else {"note": f"no CPCB monitoring station within {STATION_RADIUS_KM} km"}
            except Exception as exc:
                out["measured"] = {"note": f"CPCB feed unavailable right now: {exc}"}
        else:
            out["measured"] = {"note": "set DATA_GOV_IN_API_KEY to add CPCB station readings"}
        return out

    def compare(self, places: list[str], state: str | None = None) -> dict[str, Any]:
        rows, errors = [], {}
        for p in places[:10]:
            loc = self.geocoder.geocode(p, state)
            if loc is None:
                errors[p] = "place not found"
                continue
            try:
                m = self._modelled(loc["lat"], loc["lon"])
                rows.append({"place": loc["name"], "state": loc["state"], "aqi": m["aqi"],
                             "category": m["category"], "pm2_5_24h_avg": m["pm2_5_24h_avg"],
                             "pm10_24h_avg": m["pm10_24h_avg"]})
            except Exception as exc:
                errors[p] = str(exc)
        rows.sort(key=lambda r: r["aqi"])
        out: dict[str, Any] = {"cleanest_first": rows,
                               "method": "India National AQI from 24h-average PM2.5/PM10 (Open-Meteo/CAMS model)"}
        if errors:
            out["errors"] = errors
        return out
