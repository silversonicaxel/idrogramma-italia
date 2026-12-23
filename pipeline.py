#!/usr/bin/env python3
"""Entrypoint della pipeline.

  python pipeline.py                  # harvest (tutte) + build
  python pipeline.py harvest er ve    # solo alcune fonti (Actions: er-ve / tos)
  python pipeline.py nightly          # consolidamento + retention + percentili + build

Aggiungere una regione = aggiungere una classe in connectors/ e una riga
in REGISTRY qui sotto. Tutto il resto è condiviso.
"""
from __future__ import annotations

import argparse
import sys

from connectors import (
    ErAllertaMeteo,
    LigOmirl,
    LomArpa,
    TosSir,
    UmbIdrografico,
    VeArpav,
)
from core import db, fonti, percentiles, retention, sitejson

# Binding fonte -> connector. `enabled` rispecchia registry/sources.yaml.
# L'umb NON e' qui: il suo CSV giornaliero si scarica una volta al
# giorno, nel nightly (vedi sotto).
REGISTRY = {
    "er": ErAllertaMeteo,
    "lig": LigOmirl,
    "lom": LomArpa,
    "ve": VeArpav,
    "tos": TosSir,
    "umb": UmbIdrografico,
}
ENABLED = ["er", "lig", "lom", "ve", "tos"]


def harvest(sources: list[str] | None = None) -> None:
    """Raccoglie dalle fonti richieste (default: tutte in ENABLED).

    Una fonte che fallisce NON fa uscire la pipeline con errore: l'errore è
    registrato in sources_health (visibile sul sito nel footer e in /dati)
    e le altre regioni continuano. Exit code 1 ucciderebbe lo step di
    commit di GitHub Actions, facendo perdere i dati delle altre regioni.
    """
    con = db.connect()
    for source_id in (sources or ENABLED):
        connector = REGISTRY[source_id]()
        try:
            result = connector.harvest(con)
            nuovi = db.save_harvest(con, result)
            db.save_health(con, source_id, ok=True, n_readings=len(result.readings))
            print(
                f"[{source_id}] OK: {len(result.stations)} stazioni, "
                f"{len(result.readings)} letture ({nuovi} nuove)"
            )
        except Exception as exc:  # la fonte non deve mai fermare le altre
            db.save_health(con, source_id, ok=False, error=str(exc)[:500])
            print(f"[{source_id}] ERRORE: {exc}", file=sys.stderr)
    con.close()


def nightly() -> None:
    con = db.connect()

    # catch-up: ogni connector con archivio storico recupera la serie densa
    # (default base = 0 per le fonti snapshot-only, es. ARPAV)
    for source_id in ENABLED:
        try:
            recuperate = REGISTRY[source_id]().catch_up(con)
            if recuperate:
                print(f"catch-up {source_id}: {recuperate} letture recuperate")
        except Exception as exc:
            print(f"catch-up {source_id} ERRORE: {exc}", file=sys.stderr)

    # umb: il CSV giornaliero cambia una volta al giorno (~04:00):
    # qui, non nella 30' (2.7 MB da scaricare per niente)
    try:
        h = REGISTRY["umb"]().harvest(con)
        db.save_harvest(con, h)
        db.save_health(con, "umb", ok=True, n_readings=len(h.readings))
        print(f"[umb] OK: {h.notes}")
    except Exception as exc:
        db.save_health(con, "umb", ok=False, error=str(exc)[:500])
        print(f"[umb] ERRORE: {exc}", file=sys.stderr)

    # consolidato e pulizia PRIMA dei percentili: il calcolo legge
    # readings_daily, non i raw
    giorni = retention.consolida_giorni(con)
    print(f"giorni consolidati: {giorni}")
    cancellate = retention.pulisci_raw(con)
    print(f"retention raw: {cancellate} letture oltre {retention.RETENTION_DAYS} gg")

    n = percentiles.recompute(con)
    print(f"percentili ricalcolati: {n} righe (stazione x giorno)")
    sitejson.build(con)
    fonti.build(con)
    con.close()


def build() -> None:
    con = db.connect()
    sitejson.build(con)
    fonti.build(con)
    con.close()
    print("frontend/static/data/ aggiornato")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Pipeline Idrogramma")
    parser.add_argument(
        "command",
        nargs="?",
        default="harvest",
        choices=["harvest", "nightly", "build"],
    )
    parser.add_argument(
        "fonti",
        nargs="*",
        help="con harvest: fonti da raccogliere (default: tutte)",
    )
    args = parser.parse_args()
    if args.command == "harvest":
        # il sito va aggiornato comunque: mostra anche lo stato "fonte in errore"
        sconosciute = set(args.fonti) - set(ENABLED)
        if sconosciute:
            parser.error(f"fonti sconosciute: {', '.join(sorted(sconosciute))}")
        harvest(args.fonti or None)
        build()
    elif args.command == "nightly":
        nightly()
    else:
        build()
