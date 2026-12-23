# Idrogramma — lo stato dei fiumi italiani

Per ogni stazione idrometrica: il livello di oggi confrontato con la distribuzione
storica dello stesso periodo dell'anno. Due estremi, un solo strumento:
**magra estrema ←→ piena estrema**.

## Stato

Pipeline in sei regioni attive: Emilia-Romagna (AllertaMeteo/Arpae),
Liguria (OMIRL), Lombardia (ARPA/Socrata), Umbria (Servizio Idrografico),
Veneto (ARPAV) e Toscana (SIR), DB SQLite, motore percentili/soglie,
sito statico React 19 + MapLibre + Plotly.

Su Actions ogni fonte ha la sua cadenza autonoma: `harvest` (er+lig+lom+ve)
ogni 30' dura ~25 s (una volta al giorno ~45 s: walk delle soglie
ARPAV dai feed XML), `harvest-tos` ruota le stazioni SIR a fette
(rate limit ~1 req/90s, copertura in ~7h), il nightly scarica il CSV
giornaliero umbro, consolida le medie, applica la retention e ricalcola
i percentili. Una fonte che fallisce finisce in sources_health e non
ferma le altre.

## Quickstart

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python pipeline.py            # harvest + build dei JSON del sito
python pipeline.py nightly    # catch-up + ricalcolo percentili (job notturno)
pytest                        # golden test dei connector (fixture reali)

