"""Lombardia — ARPA, open data Socrata (dati.lombardia.it), licenza CC0.

Il censimento parlava di dataset per singolo sensore: la forma buona
trovata sul campo (22/12) e' un'altra:
  - anagrafica nf78-nj6b ("Stazioni Idro Nivo Meteorologiche"):
    tipologia='Livello Idrometrico' = 86 sensori, unit_dimisura cm;
    idsensore e' l'identificativo stabile (chiave del db);
  - il live e' i95f-5avh ("Dati sensori meteo", nome fuorviante: contiene
    TUTTI i sensori della rete, idrometrici compresi), cadenza 10',
    finestra rolling ~7 mesi, stato VA = validato;
  - la serie validate "Livello idrometrico dal 2021" (3e8b-w7ay) e' ferma
    al 2025: il live passa solo da i95f-5avh;
  - 'data' e' ora locale italiana (Europe/Rome), NON utc: verificato col
    ciclo della radiazione solare (primo valore > 0 alle 8:10, alba a
    Casatenovo 8:03 CET; un 5 W/m2 isolato alle 7:10 era rumore);
  - 'valore' e' in cm: /100 per i metri (il resto del progetto e' in m);
  - una stazione fuori regione (Isola Sant'Antonio, prov. AL): e' il Po
    piemontese ripubblicato per il monitoraggio delle piene in arrivo;
  - laghi (Imbarcadero, Lungolago) -> kind lago_diga;
  - licenza CC0: e' l'unica fonte che non richiede nemmeno attribuzione;
    la citiamo comunque per onesta' verso il lavoro di ARPA.

Il feed e' denso (10'): la serie completa resterebbe nel db per i soliti
30 giorni di retention, ma sono 12k righe/giorno. Il grafico del sito
mostra comunque 1 punto/ora (collasso in sitejson): il catch-up qui
scrive solo la griglia oraria (slot :00, filtro client perche' questo
Socrata non ha le funzioni minute()) e l'harvest l'ultima lettura.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from core import db
from .base import Connector, Harvest, Reading, Station, classifica_stazione

PORTALE = "https://www.dati.lombardia.it"
ANAGRAFICA_URL = f"{PORTALE}/resource/nf78-nj6b.json"
LIVE_URL = f"{PORTALE}/resource/i95f-5avh.json"
TIPOLOGIA_LIVELLO = "Livello Idrometrico"

ROMEO_TZ = ZoneInfo("Europe/Rome")   # 'data' del feed e' ora locale
# il feed si aggiorna a burst con lag 1-3h: la finestra larga copre anche
# i sensori il cui ultimo dato e' rimasto indietro col batch di pubblicazione
HARVEST_FINESTRA = timedelta(hours=6)
CATCHUP_FINESTRA = timedelta(hours=24)
LIMIT_LIVE = 20_000                  # 24h x 86 sensori x 6/h = ~12k

# stazioni fuori regione censite (il Po piemontese ripubblicato da ARPA)
REGIONE_FUORI_LOM = {"AL": "Piemonte"}


class LomArpa(Connector):
    source_id = "lom"
    region = "Lombardia"

    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()

    def _sensori_idro(self) -> list[dict]:
        """Anagrafica dei sensori di livello (86 righe, leggera)."""
        resp = self.session.get(ANAGRAFICA_URL, timeout=30, params={
            "$limit": 200,
            "$where": f"tipologia='{TIPOLOGIA_LIVELLO}'",
            "$select": "idsensore,idstazione,nomestazione,provincia,lng,lat",
        })
        resp.raise_for_status()
        return resp.json()

    def _live(self, where: str) -> list[dict]:
        resp = self.session.get(LIVE_URL, timeout=60, params={
            "$limit": LIMIT_LIVE,
            "$order": "data DESC",
            "$where": where,
        })
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _where_sensori(ids: list[str], da: str | None = None) -> str:
        lista = ",".join(f"'{i}'" for i in ids)
        where = f"idsensore in({lista})"
        if da:
            where += f" AND data>'{da}'"
        return where

    def harvest(self, con: sqlite3.Connection) -> Harvest:
        sensori = self._sensori_idro()
        da = (datetime.now(timezone.utc).replace(tzinfo=None)
              - HARVEST_FINESTRA)
        righe = self._live(self._where_sensori(
            [s["idsensore"] for s in sensori],
            da.strftime("%Y-%m-%dT%H:%M:%S"),
        ))

        # il feed e' interlacciato per sensore, DESC: il primo che si vede
        # e' l'ultimo trasmesso (i sensori in pausa restano senza lettura,
        # come ARPAV col livello null)
        ultimo: dict[str, dict] = {}
        for r in righe:
            sid = r["idsensore"]
            if sid not in ultimo and r.get("valore") is not None:
                ultimo[sid] = r

        stations, readings = [], []
        for s in sensori:
            sid = s["idsensore"]
            stations.append(
                Station(
                    source=self.source_id,
                    station_id=sid,
                    name=s["nomestazione"],
                    lat=float(s["lat"]),
                    lon=float(s["lng"]),
                    kind=classifica_stazione(s["nomestazione"]),
                    regione=REGIONE_FUORI_LOM.get(s["provincia"]),
                )
            )
            if sid not in ultimo:
                continue
            ts = datetime.fromisoformat(ultimo[sid]["data"]).replace(
                tzinfo=ROMEO_TZ)
            readings.append(
                Reading(
                    source=self.source_id,
                    station_id=sid,
                    ts=ts.astimezone(ZoneInfo("UTC")),
                    level_m=float(ultimo[sid]["valore"]) / 100,  # cm -> m
                )
            )

        return Harvest(
            stations=stations,
            readings=readings,
            notes=f"{len(sensori)} sensori idro, {len(readings)} con livello",
        )

    def catch_up(self, con: sqlite3.Connection) -> int:
        """Riversa la serie oraria delle ultime 24h (slot :00, l'unica
        che il db tiene: il grafico mostra 1 punto/ora). Idempotente."""
        ids = [r[0] for r in con.execute(
            "SELECT station_id FROM stations WHERE source=?", (self.source_id,)
        )]
        if not ids:
            return 0
        max_ts = con.execute(
            "SELECT MAX(ts) FROM readings WHERE source=?", (self.source_id,)
        ).fetchone()[0]
        ora = datetime.now(timezone.utc).replace(tzinfo=None)
        # si parte dall'ultimo dato salvato, al massimo 24h indietro (la
        # prima volta che il db e' vuoto o fermo da mesi). max, non min:
        # min scaricherebbe sempre l'intera finestra a ogni run
        da = (datetime.fromisoformat(max_ts) if max_ts
              else ora - CATCHUP_FINESTRA)
        da = max(da.replace(tzinfo=None), ora - CATCHUP_FINESTRA)
        righe = self._live(self._where_sensori(
            ids, da.strftime("%Y-%m-%dT%H:%M:%S")))

        letture = []
        for r in righe:
            if r.get("valore") is None or r["data"][14:16] != "00":
                continue   # niente funzione minute() nel server: client-side
            ts = datetime.fromisoformat(r["data"]).replace(tzinfo=ROMEO_TZ)
            letture.append((
                r["idsensore"],
                ts.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
                float(r["valore"]) / 100,
            ))
        inserite = db.insert_letture(con, self.source_id, letture)
        con.commit()
        return inserite
