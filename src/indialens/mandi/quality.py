"""Data-quality checks on mandi prices.

Agmarknet is entered by hand at thousands of mandis, so it has typos, e.g. a
modal price of 250 instead of 2500 Rs/quintal. Left in, that row would "win"
every "cheapest market" query. We flag such rows as suspect (never delete them)
and leave them out of rankings and trends by default.

Two checks:
1. internal consistency: min <= modal <= max
2. robust outlier test against the same commodity on the same day across all
   markets, using median and MAD (median absolute deviation). Unlike mean and
   standard deviation, these are not dragged around by the outliers themselves.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Iterable

from ..store import Store

MIN_GROUP_SIZE = 5     # need enough markets to say what is "normal"
Z_LIMIT = 3.5          # Iglewicz & Hoaglin's recommended cut-off for the modified z-score
RATIO_LIMIT = 3.0      # and the price must be 3x above / below the median


def check_row(modal: float, low: float | None, high: float | None) -> str | None:
    if low is not None and high is not None:
        if low > high:
            return "min price is greater than max price"
        tolerance = 0.01 * high
        if not (low - tolerance <= modal <= high + tolerance):
            return "modal price lies outside the min-max range"
    return None


def outlier_reason(value: float, median: float, mad: float) -> str | None:
    if median <= 0:
        return None
    ratio = value / median
    if not (ratio > RATIO_LIMIT or ratio < 1 / RATIO_LIMIT):
        return None
    if mad == 0:
        return f"{ratio:.1f}x the median price of other markets on this day"
    z = 0.6745 * (value - median) / mad
    if abs(z) > Z_LIMIT:
        return f"{ratio:.1f}x the median price of other markets on this day (modified z={z:.1f})"
    return None


def flag_dates(store: Store, dates: Iterable[str]) -> int:
    """Re-evaluate every row on the given dates. Idempotent. Returns rows flagged."""
    flagged = 0
    for day in sorted(set(dates)):
        rows = store.query(
            "SELECT id, commodity, min_price, max_price, modal_price FROM prices WHERE arrival_date = ?",
            (day,),
        )
        by_commodity: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            by_commodity[row["commodity"]].append(row)

        updates: list[tuple[int, str | None, int]] = []
        for group in by_commodity.values():
            prices = [r["modal_price"] for r in group]
            median = statistics.median(prices)
            mad = statistics.median(abs(p - median) for p in prices)
            for r in group:
                reason = check_row(r["modal_price"], r["min_price"], r["max_price"])
                if reason is None and len(group) >= MIN_GROUP_SIZE:
                    reason = outlier_reason(r["modal_price"], median, mad)
                updates.append((1 if reason else 0, reason, r["id"]))
                flagged += 1 if reason else 0

        with store.tx() as conn:
            conn.executemany("UPDATE prices SET suspect = ?, suspect_reason = ? WHERE id = ?", updates)
    return flagged
