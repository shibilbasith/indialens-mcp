"""Turn raw Agmarknet rows into clean records, and resolve everyday commodity names."""

from __future__ import annotations

import difflib
import json
import re
from datetime import date, datetime
from functools import lru_cache
from importlib import resources
from typing import Any

QUINTAL_KG = 100

# Agmarknet field names differ between data.gov.in resources:
#   current resource:     state, arrival_date, modal_price
#   variety-wise resource: State, Arrival_Date, Modal_x0020_Price
# so keys are lower-cased and the XML-escaped space "_x0020_" is undone first.
_KEY_RE = re.compile(r"_x0020_|\s+")


def _clean_key(key: str) -> str:
    return _KEY_RE.sub("_", key.strip()).lower()


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _parse_price(value: Any) -> float | None:
    try:
        price = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None  # 0 / negative means "not reported"


def parse_date(value: Any) -> str | None:
    text = _clean_text(value)
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def normalize_record(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Return a clean price record, or None if the row is unusable."""
    r = {_clean_key(k): v for k, v in raw.items()}
    record = {
        "state": _clean_text(r.get("state")),
        "district": _clean_text(r.get("district")),
        "market": _clean_text(r.get("market")),
        "commodity": _clean_text(r.get("commodity")),
        "variety": _clean_text(r.get("variety")),
        "grade": _clean_text(r.get("grade")),
        "arrival_date": parse_date(r.get("arrival_date")),
        "min_price": _parse_price(r.get("min_price")),
        "max_price": _parse_price(r.get("max_price")),
        "modal_price": _parse_price(r.get("modal_price")),
    }
    required = ("state", "district", "market", "commodity", "arrival_date", "modal_price")
    if any(not record[k] for k in required):
        return None
    if record["arrival_date"] > date.today().isoformat():
        return None  # future dates are data-entry errors
    return record


def per_kg(price_per_quintal: float | None) -> float | None:
    return None if price_per_quintal is None else round(price_per_quintal / QUINTAL_KG, 2)


# ---- commodity name resolution ------------------------------------------------


def _fold(text: str) -> str:
    """Lower-case and drop punctuation/spaces, keeping non-Latin scripts intact."""
    return re.sub(r"[\s\-_().,/]+", "", text.casefold())


@lru_cache(maxsize=1)
def alias_table() -> dict[str, str]:
    """folded alias -> Agmarknet commodity name."""
    raw = json.loads(resources.files("indialens.mandi").joinpath("data/aliases.json").read_text(encoding="utf-8"))
    table: dict[str, str] = {}
    for canonical, aliases in raw.items():
        if canonical.startswith("_"):
            continue
        table[_fold(canonical)] = canonical
        for alias in aliases:
            table[_fold(alias)] = canonical
    return table


def resolve_commodity(query: str, known: list[str] | None = None) -> list[str]:
    """Map what a person typed to Agmarknet commodity names, best match first.

    1. alias table ("thakkali", "തക്കാളി", "tamatar" -> "Tomato")
    2. exact / prefix / substring match against commodities we actually hold
    3. fuzzy match for typos ("tomatoe", "brinjol")
    `known` is the list of commodity names in the database; when it is empty
    (fresh install) the alias result is still returned so a live fetch can use it.
    """
    known = known or []
    folded_query = _fold(query)
    if not folded_query:
        return []
    known_by_fold = {_fold(k): k for k in known}
    matches: list[str] = []

    def add(name: str) -> None:
        if name not in matches:
            matches.append(name)

    alias_hit = alias_table().get(folded_query)
    if alias_hit:
        # Prefer the spelling in our data if it differs only in case/punctuation.
        add(known_by_fold.get(_fold(alias_hit), alias_hit))
    if folded_query in known_by_fold:
        add(known_by_fold[folded_query])
    # Related names: "pyaz" -> "Onion" should also surface "Onion Green".
    stems = [folded_query] + ([_fold(alias_hit)] if alias_hit else [])
    for stem in stems:
        for fold, name in known_by_fold.items():
            if fold.startswith(stem):
                add(name)
    for stem in stems:
        for fold, name in known_by_fold.items():
            if stem in fold:
                add(name)
    if not matches:
        candidates = list(known_by_fold) + list(alias_table())
        for close in difflib.get_close_matches(folded_query, candidates, n=3, cutoff=0.75):
            add(known_by_fold.get(close) or alias_table()[close])
    return matches
