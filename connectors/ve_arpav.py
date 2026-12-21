"""Veneto — ARPAV, REST "dati in diretta" (rete idrometrica regionale).

Endpoint JSON del portale ARPAV (vedi registry/sources.yaml). Il registro
diceva "feed XML ~146 stazioni": la pagina e' migrata a una REST API che
risponde in JSON con ~120 stazioni LIDRO. Dettagli scoperti sul campo:
  - una riga per stazione: "livello" e' l'ultimo valore trasmesso
    (riferito allo zero locale, spesso negativo), "dataora" lo slot;
  - dataora e aggiornamento sono ora locale italiane (Europe/Rome)
    senza offset: vanno convertite in UTC;
  - livello puo' essere null (stazione muta al momento del feed):
    la stazione resta censita, la lettura no;
  - il feed include anche stazioni lago (es. "Lago di Garda a Peschiera
    Navigarda"): classificate lago_diga da base.classifica_stazione;
  - codseqst e' l'identificativo stabile usato da tutto il portale ARPAV.

Soglie anti-piena (gialla/arancione/rossa del CFD Veneto, DGR vigente):
la REST non le espone, le pubblica il portale meteo nei feed XML per
stazione (meteo.arpa.veneto.it, CC BY 4.0 dichiarato nel feed stesso):
  - anagrafica stazioni_idro.xml -> IDSTAZ == codice_stazione del feed REST;
  - <LINKSTAZ> (es. 0333.xml) -> SENSORE LIVIDRO con GUARDIA1/2/3 in m
    sullo zero locale. Una stazione puo' avere piu' sensori (scale diverse)
    ma le guardie stanno solo su quello ufficiale, ed e' unico: verificato
    su tutte le 113 stazioni del portale;
  - GUARDIA1 = 0.0 e' legittima (Adige a Boara Pisani: gialla al livello
    dello zero idrometrico): non va trasformata in None;
  - il sensore con le guardie e' quello ufficiale della stazione; senza
    guardie, il primo LIVIDRO. Il feed REST puo' pubblicare piu' sensori
    per lo stesso codseqst (Boara Pisani: una sonda sballata a -16 m
    accanto all'ufficiale "a pressione"): si tiene la riga il cui
    nome_sensore e' quello ufficiale visto nei XML;
  - il walk completo costa 114 richieste: si fa al massimo una volta al
    giorno (tabella soglie_cache), tra un walk e l'altro si riusa il cache;
    le soglie cambiano solo con una nuova DGR.
"""
from __future__ import annotations

import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from core import db
from .base import Connector, Harvest, Reading, Station, classifica_stazione

FEED_URL = "https://api.arpa.veneto.it/REST/v1/meteo_meteogrammilivello"
ANAGRAFICA_URL = "https://meteo.arpa.veneto.it/meteo/dati_meteo/xml/stazioni_idro.xml"
XML_BASE = "https://meteo.arpa.veneto.it/meteo/dati_meteo/xml/"
ROMEO_TZ = ZoneInfo("Europe/Rome")   # il feed non porta l'offset
SGLIE_TTL = timedelta(days=1)        # walk completo al piu' una volta al giorno
PAUSA = 0.15                         # respiro tra un XML per-stazione e l'altro


