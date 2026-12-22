"""Golden test del connector Lombardia su risposte Socrata salvate.

L'endpoint live ("Dati sensori meteo") serve i sensori interlacciati e
DESC: l'harvest deve dedup tenendo il primo (l'ultimo trasmesso); il
catch-up scrive solo la griglia oraria. 'data' e' ora locale invernale.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import connectors.lom_arpa as lom_mod
from connectors.lom_arpa import LomArpa

FIXTURE = Path(__file__).parent / "fixtures"


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _FakeSession:
    """Instrada per URL: anagrafica e live restituiscono le fixture.
    Il server Socrata filtra il range data>'...' dentro $where: qui si
    simula la stessa cosa (e si ignora la lista idsensore: la fixture
    contiene solo i nostri 4 sensori)."""

    def __init__(self):
        self.calls: list[tuple] = []

    def get(self, url, timeout=None, params=None):
        self.calls.append((url, params))
        if url == lom_mod.ANAGRAFICA_URL:
            return _FakeResp(json.loads((FIXTURE / "lom_nf78_anagrafica.json").read_text()))
        if url == lom_mod.LIVE_URL:
            righe = json.loads((FIXTURE / "lom_i95f_live.json").read_text())
            where = (params or {}).get("$where", "")
            if "data>'" in where:
                da = where.split("data>'")[1].split("'")[0]
                righe = [r for r in righe if r["data"] > da]
            return _FakeResp(righe)
        raise AssertionError(f"URL inattesa: {url}")


class _Ora(datetime):
    """L'orologio del test: 22/12 13:30 UTC = 14:30 CET, dentro la
    finestra di 3h delle letture della fixture (13:10 CET)."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 22, 13, 30, tzinfo=tz)


def _connector(monkeypatch):
    monkeypatch.setattr(lom_mod, "datetime", _Ora)
    conn = LomArpa()
    conn.session = _FakeSession()
    return conn


def test_harvest_parse_risposta_reale(con, monkeypatch):
    conn = _connector(monkeypatch)
    h = conn.harvest(con)

    # 5 sensori censiti, 3 con livello (Spriana e' in pausa: niente righe
    # nella finestra; Lodi non e' nella fixture live)
    assert len(h.stations) == 5
    assert len(h.readings) == 3

    staz = {s.station_id: s for s in h.stations}
    # cm -> m: 216 cm = 2.16 m; -40 cm = -0.40 m (zero locale sotto il mare)
    letture = {r.station_id: r for r in h.readings}
    assert abs(letture["3062"].level_m - 2.16) < 1e-9
    assert abs(letture["8129"].level_m - -0.40) < 1e-9
    assert "15" not in letture


def test_harvest_dedup_ultima_lettura_e_fuso(con, monkeypatch):
    conn = _connector(monkeypatch)
    h = conn.harvest(con)
    miorina = next(r for r in h.readings if r.station_id == "3062")
    # nel feed DESC 3062 appare a 13:00, 12:50, 12:40 (ora locale CET):
    # si tiene la 13:00 = 12:00 UTC (inverno, +1)
    assert miorina.ts.strftime("%Y-%m-%dT%H:%M:%SZ") == "2026-12-22T12:00:00Z"


def test_fuori_region_e_lago(con, monkeypatch):
    conn = _connector(monkeypatch)
    h = conn.harvest(con)
    staz = {s.station_id: s for s in h.stations}
    # Isola Sant'Antonio e' il Po piemontese ripubblicato da ARPA Lombardia
    assert staz["8129"].regione == "Piemonte"
    assert staz["3062"].regione is None      # default: regione della fonte
    # l'imbarcadero di Bosisio (lago di Annone) legge la quota del lago
    assert staz["14170"].kind == "lago_diga"
    assert staz["3062"].kind == "fiume"


def test_soglie_dgr_assegnate(con, monkeypatch):
    """Le soglie arrivano dal file versionato (Allegato 4 DGR XI/4114/2020),
    non dall'API: il connector le abbina per idsensore alla creazione."""
    conn = _connector(monkeypatch)
    h = conn.harvest(con)
    staz = {s.station_id: s for s in h.stations}
    # Lodi: soglia1 = 0.0 legittima (al livello dello zero idrometrico),
    # 1.2 e 2.0 m s.z.i. nell'Allegato 4
    lodi = staz["8114"]
    assert (lodi.soglia1, lodi.soglia2, lodi.soglia3) == (0.0, 1.2, 2.0)
    # il sensore fuori dal file resta senza soglie
    assert staz["15"].soglia1 is None
    assert "soglie DGR" in h.notes


def test_catch_up_griglia_oraria_idempotente(con, monkeypatch):
    conn = _connector(monkeypatch)
    h = conn.harvest(con)
    for s in h.stations:
        con.execute(
            "INSERT INTO stations (source, station_id, name, lat, lon) VALUES (?,?,?,?,?)",
            (s.source, s.station_id, s.name, s.lat, s.lon),
        )
    # una lettura vecchia nel db: la finestra fissa 24h la copre comunque
    con.execute(
        "INSERT INTO readings (source, station_id, ts, level_m) VALUES (?,?,?,?)",
        ("lom", "3062", "2026-12-21T13:00:00Z", 2.0),
    )

    conn.catch_up(con)
    # slot :00 nel range (fixture fino a 3h prima dell'orologio del test):
    # 3062@13:00 locale(12:00Z), 14170@13:00, 8129@12:00. Le 13:10/12:50/
    # 12:40 non sono griglia; il 20/12 di Spriana e' oltre la finestra 24h
    righe = con.execute(
        "SELECT station_id, ts, level_m FROM readings WHERE source='lom' "
        "AND ts > '2026-12-22T00:00:00Z' ORDER BY ts").fetchall()
    scritte = [(r["station_id"], r["ts"]) for r in righe]
    assert scritte == [("8129", "2026-12-22T11:00:00Z"),
                      ("14170", "2026-12-22T12:00:00Z"),
                      ("3062", "2026-12-22T12:00:00Z")]

    # il secondo giro non riscrive niente (insert idempotente)
    assert conn.catch_up(con) == 0
