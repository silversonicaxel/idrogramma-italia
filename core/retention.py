"""Consolidamento e pulizia del db (job notturno).

Il db vive in un repo GitHub: i raw crescono di ~20 MB/giorno e GitHub
blocca i push sopra 100 MB. Ogni notte si consolidano le medie
giornaliere (readings_daily, giorno civile Europe/Rome) e si tagliano
i raw piu' vecchi di RETENTION_DAYS: la serie completa resta nelle
medie, il grafico del sito mostra comunque solo gli ultimi 7 giorni.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from .percentiles import ROME

# finestrone dei raw: il grafico mostra 7 gg, il catch-up massimo
# recupera ~70h; 30 gg abbondano e il db resta ~60-70 MB
RETENTION_DAYS = 30


def consolida_giorni(con: sqlite3.Connection) -> int:
    """Riempie readings_daily con i giorni non ancora consolidati.

    Giorno civile Europe/Rome: la media non ha il gradino DST ed e' la
    stessa convenzione dei percentili (che leggono proprio da qui).
    La conversione la fa Python con zoneinfo, non strftime con un
    offset hardcoded: il confine estivo/invernale non sbaglia mai.
    Ritorna quante righe ha scritto o aggiornato.
    """
    # giorni gia' consolidati da saltare, tranne i recenti: il giorno
    # corrente e' ancora aperto e il catch-up (~70h) aggiunge letture
    # anche a ieri e l'altro ieri, quindi si riscrivono sempre
    recenti = {
        (datetime.now(timezone.utc) - timedelta(days=i))
        .astimezone(ROME).date().isoformat()
        for i in range(3)
    }
    gia = {
        (r[0], r[1], r[2])
        for r in con.execute("SELECT source, station_id, day FROM readings_daily")
        if r[2] not in recenti
    }
    per_giorno: dict[tuple[str, str, str], list[float]] = {}
    for r in con.execute(
        """SELECT r.source, r.station_id, r.ts, r.level_m FROM readings r
           JOIN stations s ON s.source=r.source AND s.station_id=r.station_id
           WHERE r.level_m IS NOT NULL AND s.kind != 'lago_diga'"""
    ):
        day = datetime.fromisoformat(r["ts"]).astimezone(ROME).date().isoformat()
        chiave = (r["source"], r["station_id"], day)
        if chiave in gia:
            continue
        per_giorno.setdefault(chiave, []).append(r["level_m"])

    con.executemany(
        """INSERT INTO readings_daily
             (source, station_id, day, n, media, minimo, massimo)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(source, station_id, day) DO UPDATE SET
             n=excluded.n, media=excluded.media,
             minimo=excluded.minimo, massimo=excluded.massimo""",
        [
            (s, sid, day, len(v), sum(v) / len(v), min(v), max(v))
            for (s, sid, day), v in per_giorno.items()
        ],
    )
    con.commit()
    return len(per_giorno)


def pulisci_raw(con: sqlite3.Connection) -> int:
    """Cancella i raw oltre la retention e compatta il file.

    Ritorna quante letture sono state cancellate. Il VACUUM ridisegna
    il file da zero: e' lento (~secondi) ma il db e' binario nel repo —
    il file deve davvero restringersi, non solo le pagine libere.
    """
    limite = (
        datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(days=RETENTION_DAYS)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    n = con.execute(
        "DELETE FROM readings WHERE ts < ?", (limite,)
    ).rowcount
    con.commit()
    con.execute("VACUUM")
    return n
