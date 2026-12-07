"""Pincode lookups via India Post data (api.postalpincode.in, free, no key)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from .geo import Geocoder, haversine_km
from .http import TTLCache, get_json

PINCODE_URL = "https://api.postalpincode.in/pincode/{pin}"
POSTOFFICE_URL = "https://api.postalpincode.in/postoffice/{name}"
_PIN_RE = re.compile(r"^[1-9][0-9]{5}$")


class PincodeService:
    def __init__(self, client: httpx.Client, geocoder: Geocoder, cache: TTLCache) -> None:
        self.client = client
        self.geocoder = geocoder
        self.cache = cache

    def _offices(self, url: str) -> list[dict[str, Any]]:
        data = self.cache.get_or_set(("pin", url), 86400, lambda: get_json(self.client, url))
        block = data[0] if isinstance(data, list) and data else {}
        return block.get("PostOffice") or [] if block.get("Status") == "Success" else []

    @staticmethod
    def _office_out(o: dict[str, Any]) -> dict[str, Any]:
        return {"post_office": o.get("Name"), "type": o.get("BranchType"), "delivery": o.get("DeliveryStatus"),
                "block": o.get("Block"), "district": o.get("District"), "state": o.get("State"),
                "pincode": o.get("Pincode")}

    def lookup(self, pincode: str) -> dict[str, Any]:
        pin = pincode.strip().replace(" ", "")
        if not _PIN_RE.match(pin):
            raise ValueError("An Indian pincode is 6 digits and does not start with 0.")
        offices = self._offices(PINCODE_URL.format(pin=pin))
        if not offices:
            raise ValueError(f"No post offices found for pincode {pin}.")
        return {"pincode": pin, "district": offices[0].get("District"), "state": offices[0].get("State"),
                "post_offices": [self._office_out(o) for o in offices], "source": "India Post via postalpincode.in"}

    def search(self, place: str) -> dict[str, Any]:
        offices = self._offices(POSTOFFICE_URL.format(name=quote(place.strip())))
        if not offices:
            raise ValueError(f"No post office named like '{place}'.")
        return {"query": place, "results": [self._office_out(o) for o in offices[:25]],
                "total": len(offices), "source": "India Post via postalpincode.in"}

    def distance(self, pincode_a: str, pincode_b: str) -> dict[str, Any]:
        points = []
        for pin in (pincode_a, pincode_b):
            info = self.lookup(pin)
            head = next((o for o in info["post_offices"] if o["type"] == "Head Post Office"), info["post_offices"][0])
            loc = self.geocoder.geocode(head["post_office"], info["state"], info["district"])
            precision = "post office"
            if loc is None:
                loc = self.geocoder.geocode(info["district"], info["state"])
                precision = "district centre"
            if loc is None:
                raise ValueError(f"Could not place pincode {pin} on the map.")
            points.append({"pincode": info["pincode"], "area": head["post_office"], "district": info["district"],
                           "state": info["state"], "located_by": precision, "lat": loc["lat"], "lon": loc["lon"]})
        km = haversine_km(points[0]["lat"], points[0]["lon"], points[1]["lat"], points[1]["lon"])
        return {"from": points[0], "to": points[1], "straight_line_km": round(km, 1),
                "rough_road_km": round(km * 1.3), "note": "Straight-line distance between approximate area "
                "centres. Road distance is typically 20-40% longer; 'rough_road_km' applies a 1.3x factor."}
