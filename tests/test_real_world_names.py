"""Regression tests built from names seen in the real data.gov.in feed (Dec 2026)."""

from datetime import date

import httpx

from conftest import mandi_row
from indialens.geo import _same_district, _same_state
from indialens.mandi.normalize import resolve_commodity, resolve_place, STATE_ALIASES

REAL_STATES = ["Keralam", "Tamil Nadu", "Odisha", "Uttar Pradesh"]
REAL_DISTRICTS = ["Kozhikode(Calicut)", "Palakad", "Wayanad", "Ernakulam"]


def test_state_renames_and_short_forms():
    assert resolve_place("Kerala", REAL_STATES, STATE_ALIASES) == ["Keralam"]
    assert resolve_place("keralam", REAL_STATES, STATE_ALIASES) == ["Keralam"]
    assert resolve_place("Orissa", REAL_STATES, STATE_ALIASES) == ["Odisha"]
    assert resolve_place("tamilnadu", REAL_STATES, STATE_ALIASES) == ["Tamil Nadu"]
    assert resolve_place("UP", REAL_STATES, STATE_ALIASES) == ["Uttar Pradesh"]
    assert resolve_place("Atlantis", REAL_STATES, STATE_ALIASES) == []


def test_messy_district_and_market_names():
    assert resolve_place("Kozhikode", REAL_DISTRICTS) == ["Kozhikode(Calicut)"]
    assert resolve_place("Palakkad", REAL_DISTRICTS) == ["Palakad"]          # fuzzy
    assert resolve_place("Perambra", ["Perambra Market", "Koduvayoor Market"]) == ["Perambra Market"]


def test_commodity_prefers_spelling_in_data():
    known = ["Elephant Yam(Suran)/Amorphophallus", "Tomato", "Little gourd(Kundru)"]
    assert resolve_commodity("chena", known)[0] == "Elephant Yam(Suran)/Amorphophallus"
    assert resolve_commodity("chena", []) == ["Elephant Yam (Suran)"]   # nothing stored: alias for live fetch


def test_geocoder_state_and_district_matching():
    assert _same_state("Keralam", "Kerala")
    assert not _same_state("Keralam", "Karnataka")
    assert _same_district("Kozhikode(Calicut)", {"admin2": "Kozhikode"})
    assert _same_district("Palakad", {"admin2": "Palakkad"})
    assert not _same_district("Wayanad", {"admin2": "Kannur"})


def test_ingest_kerala_falls_back_to_keralam(make_app):
    rows = [mandi_row(m, p, state="Keralam") for m, p in
            {"Perambra Market": 2800, "Koduvayoor Market": 2900, "Mananthavady Market": 3000}.items()]
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        state = request.url.params.get("filters[state.keyword]")
        asked.append(state)
        return httpx.Response(200, json={"total": 3, "records": rows if state == "Keralam" else []})

    app = make_app(handler)
    app.mandi.today = lambda: date(2026, 12, 7)
    out = app.mandi.ingest(state="Kerala")
    assert asked == ["Kerala", "Keralam"]
    assert out["inserted"] == 3 and "warning" not in out

    # and every query works with the everyday name
    prices = app.mandi.get_prices("thakkali", state="Kerala", market="Perambra")
    assert prices["prices"][0]["market"] == "Perambra Market"
    assert app.mandi.list_markets("kerala")["markets"]
