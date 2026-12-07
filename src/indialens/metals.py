"""Gold and silver: India price estimates from international spot (gold-api.com, free, no key)
and the USD->INR rate (Frankfurter / ECB, free, no key).

Honest about limits: Indian jewellers price from a local board rate (e.g. IBJA,
or the state association rate in Kerala) that includes import duty and a local
premium or discount. We estimate it as spot x FX x (1 + import duty) and let the
user pass the board rate when they know it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .http import ApiError, TTLCache, get_json
from .store import Store, utcnow

SPOT_URL = "https://api.gold-api.com/price/{symbol}"
FX_URL = "https://api.frankfurter.dev/v1/latest"
FX_FALLBACK_URL = "https://open.er-api.com/v6/latest/USD"
TROY_OUNCE_G = 31.1034768
GST_PCT = 3.0  # GST on gold/silver and jewellery (making charges included in the taxable value)
PURITY = {24: 0.999, 22: 0.916, 18: 0.750, 14: 0.585}
PAVAN_G = 8.0  # 1 pavan / sovereign = 8 g, the unit people in Kerala and Tamil Nadu buy gold in


class MetalsService:
    def __init__(self, client: httpx.Client, store: Store, cache: TTLCache, import_duty_pct: float) -> None:
        self.client = client
        self.store = store
        self.cache = cache
        self.import_duty_pct = import_duty_pct

    def _usd_inr(self) -> tuple[float, str]:
        def load() -> tuple[float, str]:
            try:
                data = get_json(self.client, FX_URL, {"from": "USD", "to": "INR"})
                return float(data["rates"]["INR"]), f"Frankfurter (ECB reference rate, {data.get('date')})"
            except (ApiError, KeyError, TypeError, ValueError):
                data = get_json(self.client, FX_FALLBACK_URL)
                return float(data["rates"]["INR"]), "ExchangeRate-API open access"
        return self.cache.get_or_set(("usd-inr",), 6 * 3600, load)

    def _spot(self, symbol: str) -> dict[str, Any]:
        def load() -> dict[str, Any]:
            data = get_json(self.client, SPOT_URL.format(symbol=symbol))
            usd_oz = float(data["price"])
            fx, fx_source = self._usd_inr()
            inr_g = usd_oz * fx / TROY_OUNCE_G
            with self.store.tx() as conn:  # keep a history so we can answer "how has gold moved?"
                conn.execute(
                    "INSERT INTO metal_snapshots (taken_at, metal, usd_per_oz, usd_inr, inr_per_gram) "
                    "VALUES (?, ?, ?, ?, ?)", (utcnow(), symbol, usd_oz, fx, inr_g))
            return {"usd_per_oz": usd_oz, "usd_inr": fx, "fx_source": fx_source,
                    "spot_inr_per_gram": inr_g, "updated_at": data.get("updatedAt")}
        return self.cache.get_or_set(("spot", symbol), 300, load)

    def _india_rate(self, spot_inr_g: float) -> float:
        return spot_inr_g * (1 + self.import_duty_pct / 100)

    def rates(self) -> dict[str, Any]:
        gold, silver = self._spot("XAU"), self._spot("XAG")
        g24 = self._india_rate(gold["spot_inr_per_gram"])
        gold_rates = {}
        for karat, purity in PURITY.items():
            per_g = g24 * purity / PURITY[24]
            gold_rates[f"{karat}K"] = {"per_gram": round(per_g), "per_8g_pavan": round(per_g * PAVAN_G),
                                       "per_10g": round(per_g * 10)}
        silver_g = self._india_rate(silver["spot_inr_per_gram"])
        return {
            "gold_inr_estimate": gold_rates,
            "silver_inr_estimate": {"per_gram": round(silver_g, 2), "per_kg": round(silver_g * 1000)},
            "inputs": {"gold_usd_per_oz": gold["usd_per_oz"], "silver_usd_per_oz": silver["usd_per_oz"],
                       "usd_inr": gold["usd_inr"], "fx_source": gold["fx_source"],
                       "import_duty_pct_assumed": self.import_duty_pct, "spot_updated_at": gold["updated_at"]},
            "excludes": f"GST ({GST_PCT}%) and making charges; use estimate_jewellery_price for a bill",
            "caveat": "Estimate from international spot + import duty. Your jeweller's board rate (IBJA or the "
                      "state association rate) can differ by 1-3%. Check the duty rate after each Budget.",
            "source": "gold-api.com spot; Frankfurter/ECB FX",
        }

    def estimate_jewellery(self, weight_g: float, karat: int = 22, making_charge_pct: float | None = None,
                           making_charge_per_gram: float | None = None,
                           board_rate_per_gram: float | None = None) -> dict[str, Any]:
        if weight_g <= 0:
            raise ValueError("weight must be positive (grams)")
        if karat not in PURITY:
            raise ValueError(f"karat must be one of {sorted(PURITY)}")
        if board_rate_per_gram:
            rate, rate_basis = board_rate_per_gram, f"board rate you supplied for {karat}K"
        else:
            g24 = self._india_rate(self._spot("XAU")["spot_inr_per_gram"])
            rate, rate_basis = g24 * PURITY[karat] / PURITY[24], f"IndiaLens estimate for {karat}K (spot + duty)"
        metal_value = rate * weight_g
        assumed = False
        if making_charge_per_gram is not None:
            making, making_basis = making_charge_per_gram * weight_g, f"Rs {making_charge_per_gram}/g"
        else:
            if making_charge_pct is None:
                making_charge_pct, assumed = 10.0, True
            making, making_basis = metal_value * making_charge_pct / 100, f"{making_charge_pct}% of gold value"
        subtotal = metal_value + making
        gst = subtotal * GST_PCT / 100
        out = {
            "weight_g": weight_g, "karat": karat, "rate_per_gram": round(rate), "rate_basis": rate_basis,
            "bill": {"gold_value": round(metal_value), "making_charges": round(making),
                     "making_basis": making_basis, "gst_3pct": round(gst), "total": round(subtotal + gst)},
            "note": "Hallmarking (HUID) charges and stone/wastage charges are extra if the jeweller adds them.",
        }
        if assumed:
            out["assumption"] = "making charge not given: assumed 10% (typical range 8-25%; ask the jeweller)"
        return out

    def history(self, metal: str = "XAU", days: int = 30) -> dict[str, Any]:
        symbol = {"gold": "XAU", "silver": "XAG"}.get(metal.lower(), metal.upper())
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        rows = self.store.query(
            """SELECT substr(taken_at, 1, 10) AS day, AVG(inr_per_gram) AS inr_per_gram
               FROM metal_snapshots WHERE metal = ? AND taken_at >= ? GROUP BY day ORDER BY day""",
            (symbol, since))
        if not rows:
            return {"metal": symbol, "series": [],
                    "note": "No stored snapshots yet. History builds up as rates are fetched; schedule "
                            "`indialens snapshot-metals` daily to collect it."}
        series = [{"date": r["day"], "india_estimate_inr_per_gram": round(self._india_rate(r["inr_per_gram"]))}
                  for r in rows]
        first, last = series[0]["india_estimate_inr_per_gram"], series[-1]["india_estimate_inr_per_gram"]
        return {"metal": symbol, "series": series, "change_pct": round((last - first) / first * 100, 2),
                "note": "24K/999 basis, from IndiaLens's stored daily snapshots"}
