"""Synthetic demo data, so the mandi tools can be tried without an API key.

Every row is stored with source='demo-synthetic' and every tool response that
includes one carries a DEMO DATA warning. These are NOT real prices.
"""

from __future__ import annotations

import random
from datetime import date, timedelta

from .mandi import quality
from .mandi.service import SOURCE_DEMO
from .store import Store

# (state, district, market, lat, lon); approximate town coordinates
MARKETS = [
    ("Kerala", "Ernakulam", "Ernakulam", 9.98, 76.28),
    ("Kerala", "Ernakulam", "Aluva", 10.11, 76.35),
    ("Kerala", "Ernakulam", "Perumbavoor", 10.11, 76.48),
    ("Kerala", "Thrissur", "Thrissur", 10.52, 76.21),
    ("Kerala", "Kozhikode", "Kozhikode", 11.25, 75.78),
    ("Kerala", "Kottayam", "Kottayam", 9.59, 76.52),
    ("Kerala", "Thiruvananthapuram", "Thiruvananthapuram", 8.52, 76.94),
    ("Kerala", "Kollam", "Kollam", 8.89, 76.61),
    ("Kerala", "Palakkad", "Palakkad", 10.78, 76.65),
    ("Kerala", "Kannur", "Kannur", 11.87, 75.37),
    ("Tamil Nadu", "Coimbatore", "Coimbatore", 11.02, 76.96),
    ("Tamil Nadu", "Madurai", "Madurai", 9.93, 78.12),
    ("Tamil Nadu", "Chennai", "Koyambedu", 13.07, 80.19),
]
# commodity -> (variety, typical modal Rs/quintal)
COMMODITIES = {
    "Tomato": ("Local", 2600), "Onion": ("Big", 3200), "Potato": ("Local", 2800),
    "Banana - Green": ("Nendran", 4200), "Coconut": ("Medium", 3800), "Tapioca": ("Local", 2400),
}


def seed_demo(store: Store, days: int = 45, seed: int = 7) -> dict[str, int]:
    rng = random.Random(seed)
    today = date.today()
    records = []
    for commodity, (variety, base) in COMMODITIES.items():
        level = {m[2]: base * rng.uniform(0.85, 1.2) for m in MARKETS}
        for offset in range(days, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            for state, district, market, _, _ in MARKETS:
                level[market] *= rng.uniform(0.97, 1.035)  # random walk
                if rng.random() < 0.15:
                    continue  # markets do not report every day
                modal = round(level[market], -1)
                records.append({
                    "arrival_date": day, "state": state, "district": district, "market": market,
                    "commodity": commodity, "variety": variety, "grade": "FAQ",
                    "min_price": round(modal * 0.85, -1), "max_price": round(modal * 1.12, -1), "modal_price": modal,
                })
    # A realistic data-entry error: one price typed with a missing zero.
    typo = next(r for r in reversed(records) if r["commodity"] == "Tomato" and r["market"] == "Palakkad")
    typo["modal_price"] = typo["min_price"] = round(typo["modal_price"] / 10)
    inserted, _ = store.upsert_prices(records, SOURCE_DEMO)
    flagged = quality.flag_dates(store, {r["arrival_date"] for r in records})
    with store.tx() as conn:
        conn.executemany("INSERT OR REPLACE INTO market_locations VALUES (?, ?, ?, ?, ?, 'market')",
                         [(s, d, m, lat, lon) for s, d, m, lat, lon in MARKETS])
    return {"rows": inserted, "flagged_suspect": flagged, "markets": len(MARKETS)}
