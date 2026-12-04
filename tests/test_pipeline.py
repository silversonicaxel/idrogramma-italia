"""Autonomia per fonte del comando harvest.

Actions schedula le regioni separatamente (harvest er-ve / harvest-tos):
questi test bloccano le garanzie che lo rendono sicuro — si girano solo
le fonti richieste e una fonte che fallisce finisce in sources_health
senza fermare le altre.
"""
import sqlite3

import pipeline
from connectors.base import Harvest


def _patch(monkeypatch, errori=frozenset()):
    """Connector finti per er/ve/tos e db bypassato (nessuna scrittura).

    Ritorna (girate, salute): le fonti effettivamente harvestate e le
    segnalazioni raccolte da save_health.
    """
    girate: list[str] = []
    salute: list[tuple] = []

    def _connector(source_id):
        class _Conn:
            def harvest(self, con):
                girate.append(source_id)
                if source_id in errori:
                    raise RuntimeError(f"{source_id}: fonte rotta")
                return Harvest(stations=[], readings=[], notes="")

        return _Conn

    monkeypatch.setattr(
        pipeline, "REGISTRY", {s: _connector(s) for s in ("er", "ve", "tos")}
    )
    monkeypatch.setattr(
        pipeline.db, "connect", lambda path=None: sqlite3.connect(":memory:")
    )
    monkeypatch.setattr(pipeline.db, "save_harvest", lambda con, harvest: 0)
    monkeypatch.setattr(
        pipeline.db,
        "save_health",
        lambda con, source_id, ok, n_readings=0, error=None: salute.append(
            (source_id, ok, error)
        ),
    )
    return girate, salute


def test_harvest_gira_solo_le_fonti_richieste(monkeypatch):
    girate, salute = _patch(monkeypatch)
    pipeline.harvest(["er", "ve"])
    assert girate == ["er", "ve"]            # tos non e' stata toccata
    assert [s for s, _, _ in salute] == ["er", "ve"]


def test_fonte_rotta_non_ferma_le_altre(monkeypatch):
    girate, salute = _patch(monkeypatch, errori={"ve"})
    pipeline.harvest(["er", "ve", "tos"])
    assert girate == ["er", "ve", "tos"]     # tutte sono state tentate
    per_fonte = {s: (ok, err) for s, ok, err in salute}
    assert per_fonte["er"] == (True, None)
    assert per_fonte["tos"] == (True, None)
    assert per_fonte["ve"][0] is False
    assert "rotta" in per_fonte["ve"][1]
