from datetime import date

import httpx
import pytest

from conftest import mandi_row
from indialens.mandi.quality import check_row
from indialens.mandi.service import NotFound

MARKETS = {"Aluva": 2500, "Kochi": 2600, "Thrissur": 2700, "Kottayam": 2550, "Kollam": 2650,
           "Kannur": 2800, "Palakkad": 260}  # Palakkad: a typo, missing a zero


def datagov_handler(rows):
    def handler(request: httpx.Request) -> httpx.Response:
        assert "api.data.gov.in" in str(request.url)
        offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
        return httpx.Response(200, json={"total": len(rows), "records": rows[offset:offset + limit]})
    return handler


@pytest.fixture
def app(make_app):
    app = make_app(datagov_handler([mandi_row(m, p) for m, p in MARKETS.items()]
                                   + [{"state": "Kerala", "modal_price": "abc"}]))  # one junk row
    app.mandi.today = lambda: date(2026, 12, 7)
    return app


def test_ingest_counts_and_is_idempotent(app):
    first = app.mandi.ingest()
    assert first["fetched"] == 8 and first["inserted"] == 7 and first["rejected"] == 1
    assert first["flagged_suspect"] == 1
    second = app.mandi.ingest()
    assert second["inserted"] == 0 and second["updated"] == 7
    runs = app.store.query("SELECT status FROM ingestion_runs")
    assert [r["status"] for r in runs] == ["ok", "ok"]


def test_typo_is_flagged_and_excluded_from_cheapest(app):
    app.mandi.ingest()
    reason = app.store.scalar("SELECT suspect_reason FROM prices WHERE market = 'Palakkad'")
    assert "median" in reason
    cheapest = app.mandi.find_cheapest_markets("thakkali", state="Kerala")["cheapest"]
    assert cheapest[0]["market"] == "Aluva"                      # not the bogus Rs 2.6/kg row
    assert all(r["market"] != "Palakkad" for r in cheapest)


def test_consistency_check():
    assert check_row(100, 200, 150) == "min price is greater than max price"
    assert check_row(300, 100, 200) == "modal price lies outside the min-max range"
    assert check_row(150, 100, 200) is None


def test_get_prices_summary_and_units(app):
    app.mandi.ingest()
    out = app.mandi.get_prices("Tomato", state="kerala")             # state match is case-insensitive
    assert out["date"] == "2026-12-07"
    assert out["summary"]["lowest_rs_per_kg"] == 25.0
    assert out["prices"][0]["modal_rs_per_quintal"] == 2500.0
    assert "quintal" in out["unit_note"]
    assert "warning" not in out                                       # live data, not demo


def test_cache_aside_fetches_live_when_store_is_empty(app):
    out = app.mandi.get_prices("thakkali", state="Kerala")
    assert "fetched live" in out["note"]
    assert app.store.scalar("SELECT COUNT(*) FROM prices") == 7


def test_unknown_commodity_tells_model_what_to_do(app):
    with pytest.raises(NotFound, match="search_commodity"):
        app.mandi.get_prices("xyzzy")


def test_near_search_uses_distance(app):
    app.mandi.ingest()
    with app.store.tx() as conn:  # coordinates for two markets; the rest stay unlocated
        conn.execute("INSERT INTO market_locations VALUES ('Kerala','Aluva','Aluva',10.11,76.35,'market')")
        conn.execute("INSERT INTO market_locations VALUES ('Kerala','Kannur','Kannur',11.87,75.37,'market')")
    app.store.put_place("kochi|kerala|", {"name": "Kochi", "lat": 9.97, "lon": 76.28,
                                         "district": "Ernakulam", "state": "Kerala"})
    out = app.mandi.find_cheapest_markets("Tomato", state="Kerala", near="Kochi", radius_km=50)
    assert [r["market"] for r in out["cheapest"]] == ["Aluva"]       # Kannur is ~220 km away
    assert out["cheapest"][0]["distance_km"] < 20
    assert "locate-markets" in out["markets_without_location"]


def test_trend_over_days(make_app):
    rows = [mandi_row("Aluva", 2000 + 100 * d, day=f"{d:02d}/12/2026") for d in range(1, 8)]
    app = make_app(datagov_handler(rows))
    app.mandi.today = lambda: date(2026, 12, 7)
    app.mandi.ingest()
    out = app.mandi.price_trend("Tomato", days=30)
    assert out["days_with_data"] == 7
    assert out["latest_rs_per_kg"] == 27.0
    assert out["change_pct"] == pytest.approx(28.6, abs=0.1)


def test_alert_fires_once_per_new_date(app):
    sent = []
    app.mandi.notifier = sent.append
    app.mandi.create_alert("tomato", "below", 26.0, state="Kerala")
    app.mandi.ingest()
    assert len(sent) == 1 and "Aluva" in sent[0]
    app.mandi.ingest()                                               # same date again: no duplicate
    assert len(sent) == 1
    alert = app.mandi.list_alerts()[0]
    assert alert["last_triggered_price"] == 25.0


def test_alert_validation(app):
    with pytest.raises(ValueError):
        app.mandi.create_alert("tomato", "sideways", 10)
    with pytest.raises(ValueError):
        app.mandi.create_alert("tomato", "below", -1)


def test_empty_ingestion_warns(make_app):
    app = make_app(datagov_handler([]))
    out = app.mandi.ingest(state="Kerala")
    assert out["fetched"] == 0 and "no rows" in out["warning"]
