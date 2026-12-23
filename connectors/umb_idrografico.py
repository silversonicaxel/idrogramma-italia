"""Umbria — Servizio Idrografico regionale, open data (CKAN, CC-BY).

Il CSV giornaliero dei livelli idrometro (dataset "servizio-idrografico-
dati-idrometro-livello-anno-corrente") pubblica media/min/max per giorno
per ~52 sensori, gia' geolocalizzato: una sola richiesta.

ATTENZIONE verificata 23/12: il file si aggiorna ogni notte (~04:00) ma
il RITARDO di pubblicazione varia — a dicembre 2026 l'ultimo dato era
fermo al 1/12 (tre settimane). Il pannello mostra la data reale della
lettura, che e' l'unica onesta cosa da fare con una fonte cosi'.

Il dato e' una media giornaliera: la lettura va a mezzogiorno del giorno
civile Roma (coerente col giorno idrologico dei percentili), e l'intero
storico dell'anno finisce direttamente in readings_daily (che la
retention non tocca): l'Umbria parte con un anno di storia precompattata.

L'harvest gira SOLO nel nightly (pipeline.nightly): il CSV cambia una
volta al giorno, spreco di 2.7 MB scaricarlo ogni 30'.

Lago Trasimeno: i pontili Polvese e Anguillara leggono il livello del
lago (kind lago_diga via pattern 'polvese|anguillara' in base.py);
'Tresa'/'Ponte Tresa' (Citta' della Pieve) sono incerti, restano fiume.
"""
from __future__ import annotations

import csv
import io
import sqlite3
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests

from .base import Connector, Harvest, Reading, Station, classifica_stazione

ROMEO_TZ = ZoneInfo("Europe/Rome")   # giorno civile umbro (ts a mezzogiorno)
CSV_URL = (
    "https://dati.regione.umbria.it/dataset/e9caae06-bb74-425d-9d65-a0e56fc1a126"
    "/resource/53027c92-9ce3-4520-91d1-87303ccb4dd1/download"
    "/rilevazioni_idrometro_livello_anno_corrente_dati_giornalieri.csv"
)
GIORNI_SERIE = 7   # quanto del passato tenere nei raw (il grafico mostra 7 gg)


class UmbIdrografico(Connector):
    source_id = "umb"
    region = "Umbria"

    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()

    def _righe(self) -> list[dict]:
        resp = self.session.get(CSV_URL, timeout=120)
        resp.raise_for_status()
        return [
            r for r in csv.DictReader(io.StringIO(resp.text))
            if r["STRUMENTO"] == "Idrometro" and r["AVGDAY"] != "NA"
        ]

    def harvest(self, con: sqlite3.Connection) -> Harvest:
        righe = self._righe()

        # stazioni: ultima anagrafica vista per sensore
        anagrafica: dict[str, dict] = {}
        for r in righe:
            anagrafica.setdefault(r["ID_SENSORE_DETTAGLIO"], r)

        stations = [
            Station(
                source=self.source_id,
                station_id=sid,
                name=r["NOME_STAZIONE"],
                lat=float(r["LATITUDINE"]),
                lon=float(r["LONGITUDINE"]),
                kind=classifica_stazione(r["NOME_STAZIONE"]),
            )
            for sid, r in anagrafica.items()
        ]

        # storico dell'anno -> readings_daily (precompattato: sopravvive alla
        # retention e accende i percentili appena passeranno i 5 anni);
        # letture -> readings per il pallino e la serie del grafico
        con.executemany(
            """INSERT INTO readings_daily
                 (source, station_id, day, n, media, minimo, massimo)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(source, station_id, day) DO UPDATE SET
                 n=excluded.n, media=excluded.media,
                 minimo=excluded.minimo, massimo=excluded.massimo""",
            [
                ("umb", r["ID_SENSORE_DETTAGLIO"],
                 date(int(r["ANNO"]), int(r["MESE"]), int(r["GIORNO"])).isoformat(),
                 1, float(r["AVGDAY"]), float(r["MINDAY"]), float(r["MAXDAY"]))
                for r in righe
            ],
        )

        def ts_giorno(r) -> datetime:
            return datetime(int(r["ANNO"]), int(r["MESE"]), int(r["GIORNO"]),
                            12, tzinfo=ROMEO_TZ)

        # la finestra parte dai dati disponibili, NON dal calendario: il
        # ritardo di pubblicazione umbro varia (3 settimane nel dic 2026)
        # e una finestra su 'oggi' resterebbe vuota — la stazione
        # sparirebbe dal sito senza dire perche'
        giorni_con_dato = sorted(
            {ts_giorno(r).date() for r in righe}, reverse=True
        )[:GIORNI_SERIE]
        limite = min(giorni_con_dato) if giorni_con_dato else None
        readings = [
            Reading(
                source=self.source_id,
                station_id=r["ID_SENSORE_DETTAGLIO"],
                ts=ts_giorno(r).astimezone(ZoneInfo("UTC")),
                level_m=float(r["AVGDAY"]),
            )
            for r in righe
            if limite is None or ts_giorno(r).date() >= limite
        ]

        con.commit()
        return Harvest(
            stations=stations,
            readings=readings,
            notes=f"{len(anagrafica)} idrometri, dati giornalieri (media/min/max)",
        )
