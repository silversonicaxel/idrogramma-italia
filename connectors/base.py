"""Interfaccia comune di tutti i connector.

Un connector per fonte regionale: è l'UNICA parte di codice per-regione.
Tutto ciò che produce (Station/Reading) è già nello schema canonico,
così core/ non sa nulla delle differenze regionali.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from sqlite3 import Connection


@dataclass
class Station:
    source: str
    station_id: str
    name: str
    lat: float
    lon: float
    kind: str = "fiume"                     # fiume | lago_diga | incerto
    regione: str | None = None              # solo se diversa dalla fonte
    soglia1: float | None = None            # soglie anti-piena regionali, m
    soglia2: float | None = None
    soglia3: float | None = None


@dataclass
class Reading:
    source: str
    station_id: str
    ts: datetime                            # sempre UTC
    level_m: float | None = None            # livello, m (riferito allo zero locale)
    flow_m3s: float | None = None           # portata, m3/s (se disponibile)


@dataclass
class Harvest:
    stations: list[Station]
    readings: list[Reading]
    notes: str = ""


class Connector(ABC):
    source_id: str = "??"
    region: str = "??"

    @abstractmethod
    def harvest(self, con: Connection) -> Harvest:
        """Scarica e restituisce stazioni + letture recenti nello schema canonico.

        `con` permette di consultare/persistere stato tra le run (es. TOS:
        quale fetta di stazioni e' stata interrogata l'ultima volta). I
        connector che non ne hanno bisogno lo ignorano.
        """

    def catch_up(self, con: Connection) -> int:
        """Backfill opzionale delle serie storiche esposte dalla fonte.

        Override SOLO se l'API regionale espone una serie storica
        (es. ER: get-time-series ~70h). Il metodo analizza il formato
        della fonte e scrive via db.insert_letture() — la scrittura è
        identica per tutte le regioni. Il default 0 significa
        «feed snapshot-only: nessun archivio recuperabile» (es. ARPAV).
        """
        return 0
