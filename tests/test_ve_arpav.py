"""Golden test del connector Veneto su risposta reale salvata.

Quando ARPAV cambia il formato, questo fallisce prima della pipeline:
aggiornare la fixture con cura e verificare cosa cambia davvero.

Le soglie arrivano da un walk dei feed XML per-stazione (anagrafica
stazioni_idro.xml + 0333.xml ecc.): le fixture XML sono pezzi veri dei
feed, troncate ai primi DATI per restare leggere.
"""
import json
from pathlib import Path

import requests

from connectors.ve_arpav import VeArpav

FIXTURE = Path(__file__).parent / "fixtures" / "ve_meteo_meteogrammilivello.json"
XML_DIR = Path(__file__).parent / "fixtures"


class _FakeResp:
    def __init__(self, content: bytes = b"", data=None):
        self.content = content
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return {"data": self._data or json.loads(FIXTURE.read_text())["data"]}


class _RoutingSession:
    """Sessione che instrada per URL esatto (fixture XML) o prefisso (REST)."""

    def __init__(self, url2resp):
        self.url2resp = url2resp
        self.calls: list[str] = []

    def get(self, url, timeout):
        self.calls.append(url)
        for pref, resp in self.url2resp.items():
            if url == pref or url.startswith(pref + "?"):
                return resp
        raise AssertionError(f"URL inattesa: {url}")


def _harvest_da_fixture(con):
    conn = VeArpav()
    conn.session = requests.Session()
    conn.session.get = lambda url, timeout: _FakeResp()   # niente rete nei test
    data = conn.session.get(None, None).json()["data"]
    return data, conn.harvest(con)


def test_parse_risposta_reale(con):
    data, h = _harvest_da_fixture(con)
    assert len(h.stations) == len(data)
    assert len(h.readings) == sum(1 for r in data if r["livello"] is not None)
    assert all(r.level_m is not None for r in h.readings)


def test_coordinate_e_ids(con):
    data, h = _harvest_da_fixture(con)
    malcontenta = next(s for s in h.stations if s.name == "A7P - Malcontenta")
    raw = next(r for r in data if r["nome_stazione"] == "A7P - Malcontenta")
    assert malcontenta.station_id == str(raw["codseqst"])
    assert abs(malcontenta.lat - raw["latitudine"]) < 1e-9
    assert abs(malcontenta.lon - raw["longitudine"]) < 1e-9
    assert 44 < malcontenta.lat < 47 and 10 < malcontenta.lon < 14   # sanity: nel Veneto


def test_ora_locale_diventa_utc(con):
    data, h = _harvest_da_fixture(con)
    raw = next(r for r in data if r["nome_stazione"] == "A7P - Malcontenta")
    lettura = next(r for r in h.readings if r.station_id == str(raw["codseqst"]))
    # dataora "2026-11-17T07:00:00" e' ora Europe/Rome (CET, +1) -> 06:00Z
    assert lettura.ts.strftime("%Y-%m-%dT%H:%M:%SZ") == "2026-11-17T06:00:00Z"


def test_livelli_negativi_riferiti_zero_locale(con):
    _, h = _harvest_da_fixture(con)
    # diversi zero locali veneti sono sotto il livello del mare (es. Adige a Badia Polesine)
    assert any(r.level_m < 0 for r in h.readings)


# -- soglie dai feed XML ---------------------------------------------------------

import connectors.ve_arpav as ve_mod
from core import db


def _session_con_soglie(rest_data=None):
    """REST + anagrafica + 3 XML per-stazione (333 e 284 hanno guardie,
    6 no), come il walk vero."""
    urls = {
        ve_mod.FEED_URL: _FakeResp(data=rest_data),
        ve_mod.ANAGRAFICA_URL: _FakeResp((XML_DIR / "ve_stazioni_idro.xml").read_bytes()),
    }
    for f in ("0333", "0284", "0006"):
        urls[ve_mod.XML_BASE + f"{f}.xml"] = _FakeResp(
            (XML_DIR / f"ve_{f}.xml").read_bytes()
        )
    return _RoutingSession(urls)


