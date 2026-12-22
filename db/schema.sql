-- Schema SQLite (compatibile Cloudflare D1). ts sempre ISO-8601 UTC.

CREATE TABLE IF NOT EXISTS stations (
  source     TEXT NOT NULL,
  station_id TEXT NOT NULL,
  name       TEXT NOT NULL,
  lat        REAL NOT NULL,
  lon        REAL NOT NULL,
  kind       TEXT DEFAULT 'fiume',           -- fiume | lago_diga | incerto
  regione    TEXT,                           -- NULL = regione della fonte
  PRIMARY KEY (source, station_id)
);

-- Soglie anti-piena per stazione, con storico (possono cambiare nel tempo).
CREATE TABLE IF NOT EXISTS thresholds (
  source     TEXT NOT NULL,
  station_id TEXT NOT NULL,
  ts         TEXT NOT NULL,
  soglia1    REAL,
  soglia2    REAL,
  soglia3    REAL,
  PRIMARY KEY (source, station_id, ts)
);

CREATE TABLE IF NOT EXISTS readings (
  source     TEXT NOT NULL,
  station_id TEXT NOT NULL,
  ts         TEXT NOT NULL,
  level_m    REAL,
  flow_m3s   REAL,
  PRIMARY KEY (source, station_id, ts)
);

-- Medie/min/max per stazione x giorno civile Europe/Rome: il consolidato
-- che sopravvive alla retention dei raw (30 gg). I percentili leggono
-- qui. day e' la data locale italiana, es. '2026-12-21'.
CREATE TABLE IF NOT EXISTS readings_daily (
  source     TEXT NOT NULL,
  station_id TEXT NOT NULL,
  day        TEXT NOT NULL,
  n          INTEGER NOT NULL,
  media      REAL NOT NULL,
  minimo     REAL NOT NULL,
  massimo    REAL NOT NULL,
  PRIMARY KEY (source, station_id, day)
);

-- Percentili per stazione x giorno dell'anno (finestra ±7 gg, ricalcolo notturno).
CREATE TABLE IF NOT EXISTS percentiles (
  source     TEXT NOT NULL,
  station_id TEXT NOT NULL,
  doy        INTEGER NOT NULL,
  p5 REAL, p10 REAL, p25 REAL, p50 REAL, p75 REAL, p90 REAL, p95 REAL,
  n_obs      INTEGER,
  PRIMARY KEY (source, station_id, doy)
);

-- Stato di salute di ogni fonte: quando si rompe, il sito deve dirlo.
CREATE TABLE IF NOT EXISTS sources_health (
  source          TEXT PRIMARY KEY,
  last_run        TEXT,
  last_success    TEXT,
  last_reading_ts TEXT,
  n_readings      INTEGER,
  error           TEXT
);

-- Rotazione del polling per stazione: quando e' stata interrogata
-- l'ultima volta (fonti con rate limit severo, es. TOS SIR ~1 req/90s).
CREATE TABLE IF NOT EXISTS station_polls (
  source     TEXT NOT NULL,
  station_id TEXT NOT NULL,
  last_poll  TEXT NOT NULL,
  PRIMARY KEY (source, station_id)
);

-- Soglie anti-piena per stazione con la data del walk che le ha lette
-- (Veneto: feed XML ARPAV, ~114 richieste per walk, si fa 1 volta/giorno).
-- Si cachano anche i None: una DGR che revoca una soglia deve propagarsi.
-- sensore = nome del sensore di livello ufficiale (PARAMNM del feed XML):
-- il feed REST puo' pubblicare piu' sensori per lo stesso codseqst.
CREATE TABLE IF NOT EXISTS soglie_cache (
  source     TEXT NOT NULL,
  station_id TEXT NOT NULL,
  soglia1 REAL, soglia2 REAL, soglia3 REAL,
  sensore    TEXT,
  ts         TEXT NOT NULL,
  PRIMARY KEY (source, station_id)
);

CREATE INDEX IF NOT EXISTS idx_readings_ts ON readings(ts);
