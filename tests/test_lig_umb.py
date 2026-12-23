"""Golden test dei connector Liguria (OMIRL) e Umbria (Servizio Idrografico).

Liguria: /stations/Idro con lat/lon e ultimo valore (m, refDate ora
locale); storico CSV senza header a passo 15', solo griglia oraria.
Umbria: CSV giornaliero media/min/max precompattato in readings_daily.
"""
from datetime import datetime, timezone
from pathlib import Path

import connectors.lig_omirl as lig_mod
import connectors.umb_idrografico as umb_mod
from connectors.lig_omirl import LigOmirl
from connectors.umb_idrografico import UmbIdrografico

FIXTURE = Path(__file__).parent / "fixtures"


class _FakeResp:
    def __init__(self, payload=None, text=""):
        self._payload = payload
        self.text = text

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _RoutingSession:
    """Instrada per URL: le due fonti lig e le fixture umb."""

    def __init__(self, url2resp):
        self.url2resp = url2resp

    def get(self, url, timeout=None):
        for pref, resp in self.url2resp.items():
            if url == pref:
                return resp
        raise AssertionError(f"URL inattesa: {url}")


def _session_lig():
    import json

    return _RoutingSession({
        lig_mod.STAZIONI_URL: _FakeResp(
            json.loads((FIXTURE / "lig_stations_idro.json").read_text())),
        lig_mod.CSV_URL.format(code="VZSAL"): _FakeResp(
            text=(FIXTURE / "lig_csv_vzsal.csv").read_text()),
    })


def test_lig_harvest_parse_e_fuso(con):
    conn = LigOmirl()
    conn.session = _session_lig()
    h = conn.harvest(con)

    # 3 stazioni nel feed, 2 con livello (Murialdo muta: value None)
    assert len(h.stations) == 3
    assert len(h.readings) == 2
    letture = {r.station_id: r for r in h.readings}
    # refDate e' ora locale: 21:45 CET d'inverno = 20:45 UTC
    assert letture["LAMAC"].ts.strftime("%Y-%m-%dT%H:%M:%SZ") == \
        "2026-12-23T20:45:00Z"
    assert abs(letture["LAMAC"].level_m - -0.96) < 1e-9
    # VZSAL e' una stazione REALE del feed congelata da gennaio 2026:
    # il connettore la mostra cosi' com'e', il ts dice la verita'
    assert letture["VZSAL"].ts.strftime("%Y-%m-%d") == "2026-01-29"
    staz = {s.station_id: s for s in h.stations}
    assert staz["VZSAL"].name == "Vezzano Ligure - Saliceti"
    assert staz["MURIA"].kind == "fiume"


def test_lig_catch_up_griglia_oraria(con):
    conn = LigOmirl()
    conn.session = _session_lig()
    h = conn.harvest(con)
    for s in h.stations:
        con.execute(
            "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
            (s.source, s.station_id, s.name, s.lat, s.lon),
        )
    n = conn.catch_up(con)
    # solo gli slot :00 con valore: 21:00 (e non 21:15/21:30/21:45 vuoto)
    assert n == 1
    r = con.execute(
        "SELECT ts, level_m FROM readings WHERE source='lig' AND "
        "station_id='VZSAL' ORDER BY ts DESC").fetchone()
    assert r["ts"] == "2026-12-23T20:00:00Z"   # 21:00 CET
    assert abs(r["level_m"] - 1.80) < 1e-9


class _OraInverno(datetime):
    """Il test umb usa dati di dicembre: ora locale = CET."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 5, 10, tzinfo=tz)


def test_umb_harvest_precompatta_e_classifica(con, monkeypatch):
    monkeypatch.setattr(umb_mod, "datetime", _OraInverno)
    conn = UmbIdrografico()
    conn.session = _RoutingSession({
        umb_mod.CSV_URL: _FakeResp(text=(FIXTURE / "umb_livelli.csv").read_text()),
    })
    h = conn.harvest(con)

    # 2 sensori idrometro (il termometro finto e' fuori), 1 riga NA saltata
    assert len(h.stations) == 2
    assert not any(s.station_id == "99" for s in h.stations)
    staz = {s.station_id: s for s in h.stations}
    # il pontile del Trasimeno e' lago, il Tevere no
    assert staz["13207"].kind == "lago_diga"
    assert staz["12880"].kind == "fiume"

    # lo storico finisce in readings_daily (3 giorni con dato)
    daily = con.execute(
        "SELECT day, media, minimo, massimo FROM readings_daily "
        "WHERE source='umb' AND station_id='12880' ORDER BY day").fetchall()
    assert [r["day"] for r in daily] == ["2026-11-30", "2026-12-01"]
    assert abs(daily[0]["media"] - 0.45) < 1e-9

    # readings: gli ultimi 7 giorni (limite = 5/12 - 7 = 28/11: il 30/11
    # rientra), mezzogiorno Roma d'inverno = 11:00 UTC
    ts_letture = sorted(
        (r.station_id, r.ts.strftime("%Y-%m-%dT%H:%M:%SZ")) for r in h.readings)
    assert ts_letture == [("12880", "2026-11-30T11:00:00Z"),
                          ("12880", "2026-12-01T11:00:00Z"),
                          ("13207", "2026-12-01T11:00:00Z")]
