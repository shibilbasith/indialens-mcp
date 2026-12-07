"""SQLite storage.

Why SQLite and not Postgres: one file, zero setup, which matters for a tool people
install with one command. WAL mode lets the ingestion job write while the MCP
server reads. The schema is plain SQL, so moving to Postgres later is mostly the
connection code.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    id             INTEGER PRIMARY KEY,
    arrival_date   TEXT NOT NULL,              -- ISO yyyy-mm-dd
    state          TEXT NOT NULL,
    district       TEXT NOT NULL,
    market         TEXT NOT NULL,
    commodity      TEXT NOT NULL,
    variety        TEXT NOT NULL DEFAULT '',
    grade          TEXT NOT NULL DEFAULT '',
    min_price      REAL,                        -- Rs per quintal (100 kg)
    max_price      REAL,
    modal_price    REAL NOT NULL,
    suspect        INTEGER NOT NULL DEFAULT 0,  -- 1 = failed a data-quality check
    suspect_reason TEXT,
    source         TEXT NOT NULL,               -- 'data.gov.in/agmarknet' or 'demo-synthetic'
    ingested_at    TEXT NOT NULL,
    UNIQUE (arrival_date, state, district, market, commodity, variety, grade)
);
CREATE INDEX IF NOT EXISTS idx_prices_commodity_date ON prices (commodity, arrival_date);
CREATE INDEX IF NOT EXISTS idx_prices_state_date     ON prices (state, arrival_date);

-- Geocoding results, cached forever (places do not move). lat IS NULL caches a miss.
CREATE TABLE IF NOT EXISTS places (
    cache_key    TEXT PRIMARY KEY,
    name         TEXT,
    lat          REAL,
    lon          REAL,
    district     TEXT,
    state        TEXT,
    geocoded_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_locations (
    state      TEXT NOT NULL,
    district   TEXT NOT NULL,
    market     TEXT NOT NULL,
    lat        REAL,
    lon        REAL,
    precision  TEXT NOT NULL,                  -- 'market' | 'district' | 'none'
    PRIMARY KEY (state, district, market)
);

CREATE TABLE IF NOT EXISTS ingestion_runs (
    id          INTEGER PRIMARY KEY,
    job         TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,                 -- running | ok | failed
    fetched     INTEGER DEFAULT 0,
    inserted    INTEGER DEFAULT 0,
    updated     INTEGER DEFAULT 0,
    rejected    INTEGER DEFAULT 0,
    flagged     INTEGER DEFAULT 0,
    detail      TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
    id                    INTEGER PRIMARY KEY,
    commodity             TEXT NOT NULL,
    state                 TEXT,
    district              TEXT,
    direction             TEXT NOT NULL CHECK (direction IN ('below', 'above')),
    threshold_per_kg      REAL NOT NULL,
    created_at            TEXT NOT NULL,
    active                INTEGER NOT NULL DEFAULT 1,
    last_checked_date     TEXT,
    last_triggered_at     TEXT,
    last_triggered_price  REAL,
    last_triggered_market TEXT
);

CREATE TABLE IF NOT EXISTS metal_snapshots (
    id              INTEGER PRIMARY KEY,
    taken_at        TEXT NOT NULL,
    metal           TEXT NOT NULL,             -- XAU | XAG
    usd_per_oz      REAL NOT NULL,
    usd_inr         REAL NOT NULL,
    inr_per_gram    REAL NOT NULL              -- spot, before duty and GST
);
CREATE INDEX IF NOT EXISTS idx_metal_time ON metal_snapshots (metal, taken_at);
"""

PRICE_COLUMNS = (
    "arrival_date", "state", "district", "market", "commodity", "variety", "grade",
    "min_price", "max_price", "modal_price",
)


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # One connection shared across the worker threads the MCP SDK runs tools in;
        # the lock serialises access, which is plenty for this workload.
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

    def scalar(self, sql: str, params: Iterable[Any] = ()) -> Any:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
            return None if row is None else row[0]

    # ---- prices -------------------------------------------------------------

    def upsert_prices(self, records: Iterable[dict[str, Any]], source: str) -> tuple[int, int]:
        """Insert or update price rows. Returns (inserted, updated).

        Re-running ingestion for the same day is safe (idempotent): the unique key
        is date + location + commodity + variety + grade.
        """
        rows = [tuple(r[c] for c in PRICE_COLUMNS) + (source, utcnow()) for r in records]
        if not rows:
            return 0, 0
        cols = ", ".join(PRICE_COLUMNS)
        sql = f"""
            INSERT INTO prices ({cols}, source, ingested_at)
            VALUES ({", ".join("?" * (len(PRICE_COLUMNS) + 2))})
            ON CONFLICT (arrival_date, state, district, market, commodity, variety, grade)
            DO UPDATE SET min_price = excluded.min_price, max_price = excluded.max_price,
                          modal_price = excluded.modal_price, source = excluded.source,
                          ingested_at = excluded.ingested_at
        """
        with self.tx() as conn:
            before = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
            conn.executemany(sql, rows)
            after = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
        inserted = after - before
        return inserted, len(rows) - inserted

    def known_commodities(self) -> list[str]:
        return [r["commodity"] for r in self.query("SELECT DISTINCT commodity FROM prices ORDER BY commodity")]

    # ---- ingestion runs -----------------------------------------------------

    def start_run(self, job: str, detail: str = "") -> int:
        with self.tx() as conn:
            cur = conn.execute(
                "INSERT INTO ingestion_runs (job, started_at, status, detail) VALUES (?, ?, 'running', ?)",
                (job, utcnow(), detail),
            )
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, **counts: Any) -> None:
        allowed = {"fetched", "inserted", "updated", "rejected", "flagged", "detail"}
        sets = ", ".join(f"{k} = ?" for k in counts if k in allowed)
        values = [v for k, v in counts.items() if k in allowed]
        with self.tx() as conn:
            conn.execute(
                f"UPDATE ingestion_runs SET status = ?, finished_at = ?{', ' + sets if sets else ''} WHERE id = ?",
                (status, utcnow(), *values, run_id),
            )

    # ---- geocoding cache ----------------------------------------------------

    def get_place(self, cache_key: str) -> dict[str, Any] | None:
        rows = self.query("SELECT * FROM places WHERE cache_key = ?", (cache_key,))
        return rows[0] if rows else None

    def put_place(self, cache_key: str, place: dict[str, Any] | None) -> None:
        place = place or {}
        with self.tx() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO places (cache_key, name, lat, lon, district, state, geocoded_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (cache_key, place.get("name"), place.get("lat"), place.get("lon"),
                 place.get("district"), place.get("state"), utcnow()),
            )
