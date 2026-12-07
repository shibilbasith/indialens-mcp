"""Mandi price ingestion, queries and alerts. No MCP code here: easy to unit test."""

from __future__ import annotations

import statistics
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from ..datagov import DataGovClient
from ..geo import Geocoder, haversine_km
from ..store import Store, utcnow
from . import quality
from .normalize import STATE_ALIASES, normalize_record, per_kg, resolve_commodity, resolve_place, state_candidates

SOURCE_LIVE = "data.gov.in/agmarknet"
SOURCE_DEMO = "demo-synthetic"

UNIT_NOTE = (
    "Agmarknet wholesale (mandi) prices, reported in Rs per quintal (100 kg). Per-kg figures are that "
    "divided by 100. Shop (retail) prices are usually noticeably higher than mandi prices."
)
DEMO_WARNING = "DEMO DATA: these are synthetic prices for trying the server, NOT real market prices."

Notifier = Callable[[str], None]


class NotFound(ValueError):
    """Nothing matched; the message tells the model what to try instead."""


class MandiService:
    def __init__(
        self,
        store: Store,
        datagov: DataGovClient | None,
        resource_id: str,
        geocoder: Geocoder | None = None,
        notifier: Notifier | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.store = store
        self.datagov = datagov
        self.resource_id = resource_id
        self.geocoder = geocoder
        self.notifier = notifier
        self.today = today

    # ---- ingestion ------------------------------------------------------------

    def ingest(self, state: str | None = None, commodity: str | None = None,
               max_records: int | None = None) -> dict[str, Any]:
        """Fetch the latest day's prices from data.gov.in into SQLite. Safe to re-run."""
        if self.datagov is None:
            raise RuntimeError("no data.gov.in client configured")
        detail = f"state={state or '*'} commodity={commodity or '*'}"
        run_id = self.store.start_run("mandi", detail)
        fetched = rejected = 0
        clean: list[dict[str, Any]] = []
        try:
            names = state_candidates(state) if state else [None]
            wanted_states = {n.casefold() for n in names if n}
            for name in names:  # "Kerala" returns nothing: the data says "Keralam"
                filters = {"state.keyword": name or "", "commodity": commodity or ""}
                got = 0
                for raw in self.datagov.iter_records(self.resource_id, filters, max_records):
                    fetched += 1
                    got += 1
                    rec = normalize_record(raw)
                    if rec is None:
                        rejected += 1
                        continue
                    # Filter again on our side: if the API ignores a filter we still return the right rows.
                    if wanted_states and rec["state"].casefold() not in wanted_states:
                        continue
                    if commodity and rec["commodity"].casefold() != commodity.casefold():
                        continue
                    clean.append(rec)
                if got:
                    break
            inserted, updated = self.store.upsert_prices(clean, SOURCE_LIVE)
            flagged = quality.flag_dates(self.store, {r["arrival_date"] for r in clean})
            triggered = self.evaluate_alerts()
        except Exception as exc:
            self.store.finish_run(run_id, "failed", fetched=fetched, rejected=rejected, detail=f"{detail}: {exc}")
            raise
        self.store.finish_run(run_id, "ok", fetched=fetched, inserted=inserted, updated=updated,
                              rejected=rejected, flagged=flagged)
        result: dict[str, Any] = {"fetched": fetched, "inserted": inserted, "updated": updated,
                                  "rejected": rejected, "flagged_suspect": flagged,
                                  "alerts_triggered": len(triggered)}
        if fetched == 0:
            result["warning"] = ("data.gov.in returned no rows. Either nothing is published yet for this "
                                 "filter today (Agmarknet fills in during the day), or the filter value is "
                                 "spelled differently; try again later or without --state.")
        elif fetched and rejected / fetched > 0.2:
            result["warning"] = f"{rejected} of {fetched} rows were unusable; the API format may have changed."
        return result

    def _ensure_fresh(self, commodity: str, state: str | None) -> str | None:
        """Cache-aside: if we hold nothing recent for this query, fetch it live once."""
        if self.datagov is None or self.datagov.api_key is None:
            return None
        since = (self.today() - timedelta(days=3)).isoformat()
        where, params = self._where(state, None)
        sql = f"SELECT 1 FROM prices WHERE commodity = ? AND arrival_date >= ?{where} LIMIT 1"
        if self.store.scalar(sql, [commodity, since, *params]):
            return None
        try:
            result = self.ingest(state=state, commodity=commodity)
            return f"fetched live from data.gov.in ({result['inserted']} new rows)"
        except Exception as exc:  # serve what we have rather than fail the whole tool call
            return f"live fetch failed, showing stored data only: {exc}"

    # ---- helpers --------------------------------------------------------------

    def resolve(self, query: str) -> list[str]:
        return resolve_commodity(query, self.store.known_commodities())

    def _commodity(self, query: str) -> tuple[str, list[str]]:
        matches = self.resolve(query)
        if not matches:
            raise NotFound(f"No commodity matches '{query}'. Call search_commodity to see available names.")
        return matches[0], matches[1:5]

    @staticmethod
    def _row_out(r: dict[str, Any]) -> dict[str, Any]:
        out = {
            "market": r["market"], "district": r["district"], "state": r["state"],
            "variety": r["variety"] or None, "grade": r["grade"] or None, "date": r["arrival_date"],
            "modal_rs_per_quintal": r["modal_price"], "min_rs_per_quintal": r["min_price"],
            "max_rs_per_quintal": r["max_price"], "modal_rs_per_kg": per_kg(r["modal_price"]),
        }
        if r.get("suspect"):
            out["suspect"] = r.get("suspect_reason") or True
        if r.get("distance_km") is not None:
            out["distance_km"] = r["distance_km"]
        return out

    @staticmethod
    def _envelope(rows: list[dict[str, Any]], body: dict[str, Any]) -> dict[str, Any]:
        sources = {r.get("source") for r in rows}
        if SOURCE_DEMO in sources:
            body = {"warning": DEMO_WARNING, **body}
        body["unit_note"] = UNIT_NOTE
        body["source"] = "Agmarknet via data.gov.in (Govt. of India Open Data, GODL licence)"
        return body

    def _known(self, column: str) -> list[str]:
        return [r["v"] for r in self.store.query(f"SELECT DISTINCT {column} AS v FROM prices")]

    def _where(self, state: str | None, district: str | None, market: str | None = None,
               prefix: str = "") -> tuple[str, list[Any]]:
        """SQL filter for places, matched to how the data spells them.

        Users type "Kerala", "Kozhikode", "Palakkad", "Perambra"; the data says "Keralam",
        "Kozhikode(Calicut)", "Palakad", "Perambra Market". Unmatched names are kept as typed
        (and their known aliases), so a live fetch can still find them.
        """
        sql, params = "", []
        for col, val in (("state", state), ("district", district), ("market", market)):
            if not val:
                continue
            aliases = STATE_ALIASES if col == "state" else None
            names = resolve_place(val, self._known(col), aliases)
            if not names:
                names = state_candidates(val) if col == "state" else [val]
            sql += f" AND {prefix}{col} COLLATE NOCASE IN ({', '.join('?' * len(names))})"
            params.extend(names)
        return sql, params

    # ---- queries --------------------------------------------------------------

    def search_commodity(self, query: str) -> dict[str, Any]:
        matches = self.resolve(query)
        out = []
        for name in matches[:10]:
            stats = self.store.query(
                "SELECT COUNT(DISTINCT market) AS markets, MAX(arrival_date) AS latest FROM prices WHERE commodity = ?",
                (name,),
            )[0]
            varieties = [r["variety"] for r in self.store.query(
                "SELECT DISTINCT variety FROM prices WHERE commodity = ? AND variety != '' LIMIT 15", (name,))]
            out.append({"commodity": name, "markets_reporting": stats["markets"],
                        "latest_date": stats["latest"], "varieties": varieties})
        return {"query": query, "matches": out}

    def get_prices(self, commodity: str, state: str | None = None, district: str | None = None,
                   market: str | None = None, on_date: str | None = None,
                   include_suspect: bool = False, limit: int = 25) -> dict[str, Any]:
        name, others = self._commodity(commodity)
        note = None if on_date else self._ensure_fresh(name, state)
        where, params = self._where(state, district, market)
        if not include_suspect:
            where += " AND suspect = 0"
        day = on_date or self.store.scalar(
            f"SELECT MAX(arrival_date) FROM prices WHERE commodity = ?{where}", [name, *params])
        if not day:
            raise NotFound(f"No {name} prices stored for that place. Try a wider area (drop district/market) "
                           "or run ingestion.")
        rows = self.store.query(
            f"SELECT * FROM prices WHERE commodity = ? AND arrival_date = ?{where} ORDER BY modal_price LIMIT ?",
            [name, day, *params, max(1, min(limit, 200))],
        )
        modal = [r["modal_price"] for r in rows if not r["suspect"]]
        summary = None
        if modal:
            summary = {
                "markets": len({(r["state"], r["district"], r["market"]) for r in rows}),
                "lowest_rs_per_kg": per_kg(min(modal)), "median_rs_per_kg": per_kg(statistics.median(modal)),
                "highest_rs_per_kg": per_kg(max(modal)),
            }
        body = {"commodity": name, "date": day, "summary": summary, "prices": [self._row_out(r) for r in rows]}
        if others:
            body["other_matching_commodities"] = others
        if note:
            body["note"] = note
        return self._envelope(rows, body)

    def _latest_per_market(self, name: str, state: str | None, max_age_days: int,
                           extra_where: str = "", extra_params: list[Any] | None = None) -> list[dict[str, Any]]:
        where, params = self._where(state, None)
        newest = self.store.scalar(
            f"SELECT MAX(arrival_date) FROM prices WHERE commodity = ? AND suspect = 0{where}", [name, *params])
        where, _ = self._where(state, None, prefix="p.")
        if not newest:
            return []
        since = (date.fromisoformat(newest) - timedelta(days=max_age_days)).isoformat()
        # Window function: each market's most recent report; among varieties that day, the cheapest.
        return self.store.query(
            f"""SELECT * FROM (
                    SELECT p.*, m.lat, m.lon, m.precision,
                           ROW_NUMBER() OVER (PARTITION BY p.state, p.district, p.market
                                              ORDER BY p.arrival_date DESC, p.modal_price ASC) AS rn
                    FROM prices p
                    LEFT JOIN market_locations m
                      ON m.state = p.state AND m.district = p.district AND m.market = p.market
                    WHERE p.commodity = ? AND p.suspect = 0 AND p.arrival_date >= ?{where}{extra_where}
                ) WHERE rn = 1""",
            [name, since, *params, *(extra_params or [])],
        )

    def find_cheapest_markets(self, commodity: str, state: str | None = None, near: str | None = None,
                              radius_km: float = 50, limit: int = 10, max_age_days: int = 3) -> dict[str, Any]:
        name, others = self._commodity(commodity)
        note = self._ensure_fresh(name, state)
        rows = self._latest_per_market(name, state, max_age_days)
        if not rows:
            raise NotFound(f"No recent {name} prices stored" + (f" in {state}" if state else "") + ".")
        body: dict[str, Any] = {"commodity": name}
        if near:
            if self.geocoder is None:
                raise RuntimeError("geocoding is not configured")
            place = self.geocoder.geocode(near, state)
            if place is None:
                raise NotFound(f"Could not find the place '{near}'. Try a nearby town or district name.")
            unlocated = sum(1 for r in rows if r["lat"] is None)
            located = []
            for r in rows:
                if r["lat"] is None:
                    continue
                r["distance_km"] = round(haversine_km(place["lat"], place["lon"], r["lat"], r["lon"]), 1)
                if r["distance_km"] <= radius_km:
                    located.append(r)
            rows = located
            body["near"] = {"place": place["name"], "district": place["district"], "state": place["state"],
                            "radius_km": radius_km,
                            "distance_note": "straight-line distance; road distance is longer"}
            if unlocated:
                body["markets_without_location"] = (
                    f"{unlocated} markets have no coordinates yet; run `indialens locate-markets` to add them")
        rows.sort(key=lambda r: r["modal_price"])
        body["cheapest"] = [self._row_out(r) for r in rows[:max(1, min(limit, 50))]]
        body["markets_compared"] = len(rows)
        body["freshness"] = f"each market's latest report within {max_age_days} days of the newest data"
        if others:
            body["other_matching_commodities"] = others
        if note:
            body["note"] = note
        return self._envelope(rows, body)

    def compare_markets(self, commodity: str, markets: list[str], state: str | None = None,
                        max_age_days: int = 14) -> dict[str, Any]:
        name, _ = self._commodity(commodity)
        self._ensure_fresh(name, state)
        rows = self._latest_per_market(name, state, max_age_days)
        found, missing = [], []
        for wanted in markets:
            hits = [r for r in rows if wanted.casefold() in r["market"].casefold()
                    or wanted.casefold() == r["district"].casefold()]
            if hits:
                found.extend(hits)
            else:
                missing.append(wanted)
        found.sort(key=lambda r: r["modal_price"])
        body: dict[str, Any] = {"commodity": name, "comparison": [self._row_out(r) for r in found]}
        if len(found) >= 2:
            lo, hi = found[0]["modal_price"], found[-1]["modal_price"]
            body["spread"] = {"cheapest": found[0]["market"], "costliest": found[-1]["market"],
                              "difference_rs_per_kg": per_kg(hi - lo),
                              "costliest_vs_cheapest_pct": round((hi - lo) / lo * 100, 1)}
        if missing:
            body["not_found"] = missing
            body["hint"] = "Use list_markets to see exact market names for a state."
        return self._envelope(found, body)

    def price_trend(self, commodity: str, state: str | None = None, district: str | None = None,
                    market: str | None = None, days: int = 30) -> dict[str, Any]:
        name, _ = self._commodity(commodity)
        where, params = self._where(state, district, market)
        since = (self.today() - timedelta(days=max(1, min(days, 3650)))).isoformat()
        rows = self.store.query(
            f"""SELECT arrival_date, modal_price, source FROM prices
                WHERE commodity = ? AND suspect = 0 AND arrival_date >= ?{where} ORDER BY arrival_date""",
            [name, since, *params],
        )
        if not rows:
            raise NotFound(f"No {name} price history for that area in the last {days} days.")
        by_day: dict[str, list[float]] = {}
        for r in rows:
            by_day.setdefault(r["arrival_date"], []).append(r["modal_price"])
        series = [{"date": d, "median_rs_per_kg": per_kg(statistics.median(v)), "markets": len(v)}
                  for d, v in sorted(by_day.items())]
        values = [s["median_rs_per_kg"] for s in series]
        first, last = values[0], values[-1]
        body: dict[str, Any] = {
            "commodity": name, "days_with_data": len(series), "from": series[0]["date"], "to": series[-1]["date"],
            "change_pct": round((last - first) / first * 100, 1) if first else None,
            "latest_rs_per_kg": last, "period_low_rs_per_kg": min(values), "period_high_rs_per_kg": max(values),
            "period_average_rs_per_kg": round(statistics.fmean(values), 2),
        }
        if len(values) >= 7:
            mean, sd = statistics.fmean(values[:-1]), statistics.pstdev(values[:-1])
            if sd and abs(last - mean) > 2 * sd:
                body["unusual"] = f"latest price is {'above' if last > mean else 'below'} the usual range (>2 std dev)"
        # Keep responses small for the model: send at most ~60 points.
        step = max(1, len(series) // 60)
        body["series"] = series[::step] if step > 1 else series
        body["method"] = "daily median of modal prices across matching markets; suspect rows excluded"
        return self._envelope(rows, body)

    def list_markets(self, state: str, district: str | None = None, commodity: str | None = None) -> dict[str, Any]:
        where, params = self._where(state, district)
        if commodity:
            name, _ = self._commodity(commodity)
            where += " AND commodity = ?"
            params.append(name)
        rows = self.store.query(
            f"""SELECT district, market, MAX(arrival_date) AS latest_report, COUNT(DISTINCT commodity) AS commodities
                FROM prices WHERE 1 = 1{where} GROUP BY district, market ORDER BY district, market LIMIT 300""",
            params,
        )
        if not rows:
            raise NotFound(f"No markets stored for {state}. Check the spelling (e.g. 'Kerala', 'Tamil Nadu').")
        return {"state": state, "markets": rows}

    def status(self) -> dict[str, Any]:
        s = self.store.query(
            """SELECT COUNT(*) AS rows, MIN(arrival_date) AS first_date, MAX(arrival_date) AS last_date,
                      COUNT(DISTINCT state) AS states, COUNT(DISTINCT market) AS markets,
                      COUNT(DISTINCT commodity) AS commodities, SUM(suspect) AS suspect_rows,
                      SUM(source = 'demo-synthetic') AS demo_rows
               FROM prices""")[0]
        located = self.store.scalar("SELECT COUNT(*) FROM market_locations WHERE lat IS NOT NULL")
        last_runs = self.store.query(
            "SELECT job, started_at, finished_at, status, fetched, inserted, updated, rejected, flagged, detail "
            "FROM ingestion_runs ORDER BY id DESC LIMIT 5")
        lag = None
        if s["last_date"]:
            lag = (self.today() - date.fromisoformat(s["last_date"])).days
        return {"prices": s, "days_since_latest_price": lag, "markets_with_location": located,
                "recent_ingestion_runs": last_runs,
                "live_api_configured": bool(self.datagov and self.datagov.api_key)}

    # ---- alerts ---------------------------------------------------------------

    def create_alert(self, commodity: str, direction: str, threshold_rs_per_kg: float,
                     state: str | None = None, district: str | None = None) -> dict[str, Any]:
        if direction not in ("below", "above"):
            raise ValueError("direction must be 'below' or 'above'")
        if threshold_rs_per_kg <= 0:
            raise ValueError("threshold must be a positive price in Rs per kg")
        name, _ = self._commodity(commodity)
        with self.store.tx() as conn:
            cur = conn.execute(
                """INSERT INTO alerts (commodity, state, district, direction, threshold_per_kg, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (name, state, district, direction, threshold_rs_per_kg, utcnow()))
        return {"alert_id": cur.lastrowid, "commodity": name, "direction": direction,
                "threshold_rs_per_kg": threshold_rs_per_kg, "state": state, "district": district,
                "how_it_works": "checked after every ingestion run; fires at most once per new price date"}

    def list_alerts(self) -> list[dict[str, Any]]:
        return self.store.query("SELECT * FROM alerts WHERE active = 1 ORDER BY id")

    def delete_alert(self, alert_id: int) -> bool:
        with self.store.tx() as conn:
            return conn.execute("UPDATE alerts SET active = 0 WHERE id = ? AND active = 1",
                                (alert_id,)).rowcount > 0

    def evaluate_alerts(self) -> list[dict[str, Any]]:
        triggered = []
        for alert in self.list_alerts():
            where, params = self._where(alert["state"], alert["district"])
            day = self.store.scalar(
                f"SELECT MAX(arrival_date) FROM prices WHERE commodity = ? AND suspect = 0{where}",
                [alert["commodity"], *params])
            if not day or day == alert["last_checked_date"]:
                continue
            pick = "ASC" if alert["direction"] == "below" else "DESC"
            best = self.store.query(
                f"""SELECT market, district, modal_price FROM prices
                    WHERE commodity = ? AND suspect = 0 AND arrival_date = ?{where}
                    ORDER BY modal_price {pick} LIMIT 1""",
                [alert["commodity"], day, *params])[0]
            price = per_kg(best["modal_price"])
            hit = price <= alert["threshold_per_kg"] if alert["direction"] == "below" \
                else price >= alert["threshold_per_kg"]
            with self.store.tx() as conn:
                conn.execute("UPDATE alerts SET last_checked_date = ? WHERE id = ?", (day, alert["id"]))
                if hit:
                    conn.execute(
                        """UPDATE alerts SET last_triggered_at = ?, last_triggered_price = ?,
                           last_triggered_market = ? WHERE id = ?""",
                        (utcnow(), price, best["market"], alert["id"]))
            if hit:
                message = (f"IndiaLens price alert: {alert['commodity']} at Rs {price}/kg in {best['market']} "
                           f"({best['district']}) on {day}, {alert['direction']} your Rs "
                           f"{alert['threshold_per_kg']}/kg threshold (mandi wholesale price).")
                triggered.append({"alert_id": alert["id"], "message": message})
                if self.notifier:
                    try:
                        self.notifier(message)
                    except Exception:  # a failed notification must not fail ingestion
                        pass
        return triggered
