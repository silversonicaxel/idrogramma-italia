"""Toscana — SIR (Sistema Informativo Regionale Ambientale), rete idrometrica.

API del portale sir.toscana.it, scoperta dal traffico della pagina
/idrometria-pub (non documentata pubblicamente):
  - lista stazioni: monitoraggio/actions.php?action=list&type_gauge=idro
    -> GeoJSON con le ~195 stazioni idrometriche (feature PIATTE:
    IDStazione "TOS...", Nome, Lat/Lon come stringhe, Provincia, Fiume)
  - letture: monitoraggio/actions.php?action=station&id=TOS...
    -> gruppi per sensore; per le idrometriche c'e' il gruppo "idro":
       {"date": "20/11/2026 23:30:00", "value": "0.31"} — dataora locale
       italiana (Europe/Rome) senza offset, valore come stringa
  - nginx limita l'endpoint station a ~1 richiesta ogni ~90s con un 429
    senza Retry-After (misurato nov 2026; vale da qualunque IP, non solo
    dai runner Actions). Uno sweep completo di 195 stazioni costa ore:
    per questo l'harvest lavora a fette — a ogni run interroga le
    stazioni piu' vecchie del libro station_polls e si ferma al budget
    di tempo BUDGET_SEC (< cadenza harvest di 30'). Col cron di 30' la
    rete resta coperta in ~7h; se SIR allenta il limite le richieste
    passano a distanza di PAUSA_BASE e una sola run copre tutto.
  - nessun endpoint storico pubblico trovato -> nessun catch_up (il
    valore del dettaglio e' solo l'ultimo snapshot orario di ARPAV/CFR)
  - soglie non esposte -> None. Verificato 22/12 esaustivamente: niente
    soglie nel portale SIR (grafico = PNG server-side), niente nel CMS
    gemello cfr.toscana.it (actions.php = solo list/station, la legenda
    "Livello 1/2" e' orfana, il parametro rt=1 e' ignorato), niente in
    open data (dati.toscana.it). Le soglie CFR esistono solo nei PDF dei
    piani comunali: non manutenibili, resta None finche' il CFR non le
    pubblica in formato strutturato;
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from core import db
from .base import Connector, Harvest, Reading, Station, classifica_stazione

FEED_URL = "https://www.sir.toscana.it/monitoraggio/actions.php"
ROMEO_TZ = ZoneInfo("Europe/Rome")   # il feed non porta l'offset
PAUSA_BASE = 2.0                     # pausa tra stazioni quando non limitati (s)
ATTESA_429 = 75                      # attesa dopo un 429: finestra di recupero ~90s (s)
MAX_TENTATIVI = 3                    # richieste per stazione prima di saltarla
BUDGET_SEC = 20 * 60                 # tempo di polling per run (< cron di 30')


class TosSir(Connector):
    source_id = "tos"
    region = "Toscana"

    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()

    def _lista_stazioni(self) -> list[dict]:
        resp = None
        for attesa in (0, 15, 30, 45, 60):  # list e' l'endpoint piu' limitato
            if attesa:
                time.sleep(attesa)
            resp = self.session.get(
                FEED_URL, params={"action": "list", "type_gauge": "idro"}, timeout=30
            )
            if resp.status_code != 429:
                break
        resp.raise_for_status()
        return resp.json()["features"]

    def _dettaglio(self, sid: str) -> dict | None:
        """Ultimo snapshot della stazione, con retry morbido sul 429.

        Ritorna il json del dettaglio oppure None se SIR continua a
        limitare: la stazione salta ma la rotazione avanza comunque
        (il libro viene aggiornato dal chiamante).
        """
        resp = None
        for tentativo in range(MAX_TENTATIVI):
            resp = self.session.get(
                FEED_URL, params={"action": "station", "id": sid}, timeout=30
            )
            if resp.status_code != 429:
                break
            if tentativo < MAX_TENTATIVI - 1:
                time.sleep(ATTESA_429)
        try:
            resp.raise_for_status()
        except Exception:
            return None
        return resp.json()

    def harvest(
        self, con: sqlite3.Connection, budget_sec: float | None = None
    ) -> Harvest:
        feats = self._lista_stazioni()

        stations: list[Station] = []
        for feat in feats:
            sid = feat["IDStazione"]
            stations.append(
                Station(
                    source=self.source_id,
                    station_id=sid,
                    name=feat.get("Nome") or f"stazione {sid}",
                    lat=float(feat["Lat"]),
                    lon=float(feat["Lon"]),
                    kind=classifica_stazione(feat.get("Nome") or ""),
                )
            )

        # rotazione: prima le mai interrogate (per id, deterministico),
        # poi la fetta piu' vecchia del libro
        ultimo = {r[0]: r[1] for r in con.execute(
            "SELECT station_id, last_poll FROM station_polls WHERE source=?",
            (self.source_id,),
        )}
        da_interrogare = sorted(
            (s.station_id for s in stations),
            key=lambda sid: (ultimo.get(sid) is not None, ultimo.get(sid) or "", sid),
        )

        budget = budget_sec if budget_sec is not None else BUDGET_SEC
        t0 = time.monotonic()
        tentate: list[str] = []
        readings: list[Reading] = []
        errori = 0
        for sid in da_interrogare:
            if time.monotonic() - t0 >= budget:
                break
            time.sleep(PAUSA_BASE)
            tentate.append(sid)
            det = self._dettaglio(sid)
            if det is None:
                errori += 1
                continue
            idro = det.get("idro")
            if not idro or idro.get("value") in (None, "", "-"):
                continue
            ts = datetime.strptime(idro["date"], "%d/%m/%Y %H:%M:%S").replace(
                tzinfo=ROMEO_TZ
            )
            readings.append(
                Reading(
                    source=self.source_id,
                    station_id=sid,
                    ts=ts.astimezone(ZoneInfo("UTC")),
                    level_m=float(idro["value"]),
                )
            )

        # ogni stazione tentata entra nel libro, con o senza lettura:
        # altrimenti le mute (o le 429 persistenti) farebbero girare la
        # rotazione sempre sulla stessa testa di coda
        db.mark_polled(con, self.source_id, tentate)

        if errori:
            print(f"tos: {errori} stazioni saltate per errori (rate limit o rete)")
        return Harvest(
            stations=stations,
            readings=readings,
            notes=f"rotazione: {len(tentate)}/{len(feats)} stazioni interrogate",
        )
