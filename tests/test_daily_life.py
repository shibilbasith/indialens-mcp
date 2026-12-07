"""Weather, air quality, gold and pincode modules against a fake network."""

import httpx
import pytest

from indialens.air import category, sub_index


def router(routes):
    """Map a URL substring to a JSON payload."""
    def handler(request: httpx.Request) -> httpx.Response:
        for fragment, payload in routes.items():
            if fragment in str(request.url):
                return httpx.Response(200, json=payload(request) if callable(payload) else payload)
        raise AssertionError(f"unexpected call {request.url}")
    return handler


KOCHI = {"results": [{"name": "Kochi", "latitude": 9.97, "longitude": 76.28,
                      "admin1": "Kerala", "admin2": "Ernakulam"}]}


@pytest.mark.parametrize("pollutant,conc,expected", [
    ("pm2_5", 30, 50), ("pm2_5", 45, 75), ("pm2_5", 60, 100), ("pm2_5", 90, 200),
    ("pm10", 100, 100), ("pm10", 175, 150), ("pm2_5", 999, 500),
])
def test_cpcb_sub_index(pollutant, conc, expected):
    assert sub_index(pollutant, conc) == expected


def test_aqi_categories():
    assert category(42)[0] == "Good"
    assert category(150)[0] == "Moderate"
    assert category(450)[0] == "Severe"


def test_air_quality_uses_24h_average(make_app):
    from datetime import datetime, timedelta
    now = datetime.utcnow() + timedelta(hours=5, minutes=30)
    times = [(now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:00") for h in range(30, -1, -1)]
    pm25 = [200.0] * 6 + [45.0] * 25  # old spike outside the 24h window must be ignored
    app = make_app(router({
        "geocoding-api": KOCHI,
        "air-quality-api": {"hourly": {"time": times, "pm2_5": pm25, "pm10": [20.0] * 31}},
    }), api_key=None)
    out = app.air.air_quality("Kochi")
    assert out["modelled"]["pm2_5_24h_avg"] == 45.0
    assert out["modelled"]["aqi"] == 75 and out["modelled"]["category"] == "Satisfactory"
    assert "DATA_GOV_IN_API_KEY" in out["measured"]["note"]


def test_gold_rates_and_jewellery_bill(make_app):
    app = make_app(router({
        "gold-api.com/price/XAU": {"price": 3110.34768, "updatedAt": "t"},   # 100 USD per gram
        "gold-api.com/price/XAG": {"price": 31.1034768, "updatedAt": "t"},   # 1 USD per gram
        "frankfurter": {"date": "2026-12-04", "rates": {"INR": 90.0}},
    }))
    rates = app.metals.rates()
    # 100 USD/g * 90 INR * 1.06 duty = 9540 /g for 24K
    assert rates["gold_inr_estimate"]["24K"]["per_gram"] == 9540
    assert rates["gold_inr_estimate"]["22K"]["per_gram"] == round(9540 * 0.916 / 0.999)
    assert rates["silver_inr_estimate"]["per_kg"] == 95400

    bill = app.metals.estimate_jewellery(10, 22, making_charge_pct=10, board_rate_per_gram=10000)
    assert bill["bill"] == {"gold_value": 100000, "making_charges": 10000, "making_basis": "10% of gold value",
                            "gst_3pct": 3300, "total": 113300}
    assert app.metals.history("gold")["series"]  # snapshots were stored


def test_jewellery_defaults_making_charge_and_says_so(make_app):
    app = make_app()
    bill = app.metals.estimate_jewellery(8, 22, board_rate_per_gram=10000)
    assert bill["bill"]["making_charges"] == 8000
    assert "assumed 10%" in bill["assumption"]


def test_pincode_validation_and_lookup(make_app):
    app = make_app(router({"postalpincode.in/pincode/682030": [{"Status": "Success", "PostOffice": [
        {"Name": "Kakkanad", "BranchType": "Sub Post Office", "DeliveryStatus": "Delivery",
         "District": "Ernakulam", "State": "Kerala", "Pincode": "682030"}]}]}))
    with pytest.raises(ValueError, match="6 digits"):
        app.pincode.lookup("012345")
    out = app.pincode.lookup("682 030")
    assert out["district"] == "Ernakulam" and out["post_offices"][0]["post_office"] == "Kakkanad"


def test_geocoder_prefers_expected_district_and_caches(make_app):
    calls = []

    def geocode(request):
        calls.append(1)
        return {"results": [
            {"name": "Calicut University", "latitude": 11.13, "longitude": 75.95, "admin1": "Kerala",
             "admin2": "Malappuram"},
            {"name": "Calicut", "latitude": 11.25, "longitude": 75.78, "admin1": "Kerala", "admin2": "Kozhikode"},
        ]}

    app = make_app(router({"geocoding-api": geocode}))
    geocoder = app.mandi.geocoder
    hit = geocoder.geocode("Calicut", "Kerala", "Kozhikode")
    assert hit["lat"] == 11.25
    geocoder.geocode("Calicut", "Kerala", "Kozhikode")
    assert len(calls) == 1  # second lookup came from the SQLite cache
