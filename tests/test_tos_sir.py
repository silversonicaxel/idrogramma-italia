"""Golden test del connector Toscana su risposte reali salvate.

Quando SIR cambia formato, questo fallisce prima della pipeline:
aggiornare la fixture con cura e verificare cosa cambia davvero.

Qui si testa anche la rotazione a fette (libro station_polls + budget
di tempo): e' il comportamento che tiene il harvest sotto il rate
limit dell'endpoint station (~1 richiesta/90s, 429 oltre).
"""
import json
from collections import Counter
from pathlib import Path

import connectors.tos_sir as tos_sir
from connectors.tos_sir import MAX_TENTATIVI, TosSir

FIXTURE_LIST = Path(__file__).parent / "fixtures" / "tos_list.json"
FIXTURE_STATION = Path(__file__).parent / "fixtures" / "tos_station.json"


def _ids_ordinati() -> list[str]:
    feats = json.loads(FIXTURE_LIST.read_text())
    return sorted(f["IDStazione"] for f in feats)


class _FakeResp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _FakeSession:
    """Serve la lista e i dettagli; registra l'ordine delle chiamate.
    `persistenti`: stazioni che rispondono sempre 429 (saltate ma ruotate)."""

    def __init__(self, persistenti=frozenset()):
        self.chiamate: list[str] = []
        self.tentativi: Counter = Counter()
        self._features = {"features": json.loads(FIXTURE_LIST.read_text())}
        self._dettaglio = json.loads(FIXTURE_STATION.read_text())
        self._persistenti = persistenti

    def get(self, url, params=None, timeout=None):
        if params["action"] == "list":
            self.chiamate.append("list")
            return _FakeResp(200, self._features)
        sid = params["id"]
        self.chiamate.append(sid)
        self.tentativi[sid] += 1
        if sid in self._persistenti:
            return _FakeResp(429, None)
        return _FakeResp(200, self._dettaglio)


class _Orologio:
    """monotonic() finto: ogni lettura avanza di `passo` secondi.

    Cosi' il budget di tempo della rotazione si testa in millisecondi
    reali: 30s a stazione = una stazione per check del budget.
    """

    def __init__(self, passo=30.0):
        self.t = 0.0
        self.passo = passo

    def __call__(self):
        valore = self.t
        self.t += self.passo
        return valore


def _harvest_fake(monkeypatch, con, session, budget_sec):
    monkeypatch.setattr(tos_sir.time, "sleep", lambda s: None)
    monkeypatch.setattr(tos_sir.time, "monotonic", _Orologio())
    conn = TosSir()
    conn.session = session
    return conn.harvest(con, budget_sec=budget_sec)


def _libro(con) -> list[str]:
    return [sid for (sid,) in con.execute("SELECT station_id FROM station_polls")]


def test_parse_lista_e_rotazione_completa(monkeypatch, con):
    h = _harvest_fake(monkeypatch, con, _FakeSession(), budget_sec=10_000)
    assert len(h.stations) == 195
    assert len(h.readings) == 195          # il fake risponde sempre con la fixture
    assert "195/195" in h.notes
    assert len(_libro(con)) == 195


def test_ora_locale_diventa_utc(monkeypatch, con):
    h = _harvest_fake(monkeypatch, con, _FakeSession(), budget_sec=10_000)
    r = h.readings[0]
    # fixture: "26/11/2026 08:45:00" e' ora Europe/Rome (CET, +1) -> 07:45Z
    assert r.ts.strftime("%Y-%m-%dT%H:%M:%SZ") == "2026-11-26T07:45:00Z"
    assert abs(r.level_m - 0.47) < 1e-9


def test_budget_taglia_la_fetta_e_il_censimento_resta_intero(monkeypatch, con):
    h = _harvest_fake(monkeypatch, con, _FakeSession(), budget_sec=100)  # 3 stazioni
    assert len(h.stations) == 195
    assert len(h.readings) == 3
    assert "3/195" in h.notes
    assert len(_libro(con)) == 3


def test_rotazione_riparte_da_dove_era_restata(monkeypatch, con):
    ids = _ids_ordinati()
    _harvest_fake(monkeypatch, con, _FakeSession(), budget_sec=100)   # prima fetta
    assert _libro(con) == ids[:3]
    s2 = _FakeSession()
    _harvest_fake(monkeypatch, con, s2, budget_sec=100)               # seconda fetta
    assert _libro(con) == ids[:6]
    # dopo la lista, le chiamate riprendono esattamente dalle 3 non ancora girate
    assert s2.chiamate == ["list"] + ids[3:6]


def test_mai_interrogate_prima_poi_le_piu_vecchie(monkeypatch, con):
    ids = _ids_ordinati()
    vecchia, recente = ids[0], ids[1]     # nel libro da ieri / da oggi
    con.executemany(
        "INSERT INTO station_polls (source, station_id, last_poll) VALUES (?,?,?)",
        [("tos", vecchia, "2026-11-25T00:00:00Z"),
         ("tos", recente, "2026-11-26T08:00:00Z")],
    )
    s = _FakeSession()
    _harvest_fake(monkeypatch, con, s, budget_sec=10_000)
    atteso = ["list"] + [i for i in ids if i not in (vecchia, recente)] + [vecchia, recente]
    assert s.chiamate == atteso


def test_429_persistente_stazione_saltata_ma_ruotata(monkeypatch, con):
    ids = _ids_ordinati()
    guasta = ids[0]
    s = _FakeSession(persistenti={guasta})
    h = _harvest_fake(monkeypatch, con, s, budget_sec=10_000)
    # ha provato MAX_TENTATIVI volte e poi l'ha saltata...
    assert s.tentativi[guasta] == MAX_TENTATIVI
    assert guasta not in {r.station_id for r in h.readings}
    assert len(h.readings) == 194
    # ...ma la rotazione avanza lo stesso: nel libro c'e' anche lei,
    # altrimenti la coda si incarterebbe sempre sulla stessa stazione
    assert guasta in _libro(con)
    assert len(_libro(con)) == 195
