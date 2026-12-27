"""SQLite: mätvärden, spotpriser, inställningar och dagsbokföring per nivå.

Tabellen ``samples`` är densamma som i hemopt 0.x, så all data som redan
samlats in används direkt.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    entity_id TEXT NOT NULL,
    ts        INTEGER NOT NULL,
    value     REAL NOT NULL,
    PRIMARY KEY (entity_id, ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS samples_ts ON samples (ts);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Spotpris per kvart, SEK/kWh exkl. moms.
CREATE TABLE IF NOT EXISTS prices (
    ts   INTEGER PRIMARY KEY,
    spot REAL NOT NULL
);

-- Värmepumpens el och värme per timme (kWh), från HA:s statistik.
CREATE TABLE IF NOT EXISTS hp_hours (
    ts          INTEGER PRIMARY KEY,
    heat_kwh    REAL,
    dhw_kwh     REAL,
    heat_out    REAL,
    dhw_out     REAL
);

-- En rad per dygn och nivå: uppmätt för den nivå som var aktiv, simulerad
-- för de andra.
CREATE TABLE IF NOT EXISTS level_days (
    day        TEXT NOT NULL,
    level      INTEGER NOT NULL,
    kwh        REAL NOT NULL,
    cost       REAL NOT NULL,
    cold_dh    REAL NOT NULL,
    measured   INTEGER NOT NULL,
    PRIMARY KEY (day, level)
) WITHOUT ROWID;

-- Bokfört dygn: uppmätt kostnad, besparing per orsak och datakvalitet (JSON).
CREATE TABLE IF NOT EXISTS day_book (
    day  TEXT PRIMARY KEY,
    data TEXT NOT NULL
) WITHOUT ROWID;

-- Logg över allt hemopt skrivit till Home Assistant.
CREATE TABLE IF NOT EXISTS writes (
    ts       INTEGER NOT NULL,
    entity   TEXT NOT NULL,
    old      REAL,
    new      REAL NOT NULL,
    reason   TEXT
);
"""