class VeArpav(Connector):
    source_id = "ve"
    region = "Veneto"

    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()

    def harvest(self, con: sqlite3.Connection) -> Harvest:
        resp = self.session.get(FEED_URL, timeout=30)
        resp.raise_for_status()
        rows = resp.json()["data"]
        soglie, nota_soglie = self._soglie(con, rows)

        # il feed puo' avere piu' righe per codseqst (sensori diversi della
        # stessa stazione): si tiene il sensore ufficiale quando il walk
        # l'ha identificato, altrimenti la prima riga
        scelte: dict[str, dict] = {}
        for raw in rows:
            sid = str(raw["codseqst"])
            nome_ufficiale = soglie.get(sid, (None,) * 4)[3]
            if sid not in scelte or (
                nome_ufficiale and raw.get("nome_sensore") == nome_ufficiale
            ):
                scelte[sid] = raw

        stations: list[Station] = []
        readings: list[Reading] = []
        for sid, raw in scelte.items():
            g1, g2, g3 = soglie.get(sid, (None, None, None))[:3]
            stations.append(
                Station(
                    source=self.source_id,
                    station_id=sid,
                    name=raw.get("nome_stazione") or f"stazione {sid}",
                    lat=float(raw["latitudine"]),
                    lon=float(raw["longitudine"]),
                    kind=classifica_stazione(raw.get("nome_stazione") or ""),
                    soglia1=g1,
                    soglia2=g2,
                    soglia3=g3,
                )
            )
            if raw.get("livello") is None:
                continue
            ts = datetime.fromisoformat(raw["dataora"]).replace(tzinfo=ROMEO_TZ)
            readings.append(
                Reading(
                    source=self.source_id,
                    station_id=sid,
                    ts=ts.astimezone(ZoneInfo("UTC")),
                    level_m=float(raw["livello"]),
                )
            )

        return Harvest(
            stations=stations,
            readings=readings,
            notes=f"{len(scelte)} stazioni, {len(readings)} con livello{nota_soglie}",
        )

    # -- soglie -----------------------------------------------------------------

    def _soglie(
        self, con: sqlite3.Connection, rows: list[dict]
    ) -> tuple[dict[str, tuple], str]:
        """codseqst -> (soglia1, soglia2, soglia3, nome sensore ufficiale),
        da cache o dal walk del giorno. Un walk fallito non rompe l'harvest:
        si tengono le soglie del cache."""
        ultimo = self._ultimo_walk(con)
        if ultimo and datetime.now(timezone.utc) - ultimo < SGLIE_TTL:
            return self._da_cache(con), ""
        try:
            per_idstaz = self._walk_soglie()
        except Exception as exc:
            # niente soglie nuove: il resto dell'harvest prosegue comunque
            return self._da_cache(con), f", soglie non recuperate ({exc})"
        per_sid = {
            str(r["codseqst"]): per_idstaz.get(
                str(r["codice_stazione"]), (None, None, None, None)
            )
            for r in rows
        }
        con.executemany(
            """INSERT INTO soglie_cache
                 (source, station_id, soglia1, soglia2, soglia3, sensore, ts)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(source, station_id) DO UPDATE SET
                 soglia1=excluded.soglia1, soglia2=excluded.soglia2,
                 soglia3=excluded.soglia3, sensore=excluded.sensore,
                 ts=excluded.ts""",
            [
                (self.source_id, sid, *g, db.now_iso())
                for sid, g in per_sid.items()
            ],
        )
        n = sum(1 for g in per_sid.values() if any(gu is not None for gu in g[:3]))
        return per_sid, f", soglie: {n}/{len(per_sid)}"

    def _ultimo_walk(self, con: sqlite3.Connection) -> datetime | None:
        ts = con.execute(
            "SELECT MAX(ts) FROM soglie_cache WHERE source=?", (self.source_id,)
        ).fetchone()[0]
        if ts is None:
            return None
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )

    def _da_cache(self, con: sqlite3.Connection) -> dict[str, tuple]:
        return {
            r["station_id"]: (
                r["soglia1"], r["soglia2"], r["soglia3"], r["sensore"]
            )
            for r in con.execute(
                "SELECT * FROM soglie_cache WHERE source=?", (self.source_id,)
            )
        }

    def _walk_soglie(self) -> dict[str, tuple]:
        """Legge l'anagrafica e i feed XML per stazione: IDSTAZ ->
        (soglia1, soglia2, soglia3, nome sensore ufficiale). Le guardie
        stanno solo su un sensore LIVIDRO (mai su portate/piezometri:
        verificate 38/38), che e' quello ufficiale; senza guardie, il
        primo LIVIDRO."""
        resp = self.session.get(ANAGRAFICA_URL, timeout=30)
        resp.raise_for_status()
        out: dict[str, tuple[str, tuple]] = {}
        for staz in ET.fromstring(resp.content).findall("STAZIONE"):
            link = staz.findtext("LINKSTAZ")
            if not link:
                continue
            r = self.session.get(XML_BASE + link, timeout=30)
            r.raise_for_status()
            ufficiale: tuple[str, list] | None = None
            for sensore in ET.fromstring(r.content).iter("SENSORE"):
                if sensore.findtext("TYPE") != "LIVIDRO":
                    continue
                nome = sensore.findtext("PARAMNM")
                guardie = [sensore.findtext(f"GUARDIA{i}") for i in (1, 2, 3)]
                if ufficiale is None:
                    ufficiale = (nome, guardie)
                if any(guardie):   # str: '0.0' e' vera soglia, '' o None no
                    ufficiale = (nome, guardie)
                    break
            if ufficiale is not None:
                out[staz.findtext("IDSTAZ")] = (
                    *(float(g) if g else None for g in ufficiale[1]),
                    ufficiale[0],
                )
            time.sleep(PAUSA)
        return out
