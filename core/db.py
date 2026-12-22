"""Accesso al DB (SQLite in locale, D1 in produzione: stesso schema SQL)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from connectors.base import Harvest

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "idrogramma.db"
SCHEMA_PATH = ROOT / "db" / "schema.sql"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA_PATH.read_text())
    _migra(con)
    return con


def _migra(con: sqlite3.Connection) -> None:
    """Migrazioni per i DB già esistenti: CREATE IF NOT EXISTS non tocca
    le tabelle create prima che una colonna entrasse nello schema."""
    colonne = {r[1] for r in con.execute("PRAGMA table_info(stations)")}
    if "regione" not in colonne:
        con.execute("ALTER TABLE stations ADD COLUMN regione TEXT")
    colonne = {r[1] for r in con.execute("PRAGMA table_info(soglie_cache)")}
    if "sensore" not in colonne:
        con.execute("ALTER TABLE soglie_cache ADD COLUMN sensore TEXT")
    con.commit()


def save_harvest(con: sqlite3.Connection, harvest: Harvest) -> int:
    """Scrive stazioni, soglie e letture. Ritorna il n. di letture nuove."""
    con.executemany(
        """INSERT INTO stations (source, station_id, name, lat, lon, kind, regione)
           VALUES (:source, :station_id, :name, :lat, :lon, :kind, :regione)
           ON CONFLICT(source, station_id) DO UPDATE SET
             name=excluded.name, lat=excluded.lat, lon=excluded.lon,
             kind=excluded.kind, regione=excluded.regione""",
        [s.__dict__ for s in harvest.stations],
    )

    ts = now_iso()
    # una riga per stazione solo quando le soglie CAMBIANO (verificato: non
    # cambiano mai in pratica — ogni run di 30' ne scriveva 269 identiche,
    # 55k righe di sola pancia). sitejson legge sempre la MAX(ts).
    ultime = {
        (r[0], r[1]): (r[2], r[3], r[4])
        for r in con.execute(
            """SELECT source, station_id, soglia1, soglia2, soglia3 FROM thresholds t
               WHERE ts = (SELECT MAX(ts) FROM thresholds t2
                           WHERE t2.source=t.source AND t2.station_id=t.station_id)"""
        )
    }
    con.executemany(
        """INSERT INTO thresholds
             (source, station_id, ts, soglia1, soglia2, soglia3)
           VALUES (:source, :station_id, :ts, :soglia1, :soglia2, :soglia3)
           ON CONFLICT(source, station_id, ts) DO UPDATE SET
             soglia1=excluded.soglia1, soglia2=excluded.soglia2,
             soglia3=excluded.soglia3""",
        [
            s.__dict__ | {"ts": ts}
            for s in harvest.stations
            if ultime.get((s.source, s.station_id))
            != (s.soglia1, s.soglia2, s.soglia3)
        ],
    )

    before = con.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
    con.executemany(
        """INSERT OR IGNORE INTO readings (source, station_id, ts, level_m, flow_m3s)
           VALUES (:source, :station_id, :ts, :level_m, :flow_m3s)""",
        [
            r.__dict__ | {"ts": r.ts.strftime("%Y-%m-%dT%H:%M:%SZ")}
            for r in harvest.readings
        ],
    )
    after = con.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
    con.commit()
    return after - before


def insert_letture(
    con: sqlite3.Connection, source: str, letture: list[tuple[str, str, float]]
) -> int:
    """Inserisce letture in blocco con INSERT OR IGNORE (idempotente).

    letture: lista di tuple (station_id, ts_iso_utc, level_m). Helper
    condiviso dei catch-up dei connector: chi ha una serie storica nella
    fonte la analizza e passa qui le tuple — la scrittura è identica per
    tutte le regioni. Ritorna quante letture sono state davvero inserite
    (quelle con timestamp nuovi). La commit è a carico del chiamante.
    """
    prima = con.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
    con.executemany(
        """INSERT OR IGNORE INTO readings (source, station_id, ts, level_m)
           VALUES (?, ?, ?, ?)""",
        [(source, sid, ts, livello) for sid, ts, livello in letture],
    )
    dopo = con.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
    return dopo - prima


def mark_polled(
    con: sqlite3.Connection, source: str, station_ids: list[str]
) -> None:
    """Aggiorna il libro della rotazione: quando le stazioni sono state
    interrogate l'ultima volta. Serve alle fonti con rate limit severo
    (es. TOS SIR), che a ogni harvest interrogano solo la fetta piu'
    vecchia. La commit e' a carico del chiamante (come insert_letture):
    libro e letture finiscono nello stesso salvataggio.
    """
    ts = now_iso()
    con.executemany(
        """INSERT INTO station_polls (source, station_id, last_poll)
           VALUES (?,?,?)
           ON CONFLICT(source, station_id) DO UPDATE SET
             last_poll=excluded.last_poll""",
        [(source, sid, ts) for sid in station_ids],
    )


def save_health(
    con: sqlite3.Connection,
    source_id: str,
    ok: bool,
    n_readings: int = 0,
    error: str | None = None,
) -> None:
    ts = now_iso()
    if ok:
        last_reading = con.execute(
            "SELECT MAX(ts) FROM readings WHERE source=?", (source_id,)
        ).fetchone()[0]
        con.execute(
            """INSERT INTO sources_health
                 (source, last_run, last_success, last_reading_ts, n_readings, error)
               VALUES (?,?,?,?,?,NULL)
               ON CONFLICT(source) DO UPDATE SET
                 last_run=excluded.last_run, last_success=excluded.last_success,
                 last_reading_ts=excluded.last_reading_ts,
                 n_readings=excluded.n_readings, error=NULL""",
            (source_id, ts, ts, last_reading, n_readings),
        )
    else:
        con.execute(
            """INSERT INTO sources_health (source, last_run, error)
               VALUES (?,?,?)
               ON CONFLICT(source) DO UPDATE SET
                 last_run=excluded.last_run, error=excluded.error""",
            (source_id, ts, error),
        )
    con.commit()
