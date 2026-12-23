"""Liguria — OMIRL, l'osservatorio idrometeo regionale (API REST aperta).

La Regione pubblica i dati osservati su omirl.regione.liguria.it: un'app
AngularJS NON minificata, API senza chiavi ne' cookie (scoperta 23/12
dai sorgenti js/services). Il dominio storico cfmeteo non risolve e
l'ARPAL e' una SPA: OMIRL e' la fonte.

Endpoint usati:
  - /Omirl/rest/stations/Idro: 60 idrometri con lat/lon e ULTIMO valore
    (value in metri, refDate ora locale senza offset: Europe/Rome);
    il portale si rinfresca ogni 60s, i dati viaggiano a 15 minuti;
  - /Omirl/rest/charts/csv/{shortCode}/Idro: storico ~15 giorni a
    passo 15', CSV senza header: 'gg/mm/aaaa HH:MM;livello;', ora
    locale, slot vuoto = riga con valore mancante (da saltare).

Nessuna stazione fuori regione (Pontremoli/Fivizzano/Villafranca in
Lunigiana sono in provincia di Massa: il "(Rete Toscana)" nel nome di
S.Giustina e' solo l'etichetta della rete di provenienza).

Il CSV storico ritorna 500 per le stazioni congelate (VZSAL ferma a
gennaio 2026, LICCN): il rolling di 15 giorni non ha piu' i loro dati.
Il catch-up le salta senza rompersi: il pallino resta col valore del
feed, il grafico senza serie. La verita' del ts e' l'unica onesta.

Nessuna soglia esposta: niente in OMIRL (verificato nel JS: il pannello
stazione mostra solo il grafico), resta None finche' il CFMI Liguria
non pubblicherà qualcosa di strutturato.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from core import db
from .base import Connector, Harvest, Reading, Station, classifica_stazione

BASE = "https://omirl.regione.liguria.it/Omirl/rest"
STAZIONI_URL = f"{BASE}/stations/Idro"
CSV_URL = f"{BASE}/charts/csv/{{code}}/Idro"

ROMEO_TZ = ZoneInfo("Europe/Rome")   # refDate e il CSV non portano offset


class LigOmirl(Connector):
    source_id = "lig"
    region = "Liguria"

    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()

    def harvest(self, con: sqlite3.Connection) -> Harvest:
        resp = self.session.get(STAZIONI_URL, timeout=30)
        resp.raise_for_status()
        stazioni = resp.json()

        stations, readings = [], []
        for s in stazioni:
            stations.append(
                Station(
                    source=self.source_id,
                    station_id=s["shortCode"],
                    name=s["name"],
                    lat=float(s["lat"]),
                    lon=float(s["lon"]),
                    kind=classifica_stazione(s["name"]),
                )
            )
            # stazione muta al momento del feed: resta censita, la lettura no
            if s.get("value") is None or not s.get("refDate"):
                continue
            ts = datetime.fromisoformat(s["refDate"]).replace(tzinfo=ROMEO_TZ)
            readings.append(
                Reading(
                    source=self.source_id,
                    station_id=s["shortCode"],
                    ts=ts.astimezone(ZoneInfo("UTC")),
                    level_m=float(s["value"]),
                )
            )

        return Harvest(
            stations=stations,
            readings=readings,
            notes=f"{len(stazioni)} idrometri, {len(readings)} con livello",
        )

    def catch_up(self, con: sqlite3.Connection) -> int:
        """Riversa la serie oraria (slot :00) degli ultimi ~15 giorni,
        una richiesta CSV per stazione: idempotente come ER/TOS."""
        ids = [r[0] for r in con.execute(
            "SELECT station_id FROM stations WHERE source=?", (self.source_id,)
        )]
        if not ids:
            return 0
        letture = []
        errori = 0
        for code in ids:
            try:
                resp = self.session.get(CSV_URL.format(code=code), timeout=30)
                resp.raise_for_status()
            except Exception:
                errori += 1
                continue
            for riga in resp.text.splitlines():
                if not riga:
                    continue
                data, valore, *_ = riga.split(";")
                # la riga 'gg/mm/aaaa HH:MM;' e' uno slot senza dato: il
                # secondo campo resta vuoto, gia' scartato qui sotto
                if not valore or data[14:16] != "00":
                    continue   # solo la griglia oraria: il sito mostra 1 punto/h
                ts = datetime.strptime(data, "%d/%m/%Y %H:%M").replace(
                    tzinfo=ROMEO_TZ)
                letture.append((
                    code,
                    ts.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    float(valore),
                ))
        if errori:
            print(f"catch-up lig: {errori} stazioni CSV fallite (saltate)")
        inserite = db.insert_letture(con, self.source_id, letture)
        con.commit()
        return inserite