def test_walk_assegna_le_guardie(con, monkeypatch):
    monkeypatch.setattr(ve_mod.time, "sleep", lambda s: None)   # niente pause
    conn = VeArpav()
    conn.session = _session_con_soglie()
    h = conn.harvest(con)

    def staz(sid):
        return next(s for s in h.stations if s.station_id == sid)

    # Bacchiglione a Vicenza (IDSTAZ 333): GUARDIA1/2/3 -> soglie 1/2/3
    vicenza = staz("300001787")
    assert (vicenza.soglia1, vicenza.soglia2, vicenza.soglia3) == (3.0, 4.6, 5.4)
    # Adige a Boara Pisani (284): gialla = 0.0, zero LEGITTIMO, non None
    boara = staz("300001723")
    assert (boara.soglia1, boara.soglia2, boara.soglia3) == (0.0, 1.5, 3.0)
    # Cordevole a Saviner (6): nessuna guardia -> soglie None, ma il
    # sensore ufficiale (primo LIVIDRO) resta in cache per il dedup
    saviner = staz("300000161")
    assert saviner.soglia1 is None
    r = con.execute(
        "SELECT sensore FROM soglie_cache WHERE station_id='300000161'"
    ).fetchone()
    assert r["sensore"] == "Livello idrometrico 3"
    # le stazioni fuori anagrafica restano senza soglie, il resto e' integro
    assert len(h.stations) == 120 and "soglie: 2/120" in h.notes


def test_sensore_ufficiale_vince_sul_duplicato(con, monkeypatch):
    """Boara Pisani puo' arrivare due volte nel feed: la sonda sballata
    ("Livello idrometrico 1", -16 m) accanto all'ufficiale "a pressione".
    Si tiene la riga del sensore ufficiale visto nei XML, non la prima."""
    monkeypatch.setattr(ve_mod.time, "sleep", lambda s: None)
    data = json.loads(FIXTURE.read_text())["data"]
    ufficiale = next(r for r in data if r["nome_stazione"] == "Adige a Boara Pisani")
    sballata = dict(ufficiale) | {"nome_sensore": "Livello idrometrico 1",
                                  "livello": -16.77}
    feed = [sballata, ufficiale] + [r for r in data if r is not ufficiale]

    conn = VeArpav()
    conn.session = _session_con_soglie(rest_data=feed)
    h = conn.harvest(con)

    boara = [s for s in h.stations if s.station_id == "300001723"]
    assert len(boara) == 1
    assert (boara[0].soglia1, boara[0].soglia2) == (0.0, 1.5)
    lettura = next(r for r in h.readings if r.station_id == "300001723")
    assert lettura.level_m == ufficiale["livello"]   # -3.77, non -16.77


def test_walk_una_volta_al_giorno(con, monkeypatch):
    """Dopo il walk il cache serve per 24h: nessuna nuova richiesta XML."""
    monkeypatch.setattr(ve_mod.time, "sleep", lambda s: None)
    conn = VeArpav()
    conn.session = _session_con_soglie()
    h1 = conn.harvest(con)
    db.save_harvest(con, h1)

    conn2 = VeArpav()
    conn2.session = _session_con_soglie()
    h2 = conn2.harvest(con)
    assert len(conn2.session.calls) == 1   # solo la REST, zero XML
    vicenza = next(s for s in h2.stations if s.station_id == "300001787")
    assert (vicenza.soglia1, vicenza.soglia2) == (3.0, 4.6)

    # cache piu' vecchio di un giorno -> si rifa' il walk
    con.execute("UPDATE soglie_cache SET ts='2020-01-01T00:00:00Z'")
    con.commit()
    conn3 = VeArpav()
    conn3.session = _session_con_soglie()
    conn3.harvest(con)
    assert len(conn3.session.calls) == 1 + 1 + 3   # REST + anagrafica + 3 XML


def test_walk_fallito_non_blocca_i_livelli(con, monkeypatch):
    """XML irraggiungibile: le letture arrivano comunque e il cache non
    si sporca (il walk si ritenta alla prossima run)."""
    monkeypatch.setattr(ve_mod.time, "sleep", lambda s: None)
    session = _RoutingSession({ve_mod.FEED_URL: _FakeResp()})
    conn = VeArpav()
    conn.session = session
    h = conn.harvest(con)
    assert len(h.readings) > 0
    assert "soglie non recuperate" in h.notes
    assert con.execute("SELECT COUNT(*) FROM soglie_cache").fetchone()[0] == 0