# frontend React 19 + Vite (in frontend/):
npm install
npm run dev                   # sviluppo con HMR
npm run build && npm run preview -- --port 8000   # build statica in frontend/dist/
```

## Architettura

```
connectors/   una classe per fonte — l'UNICA parte di codice per-regione
registry/     sources.yaml: fonti note, endpoint, abilitazione
core/         db · percentiles · status · sitejson (condiviso, region-agnostic)
db/           schema.sql (SQLite in locale, Cloudflare D1 in produzione)
frontend/     React 19 + Vite + TypeScript (MPA), build statica in dist/
pipeline.py   entrypoint: harvest | nightly | build
```

Regole del progetto:

- il sito legge **solo** i JSON generati in `frontend/static/data/`, mai le API pubbliche;
- ogni run registra lo stato di salute della fonte in `sources_health`
  (quando una fonte si rompe, il sito deve dirlo, non mostrare dati stantii);
- ogni connector ha un golden test su fixture reale in `tests/fixtures/`
  (quando il formato cambia, il test fallisce prima della pipeline).

## Fonti attive

**Liguria** — OMIRL, l'osservatorio idrometeo regionale
(omirl.regione.liguria.it): API REST **aperte senza chiavi** trovate nei
sorgenti JavaScript non minificati dell'app. ~60 idrometri con ultimo
livello in metri (ora locale), storico CSV per stazione ~15 giorni a
passo 15'. Il feed ha stazioni congelate da mesi: il ts dice la verità.
Nessuna soglia esposta.

**Umbria** — Servizio Idrografico regionale, open data CKAN (CC-BY):
CSV giornaliero con media/min/max per ~52 idrometri, già geolocalizzato.
Il ritardo di pubblicazione varia (a dicembre 2026: fermo al 1/12):
il pannello mostra la data reale. Lo storico dell'anno arriva
precompattato (giorni diretti in `readings_daily`); l'harvest gira solo
nel nightly. Pontili del Trasimeno (Polvese, Anguillara) → lago/diga.

**Lombardia** — ARPA Lombardia, open data Socrata (dati.lombardia.it,
licenza CC0). L'endpoint live "Dati sensori meteo" contiene anche gli
86 sensori di livello idrometrico (cadenza 10', stato VA=validato).
Attenzioni verificate: `data` è ora **locale italiana** (non UTC),
`valore` in **cm** (→ m), la serie validate ufficiale è ferma al 2025;
una stazione è il Po piemontese ripubblicato (Isola Sant'Antonio, AL).
Catch-up a griglia oraria: il feed denso non gonfia il db.
Soglie: Allegato 4 D.G.R. XI/4114/2020, versione statica in
`registry/soglie_lombardia.json` (34 stazioni; mapping nome→sensore
verificato a mano — non sono negli open data).

**Emilia-Romagna** — portale AllertaMeteo. Endpoint JSON non documentato
ufficialmente (`registry/sources.yaml` per dettagli e note); la variabile
`B13215` è il livello idrometrico. Dati forniti da Arpae — citare sempre
la fonte. Il feed include stazioni lago/diga e otto stazioni fuori regione
(Po a monte e Conca Diga), etichettate con la regione reale.

**Veneto** — ARPAV, REST "dati in diretta" (JSON, ~120 stazioni LIDRO).
Una riga per stazione con l'ultimo livello trasmesso; ora locale
Europe/Rome convertita in UTC; livelli riferiti allo zero locale, anche
negativi. Le soglie anti-piena (gialla/arancione/rossa, DGR del CFD
Veneto) arrivano dai feed XML del portale meteo (`stazioni_idro.xml` +
XML per stazione con `GUARDIA1/2/3`, 38 stazioni sogliate; il walk di
114 richieste è cachato in `soglie_cache`, si rifà una volta al giorno).
Feed XML dichiarato CC BY 4.0 — citare sempre la fonte.

**Toscana** — SIR (sir.toscana.it/idrometria-pub), rete idrometrica
~195 stazioni; JSON via chiamata per stazione; dataora locale
Europe/Rome convertita in UTC. L'endpoint dei dettagli è limitato da
nginx a ~1 richiesta ogni ~90s (429): l'harvest gira le stazioni a
fette (rotazione con libro `station_polls`, la rete è coperta in ~7h).
Dati Regione Toscana — citare la fonte.

Le altre regioni sono censite in `registry/sources.yaml` con stato
`pianificata`: aggiungerle = un connector in `connectors/` + una riga
in `pipeline.py`.

## Attribuzione dati

- **Emilia-Romagna**: dati Arpae / AllertaMeteo Regione ER — citare la fonte
- **Liguria**: dati Regione Liguria / OMIRL — citare la fonte
- **Lombardia**: dati ARPA Lombardia / dati.lombardia.it (CC0, public domain)
- **Umbria**: dati Regione Umbria / Servizio Idrografico (CC-BY)
- **Veneto**: dati ARPAV (CC BY 4.0) — citare la fonte
- **Toscana**: dati Regione Toscana / SIR — citare la fonte
- Bollettini di criticità nazionali: Protezione Civile (DPC)

## Roadmap (in ordine di priorità)

1. ~~**Harvest Toscana locale**~~ — **risolto in Actions** (nov 2026): il 429
   di SIR non è un blocco degli IP datacenter ma un rate limit ~1 req/90s
   valido per qualunque IP (misurato anche da rete domestica). Il connector
   TOS ora ruota le stazioni a fette con budget di tempo: nessun job locale.
2. **Backfill storici** — Dext3r per l'ER e archivi open-data ARPAV per il
   Veneto: accendono i percentili storici, la feature unica del sito.
   NOTA (2026-11-23): AllertaMeteo serve solo ~56h di serie (verificato:
   date ignorate da get-time-series, il portale grafici non incorpora
   storia) e i domini Dext3r (simc.arpaer.it e varianti) non rispondono
   dalla nostra rete — l'indagine serve da browser/rete diversa, oppure
   richiesta formale ad Arpae (accesso ai dati ambientali).
3. ~~**Soglie ARPAV**~~ — **fatto (21/12/2026)**: la REST non le espone,
   ma il portale meteo ARPAV le pubblica nei feed XML per stazione
   (`GUARDIA1/2/3` = gialla/arancione/rossa della DGR vigente, CC BY 4.0
   dichiarato nel feed): 38 stazioni venete sogliate su 120, walk giornaliero
   cachato in `soglie_cache`. L'allerta di piena copre ora tutte e tre
   le regioni attive.
4. ~~**Giorno idrologico su fuso Roma**~~ — **fatto (21/12/2026)**: i
   percentili ora si calcolano sul giorno civile italiano (`Europe/Rome`:
   `core/percentiles.py` raggruppa per giorno Roma, `core/sitejson.py`
   chiede il doy di Roma) — niente sfasamento notturno del confine UTC,
   niente artefatto DST, confrontabile con le statistiche ARPAV/Arpae.
5. ~~**Classificare stazioni lago/diga vs fiume**~~ — **fatto (21/12/2026)**:
   `base.classifica_stazione()` dai nomi (lago/diga/invaso/casse/navigarda,
   più Suviana/Ridracoli/Molato; eccezione "Torre del Lago", canale): 22
   stazioni `lago_diga` (12 ER, 2 VE, 8 TOS alla prossima rotazione). Escluse
   dai percentili (quote d'invaso: regolazione, non idrologia); pannello con
   avviso dedicato e cerchi in mappa con bordo scuro.
6. ~~**Gestione crescita del db**~~ — **fatto (22/12/2026)**, resa urgente
   dal limite GitHub (100 MB/file: il db era a 94 MB e cresceva di ~20
   MB/giorno): medie giornaliere per giorno civile Roma in `readings_daily`
   (consolidamento notturno, il giorno aperto si riscrive), percentili che
   leggono da lì, retention dei raw a 30 giorni con VACUUM, soglie in
   `thresholds` scritte solo quando cambiano (erano 56k righe identiche).
   Il db si stabilizza a ~70 MB; la serie completa resta nelle medie.
   Migrazione Cloudflare D1 al go-live (punto 8), dove la finestra si
   potrà allungare.
7. ~~**Nuove regioni**~~ — **fatte quelle permissive (22-23/12/2026)**:
   Lombardia (open data Socrata CC0, endpoint live `i95f-5avh`), Liguria
   (OMIRL: API REST aperte trovate nei sorgenti JS dell'app), Umbria
   (CSV giornaliero CC-BY del Servizio Idrografico). Il progetto copre
   ora 6 regioni, ~580 stazioni. Le candidate rimanenti del registry
   (Valle d'Aosta, Marche, Trentino, Piemonte...) sono da indagare una
   alla volta prima di prometterle. NOTA (22/12): l'API E015 "REM" di
   ARPA Lombardia è esclusa — condizioni d'uso che vietano la rielaborazione.
8. **Go-live Cloudflare** — Pages + D1 + cron esterno deterministico
   (sostituisce lo scheduler GitHub, che drifta di ore).
9. **Bot Telegram** per le allerte.

## Deploy (futuro)

1. Repo GitHub **pubblico** (Actions illimitato) → workflow `harvest` (30 min)
   e `nightly` (percentili) già presenti in `.github/workflows/`.
2. Cloudflare free: Pages (hosting statico) + D1 (DB in produzione).
3. Fase 3: bot Telegram per le allerte. Dominio: idrogramma.it (libero a nov 2026).
