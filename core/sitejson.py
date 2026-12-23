"""Genera i JSON che il sito legge (site/data/). Il sito non tocca mai le API."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .percentiles import ROME
from .status import classify_percentile, classify_soglie

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "frontend" / "static" / "data"
REGISTRO = ROOT / "registry" / "sources.yaml"
SERIES_DAYS = 7


def _regione_fonti() -> dict[str, str]:
    """source_id -> regione della fonte: il default per le stazioni che non
    dichiarano una regione propria (es. Po a monte ripubblicato da Arpae)."""
    registro = yaml.safe_load(REGISTRO.read_text())["sources"]
    return {s["id"]: s["regione"] for s in registro}


# Finestra 'livello attuale' per fonte, in giorni. Default 2: sopra, il dato
# e' stantio e il pallino deve sparire. L'umb pubblica un CSV GIORNALIERO
# con ritardo variabile (3 settimane nel dic 2026): la sua finestra copre
# il ritardo tipico — il pannello mostra la data reale della lettura, che
# resta l'unica onesta fonte di verita' sulla freschezza.
FINESTRE_GIORNI = {"umb": 30}
FINESTRA_DEFAULT = 2

# Serie del grafico: per l'umb serve la stessa finestra larga, altrimenti
# il grafico resterebbe vuoto con il CSV in ritardo
SERIE_GIORNI = {"umb": 30}
SERIE_DEFAULT = SERIES_DAYS


def build(con: sqlite3.Connection) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    regione_fonti = _regione_fonti()

    # doy del giorno civile italiano: i percentili in tabella sono su
    # giorni Europe/Rome, tra mezzanotte e l'1:00 locali UTC direbbe domani
    doy = now.astimezone(ROME).timetuple().tm_yday
    pct_by_station = {
        (r["source"], r["station_id"]): r
        for r in con.execute("SELECT * FROM percentiles WHERE doy=?", (doy,))
    }
    latest = {
        (r["source"], r["station_id"]): r
        for r in con.execute(
            f"""SELECT r.* FROM readings r
               JOIN (SELECT source, station_id, MAX(ts) mts
                     FROM readings GROUP BY source, station_id) l
                 ON r.source=l.source AND r.station_id=l.station_id
                    AND r.ts=l.mts
               WHERE r.ts >= CASE r.source
                 WHEN 'umb' THEN datetime('now', '-{FINESTRE_GIORNI["umb"]} days')
                 ELSE datetime('now', '-{FINESTRA_DEFAULT} days') END"""
        )
    }
    series: dict[tuple[str, str], list] = {}
    for r in con.execute(
        f"""SELECT source, station_id, ts, level_m FROM readings
            WHERE ts >= CASE source
              WHEN 'umb' THEN datetime('now', '-{SERIE_GIORNI["umb"]} days')
              ELSE datetime('now', '-{SERIE_DEFAULT} days') END
            AND level_m IS NOT NULL ORDER BY ts"""
    ):
        # Serie del grafico: 1 punto/ora (l'ultimo dell'ora, ts reale).
        # Le fonti snapshot (1-2 letture/giorno) non cambiano; le serie
        # dense (catch-up ER, griglia 5') collassano da ~290 a ~24
        # punti/giorno: il grafico resta leggibile e stations.json non
        # pesa 6 MB. I dati raw restano nel db (percentili, media).
        ora = r["ts"][:13]
        punti = series.setdefault((r["source"], r["station_id"]), [])
        if punti and punti[-1]["ts"][:13] == ora:
            punti[-1] = {"ts": r["ts"], "level_m": r["level_m"]}
        else:
            punti.append({"ts": r["ts"], "level_m": r["level_m"]})

    stations_out = []
    soglie_query = """
        SELECT s.*, t.soglia1, t.soglia2, t.soglia3
        FROM stations s
        LEFT JOIN thresholds t
          ON t.source = s.source AND t.station_id = s.station_id
         AND t.ts = (SELECT MAX(ts) FROM thresholds t2
                     WHERE t2.source = s.source AND t2.station_id = s.station_id)
        ORDER BY s.name
    """
    for st in con.execute(soglie_query):
        key = (st["source"], st["station_id"])
        last = latest.get(key)
        pct = pct_by_station.get(key)
        level = last["level_m"] if last else None
        stations_out.append({
            "source": st["source"],
            "id": st["station_id"],
            "nome": st["name"],
            "kind": st["kind"],
            "regione": st["regione"] or regione_fonti.get(st["source"]),
            "lat": st["lat"],
            "lon": st["lon"],
            "livello_m": level,
            "ts": last["ts"] if last else None,
            "soglie": [st["soglia1"], st["soglia2"], st["soglia3"]],
            "classe": classify_percentile(level, dict(pct) if pct else None),
            "classe_soglie": classify_soglie(
                level, st["soglia1"], st["soglia2"], st["soglia3"]
            ),
            "banda_storica": {
                k: pct[k] for k in ("p10", "p50", "p90")
            } if pct and pct["p50"] is not None else None,
            "serie": series.get(key, []),
        })

    health = [
        dict(r) for r in con.execute("SELECT * FROM sources_health ORDER BY source")
    ]

    (DATA_DIR / "stations.json").write_text(
        json.dumps(
            {"generato": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "stazioni": stations_out},
            ensure_ascii=False,
        )
    )
    (DATA_DIR / "sources.json").write_text(
        json.dumps(health, ensure_ascii=False)
    )
