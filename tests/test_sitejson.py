"""Serie del grafico in stations.json: 1 punto/ora (l'ultimo dell'ora).

Le serie dense (catch-up ER, griglia 5') non devono arrivare grezze nel
payload del sito: 290 punti/giorno per stazione rendono il grafico una
massa e stations.json pesa quanto i dati raw. Qui si blocca il
contratto: collasso a un punto per ora, ts reale dell'ultimo lettura.
"""
import json
from datetime import datetime, timedelta, timezone

import core.sitejson as sitejson


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ora_esatta() -> datetime:
    return datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


def _stazione_con_serie(stazioni: list, sid: str) -> dict:
    return next(s for s in stazioni if s["id"] == sid)


def test_serie_densa_crolla_a_un_punto_ora(monkeypatch, tmp_path, con):
    base = _ora_esatta()
    # catch-up ER: griglia 5' per due ore -> attesi 2 punti (ultimi: :10 e :05)
    con.executemany(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        [("er", "E1", "Stazione Er", 44.5, 11.5)],
    )
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("er", "E1", _ts(base + timedelta(minutes=5)), 1.0),
         ("er", "E1", _ts(base + timedelta(minutes=10)), 1.1),
         ("er", "E1", _ts(base + timedelta(hours=1, minutes=5)), 1.2)],
    )
    monkeypatch.setattr(sitejson, "DATA_DIR", tmp_path)
    sitejson.build(con)

    out = json.loads((tmp_path / "stations.json").read_text())
    serie = _stazione_con_serie(out["stazioni"], "E1")["serie"]
    assert [p["ts"] for p in serie] == [
        _ts(base + timedelta(minutes=10)),
        _ts(base + timedelta(hours=1, minutes=5)),
    ]
    assert [p["level_m"] for p in serie] == [1.1, 1.2]


def test_serie_rada_resta_tale_e_quale(monkeypatch, tmp_path, con):
    base = _ora_esatta()
    # fonti snapshot: una lettura l'ora -> nessun collasso
    con.executemany(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        [("ve", "V1", "Stazione Ve", 45.5, 12.5)],
    )
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("ve", "V1", _ts(base + timedelta(minutes=15)), 3.0),
         ("ve", "V1", _ts(base + timedelta(hours=1, minutes=15)), 3.1)],
    )
    monkeypatch.setattr(sitejson, "DATA_DIR", tmp_path)
    sitejson.build(con)

    out = json.loads((tmp_path / "stations.json").read_text())
    serie = _stazione_con_serie(out["stazioni"], "V1")["serie"]
    assert len(serie) == 2
    assert [p["level_m"] for p in serie] == [3.0, 3.1]


def test_punti_nella_stessa_ora_di_fonti_rade_collassano_comunque(monkeypatch, tmp_path, con):
    base = _ora_esatta()
    # due snapshot nella stessa ora (es. harvest dei due cron :13/:43):
    # vale la regola per tutti — resta l'ultimo
    con.executemany(
        "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
        [("ve", "V2", "Stazione Ve 2", 45.6, 12.6)],
    )
    con.executemany(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        [("ve", "V2", _ts(base + timedelta(minutes=10)), 2.0),
         ("ve", "V2", _ts(base + timedelta(minutes=40)), 2.5)],
    )
    monkeypatch.setattr(sitejson, "DATA_DIR", tmp_path)
    sitejson.build(con)

    out = json.loads((tmp_path / "stations.json").read_text())
    serie = _stazione_con_serie(out["stazioni"], "V2")["serie"]
    assert len(serie) == 1
    assert serie[0]["level_m"] == 2.5
    assert serie[0]["ts"] == _ts(base + timedelta(minutes=40))
