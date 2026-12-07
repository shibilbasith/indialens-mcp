"""Place-name geocoding (Open-Meteo, free, no key) and distance maths."""

from __future__ import annotations

import difflib
import math
import re
from typing import Any

import httpx

from .http import get_json
from .store import Store

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"

# Words in Agmarknet market names that are not part of the place name.
_MARKET_NOISE = re.compile(r"\b(apmc|a\.p\.m\.c|market|yard|mandi|sub|main|vfpck|uzhavar sandhai|rythu bazar)\b", re.I)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line ("as the crow flies") distance between two points on Earth."""
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def clean_place_name(name: str) -> str:
    name = re.sub(r"\(.*?\)", " ", name)  # "Kollam(Uzhavar Sandhai)" -> "Kollam"
    name = _MARKET_NOISE.sub(" ", name)
    return re.sub(r"\s+", " ", name).strip(" ,-")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z]", "", re.sub(r"\(.*?\)", "", text.lower()).replace("district", ""))


def _same_state(state: str, admin1: str) -> bool:
    """'Keralam' (Agmarknet) is the same state as 'Kerala' (geocoder)."""
    from .mandi.normalize import state_candidates
    got = _norm(admin1)
    return bool(got) and any(_norm(c) and (_norm(c) in got or got in _norm(c)) for c in state_candidates(state))


def _same_district(district: str, result: dict[str, Any]) -> bool:
    """Loose match: 'Kozhikode(Calicut)' ~ 'Kozhikode'; 'Palakad' ~ 'Palakkad'; 'Ernakulam' ~
    'Ernakulam District'. The place may itself be the district HQ."""
    want = _norm(district)
    if not want:
        return False
    for key in ("admin2", "admin3", "name"):
        got = _norm(result.get(key) or "")
        if got and (want in got or got in want or difflib.SequenceMatcher(None, want, got).ratio() >= 0.8):
            return True
    return False


class Geocoder:
    def __init__(self, client: httpx.Client, store: Store) -> None:
        self.client = client
        self.store = store

    def geocode(self, name: str, state: str | None = None, district: str | None = None) -> dict[str, Any] | None:
        """Return {name, lat, lon, district, state} for an Indian place, or None.

        Place names repeat across India, so results are restricted to the given
        state, and to the given district when one is known (e.g. "Calicut" also
        matches Calicut University, which is in Malappuram district).
        """
        query = clean_place_name(name)
        if not query:
            return None
        key = f"{query.lower()}|{(state or '').lower()}|{(district or '').lower()}"
        cached = self.store.get_place(key)
        if cached is not None:
            return cached if cached["lat"] is not None else None

        data = get_json(
            self.client, GEOCODE_URL,
            {"name": query, "count": 10, "countryCode": "IN", "language": "en", "format": "json"},
        )
        results = data.get("results") or []
        if state:
            results = [r for r in results if _same_state(state, r.get("admin1") or "")]
        if district:
            results = [r for r in results if _same_district(district, r)]
        best = None
        if results:
            r = results[0]
            best = {
                "name": r.get("name"), "lat": r.get("latitude"), "lon": r.get("longitude"),
                "district": r.get("admin2"), "state": r.get("admin1"),
            }
        self.store.put_place(key, best)
        return best

    def locate_markets(self, limit: int = 200) -> dict[str, int]:
        """Find coordinates for mandis not yet located: market name first, then its district."""
        pending = self.store.query(
            """SELECT DISTINCT p.state, p.district, p.market FROM prices p
               LEFT JOIN market_locations m
                 ON m.state = p.state AND m.district = p.district AND m.market = p.market
               WHERE m.market IS NULL LIMIT ?""",
            (limit,),
        )
        counts = {"market": 0, "district": 0, "none": 0}
        for row in pending:
            hit = self.geocode(row["market"], row["state"], row["district"])
            precision = "market"
            if hit is None:
                hit = self.geocode(row["district"], row["state"])
                precision = "district"
            if hit is None:
                precision = "none"
            counts[precision] += 1
            with self.store.tx() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO market_locations VALUES (?, ?, ?, ?, ?, ?)",
                    (row["state"], row["district"], row["market"],
                     hit and hit["lat"], hit and hit["lon"], precision),
                )
        counts["remaining"] = int(self.store.scalar(
            """SELECT COUNT(*) FROM (SELECT DISTINCT state, district, market FROM prices) p
               WHERE NOT EXISTS (SELECT 1 FROM market_locations m WHERE m.state = p.state
                                 AND m.district = p.district AND m.market = p.market)"""
        ) or 0)
        return counts
