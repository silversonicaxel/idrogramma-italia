"""Retentions e soglie: il db non deve crescere per sempre.

Il db e' binario nel repo GitHub (limite 100 MB per file): ogni notte
si consolidano le medie (readings_daily) e si tagliano i raw oltre
RETENTION_DAYS. Le soglie (thresholds) si scrivono solo quando cambiano.
"""
from datetime import datetime, timedelta, timezone

import core.db as core_db
from core.db import save_harvest
from core.retention import RETENTION_DAYS, consolida_giorni, pulisci_raw
from connectors.base import Harvest, Reading, Station


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _harvest_soglie(sid="S1", s1=1.0, s2=2.0, s3=3.0):
    return Harvest(
        stations=[Station(source="er", station_id=sid, name="S",
                          lat=44.5, lon=11.5, soglia1=s1, soglia2=s2, soglia3=s3)],
        readings=[],
    )


TIC = ["2026-12-21T00:00:00Z", "2026-12-21T00:30:00Z", "2026-12-21T01:00:00Z"]


def test_soglie_si_scrivono_solo_se_cambiano(con, monkeypatch):
    # nel mondo reale gli harvest distano 30 minuti: il ts avanza
    chiamate = []

    def orologio():
        chiamate.append(len(chiamate))
        return TIC[len(chiamate) - 1]

    monkeypatch.setattr(core_db, "now_iso", orologio)
    save_harvest(con, _harvest_soglie())
    save_harvest(con, _harvest_soglie())           # identiche: niente
    save_harvest(con, _harvest_soglie(s1=1.5))     # cambia soglia1: riga nuova
    righe = con.execute("SELECT ts, soglia1 FROM thresholds").fetchall()
    assert [(r["ts"], r["soglia1"]) for r in righe] == [
        ("2026-12-21T00:00:00Z", 1.0), ("2026-12-21T01:00:00Z", 1.5)]


def test_retention_cancella_solo_i_vecchi(con):
    con.execute(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        ("er", "S1", "S", 44.5, 11.5),
    )
    ora = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
    vecchio = ora - timedelta(days=RETENTION_DAYS + 5)
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("er", "S1", _ts(vecchio), 1.0),
         ("er", "S1", _ts(ora - timedelta(days=RETENTION_DAYS - 1)), 2.0),
         ("er", "S1", _ts(ora), 3.0)],
    )
    # il consolidato sopravvive: anche i giorni cancellati restano nelle medie
    consolida_giorni(con)
    n_daily = con.execute("SELECT COUNT(*) FROM readings_daily").fetchone()[0]

    monkey_ora = ora.replace(tzinfo=None) - timedelta(days=RETENTION_DAYS)

    # pulisci_raw usa datetime.now: congeliamo 'oggi' al 21/12 via fixture libera
    class _FakeNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return ora if tz else ora.replace(tzinfo=None)
    import core.retention as retention_mod
    originale = retention_mod.datetime
    retention_mod.datetime = _FakeNow
    try:
        cancellate = pulisci_raw(con)
    finally:
        retention_mod.datetime = originale

    assert cancellate == 1
    rimaste = con.execute("SELECT ts FROM readings ORDER BY ts").fetchall()
    assert [r["ts"] for r in rimaste] == [
        _ts(ora - timedelta(days=RETENTION_DAYS - 1)), _ts(ora)]
    assert con.execute("SELECT COUNT(*) FROM readings_daily").fetchone()[0] == n_daily


def test_giorno_corrente_si_riscrive(con, monkeypatch):
    # il giorno in corso e' aperto: ogni consolida aggiorna la riga
    import core.retention as retention_mod
    congelato = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)

    class _Ora(datetime):
        @classmethod
        def now(cls, tz=None):
            return congelato

    monkeypatch.setattr(retention_mod, "datetime", _Ora)
    con.execute(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        ("er", "S1", "S", 44.5, 11.5),
    )
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("er", "S1", _ts(datetime(2026, 12, 21, 8, tzinfo=timezone.utc)), 1.0)],
    )
    assert consolida_giorni(con) == 1
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("er", "S1", _ts(datetime(2026, 12, 21, 16, tzinfo=timezone.utc)), 5.0)],
    )
    assert consolida_giorni(con) == 1          # riscritto, non saltato
    r = con.execute("SELECT n, media FROM readings_daily").fetchone()
    assert r["n"] == 2 and abs(r["media"] - 3.0) < 1e-9


def test_consolidamento_min_max_media(con):
    con.execute(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        ("er", "S1", "S", 44.5, 11.5),
    )
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("er", "S1", _ts(datetime(2026, 12, 21, h, tzinfo=timezone.utc)), v)
         for h, v in [(1, 0.5), (5, 1.5), (9, 4.0)]],
    )
    consolida_giorni(con)
    r = con.execute("SELECT * FROM readings_daily").fetchone()
    assert r["n"] == 3 and abs(r["media"] - 2.0) < 1e-9
    assert r["minimo"] == 0.5 and r["massimo"] == 4.0