class Store:
    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._con = sqlite3.connect(str(path), check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        with self._lock:
            self._con.executescript(SCHEMA)
            self._con.execute("PRAGMA journal_mode=WAL")
            self._con.commit()

    def close(self) -> None:
        with self._lock:
            self._con.close()

    @contextmanager
    def cursor(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._con.cursor()
            try:
                yield cur
                self._con.commit()
            finally:
                cur.close()

    def query(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self.cursor() as cur:
            cur.execute(sql, tuple(args))
            return cur.fetchall()

    # --- inställningar ---------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        rows = self.query("SELECT value FROM settings WHERE key = ?", (key,))
        if not rows:
            return default
        try:
            return json.loads(rows[0]["value"])
        except ValueError:
            return rows[0]["value"]

    def put(self, key: str, value: Any) -> None:
        with self.cursor() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    # --- mätvärden --------------------------------------------------------
    def add_samples(self, rows: Iterable[tuple[str, int, float]]) -> None:
        rows = list(rows)
        if rows:
            with self.cursor() as cur:
                cur.executemany("INSERT OR REPLACE INTO samples VALUES (?, ?, ?)", rows)

    def hourly_means(self, entity_ids: list[str], since: int, until: int) -> dict[str, dict[int, float]]:
        """Timmedel per entitet: {entity: {timstart_ts: medel}}."""
        out: dict[str, dict[int, float]] = {e: {} for e in entity_ids}
        if not entity_ids:
            return out
        marks = ",".join("?" * len(entity_ids))
        for row in self.query(
            f"SELECT entity_id, (ts/3600)*3600 AS h, AVG(value) AS v FROM samples"
            f" WHERE entity_id IN ({marks}) AND ts >= ? AND ts < ? GROUP BY entity_id, h",
            [*entity_ids, since, until],
        ):
            out[row["entity_id"]][row["h"]] = row["v"]
        return out

    def latest(self, entity_id: str) -> tuple[int, float] | None:
        rows = self.query(
            "SELECT ts, value FROM samples WHERE entity_id = ? ORDER BY ts DESC LIMIT 1",
            (entity_id,),
        )
        return (rows[0]["ts"], rows[0]["value"]) if rows else None

    def first_sample_ts(self) -> int | None:
        rows = self.query("SELECT MIN(ts) AS t FROM samples")
        return rows[0]["t"] if rows and rows[0]["t"] else None

    # --- priser -------------------------------------------------------------
    def add_prices(self, rows: Iterable[tuple[int, float]]) -> None:
        rows = list(rows)
        if rows:
            with self.cursor() as cur:
                cur.executemany("INSERT OR REPLACE INTO prices VALUES (?, ?)", rows)

    def prices(self, since: int, until: int) -> dict[int, float]:
        return {
            r["ts"]: r["spot"]
            for r in self.query(
                "SELECT ts, spot FROM prices WHERE ts >= ? AND ts < ? ORDER BY ts", (since, until)
            )
        }

    def import_legacy_prices(self) -> int:
        """Spotpriser som hemopt 0.x sparade i shadow_steps."""
        exists = self.query("SELECT name FROM sqlite_master WHERE name = 'shadow_steps'")
        if not exists:
            return 0
        with self.cursor() as cur:
            cur.execute(
                "INSERT OR IGNORE INTO prices (ts, spot) SELECT ts, spot FROM shadow_steps"
                " WHERE spot IS NOT NULL"
            )
            return cur.rowcount

    # --- värmepump ----------------------------------------------------------
    def add_hp_hours(
        self, rows: Iterable[tuple[int, float | None, float | None, float | None, float | None]]
    ) -> None:
        rows = list(rows)
        if rows:
            with self.cursor() as cur:
                cur.executemany("INSERT OR REPLACE INTO hp_hours VALUES (?, ?, ?, ?, ?)", rows)

    def hp_hours(self, since: int, until: int) -> dict[int, sqlite3.Row]:
        return {
            r["ts"]: r for r in self.query("SELECT * FROM hp_hours WHERE ts >= ? AND ts < ?", (since, until))
        }

    def last_hp_hour(self) -> int | None:
        rows = self.query("SELECT MAX(ts) AS t FROM hp_hours")
        return rows[0]["t"] if rows and rows[0]["t"] else None

    # --- nivåer -------------------------------------------------------------
    def put_level_day(
        self, day: str, level: int, kwh: float, cost: float, cold_dh: float, measured: bool
    ) -> None:
        with self.cursor() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO level_days VALUES (?, ?, ?, ?, ?, ?)",
                (day, level, kwh, cost, cold_dh, int(measured)),
            )

    def level_days(self, since_day: str) -> list[sqlite3.Row]:
        return self.query("SELECT * FROM level_days WHERE day >= ? ORDER BY day, level", (since_day,))

    def put_day(self, day: str, data: dict[str, Any]) -> None:
        with self.cursor() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO day_book VALUES (?, ?)", (day, json.dumps(data, ensure_ascii=False))
            )

    def days(self, since_day: str) -> list[dict[str, Any]]:
        rows = self.query("SELECT day, data FROM day_book WHERE day >= ? ORDER BY day", (since_day,))
        return [{"day": r["day"], **json.loads(r["data"])} for r in rows]

    def clear_books(self) -> None:
        """Glöm allt som räknats fram. Mätvärdena är kvar och räknas om."""
        with self.cursor() as cur:
            for table in ("level_days", "day_book", "hp_hours"):
                cur.execute(f"DELETE FROM {table}")

    # --- skrivlogg ----------------------------------------------------------
    def log_write(self, ts: int, entity: str, old: float | None, new: float, reason: str) -> None:
        with self.cursor() as cur:
            cur.execute("INSERT INTO writes VALUES (?, ?, ?, ?, ?)", (ts, entity, old, new, reason))

    def recent_writes(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.query("SELECT * FROM writes ORDER BY ts DESC LIMIT ?", (limit,))
