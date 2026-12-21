"""Giorno idrologico dei percentili: giorno civile italiano, non UTC.

Il raggruppamento in _daily_means usa Europe/Rome: una lettura delle
00:30 locali (23:30 UTC del giorno prima) deve cadere nel giorno
locale giusto, e sitejson deve chiedere alla tabella il doy del
giorno Roma anche tra mezzanotte e l'1:00 locali, quando il doy UTC
è già quello del giorno dopo.
"""
import json
from datetime import datetime, timezone

import core.sitejson as sitejson
from core.percentiles import _daily_means, recompute


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_lettura_notturna_va_nel_giorno_civile_italiano(con):
    # 23:30 UTC = 00:30 del giorno dopo a Roma d'inverno; d'estate (+2)
    # il salto è alle 22:00 UTC. Il raggruppamento deve seguire Roma.
    con.execute(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        ("er", "E1", "Stazione Er", 44.5, 11.5),
    )
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("er", "E1", _ts(dt), 1.0) for dt in [
            datetime(2020, 1, 10, 23, 30, tzinfo=timezone.utc),   # -> 11/1
            datetime(2020, 1, 10, 22, 30, tzinfo=timezone.utc),   # -> 10/1
            datetime(2020, 7, 1, 22, 30, tzinfo=timezone.utc),    # -> 2/7 (CEST)
            datetime(2020, 7, 1, 21, 30, tzinfo=timezone.utc),    # -> 1/7
        ]],
    )
    giorni = next(iter(_daily_means(con).values()))
    assert set(giorni) == {"2020-01-11", "2020-01-10", "2020-07-02", "2020-07-01"}


def test_recompute_scrive_i_doy_di_roma(con):
    # 15 giorni locali (5..19 gennaio) x 6 anni: per il doy 12 la
    # finestra ±7gg copre 5..19, cioè tutte e sole le mezze giornaliere
    # locali: n_obs 90. Col giorno UTC (giorni 4..18) ne mancherebbe
    # una: 84.
    con.execute(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        ("er", "E1", "Stazione Er", 44.5, 11.5),
    )
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("er", "E1", _ts(datetime(anno, 1, giorno, 23, 30, tzinfo=timezone.utc)), 1.0)
         for anno in range(2020, 2026) for giorno in range(4, 19)],
    )
    assert recompute(con) > 0
    r12 = con.execute(
        "SELECT n_obs FROM percentiles WHERE doy=12").fetchone()
    assert r12["n_obs"] == 90


def test_lago_diga_fuori_dai_percentili(con):
    # le lago/diga leggono quote d'invaso: il JOIN con stations le esclude
    con.executemany(
        "INSERT INTO stations (source, station_id, name, lat, lon, kind) VALUES (?,?,?,?,?,?)",
        [("er", "F1", "Fiume", 44.5, 11.5, "fiume"),
         ("er", "D1", "Diga di Prova", 44.5, 11.5, "lago_diga")],
    )
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("er", sid, _ts(datetime(2020, 1, giorno, 12, tzinfo=timezone.utc)), 1.0)
         for sid in ("F1", "D1") for giorno in range(4, 19)],
    )
    sorgenti = set(_daily_means(con))
    assert sorgenti == {("er", "F1")}


def test_sitejson_cerca_il_doy_di_roma(con, monkeypatch, tmp_path):
    # 21/12 23:30 UTC = 22/12 00:30 a Roma: doy UTC 355, doy Roma 356.
    # Se sitejson chiedesse il doy UTC non troverebbe la riga.
    con.execute(
        "INSERT INTO percentiles (source, station_id, doy, p5, p10, p25, p50,"
        " p75, p90, p95, n_obs) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("er", "E1", 356, 0.5, 0.6, 0.7, 1.0, 1.3, 1.6, 1.7, 90),
    )
    con.execute(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        ("er", "E1", "Stazione Er", 44.5, 11.5),
    )
    con.execute(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        ("er", "E1", _ts(datetime.now(timezone.utc)), 1.0),
    )

    class _FakeNow:
        @staticmethod
        def now(tz):
            return datetime(2026, 12, 21, 23, 30, tzinfo=timezone.utc)

    monkeypatch.setattr(sitejson, "datetime", _FakeNow)
    monkeypatch.setattr(sitejson, "DATA_DIR", tmp_path)
    sitejson.build(con)

    stazione = json.loads((tmp_path / "stations.json").read_text())["stazioni"][0]
    assert stazione["banda_storica"]["p50"] == 1.0
