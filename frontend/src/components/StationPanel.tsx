import { useEffect, useRef } from 'react';
import Plotly from 'plotly.js-basic-dist-min';
import {
  coloreStazione, classeStazione, ETICHETTE, fmtLivello, fmtOra,
} from '../lib/constants';
import type { Station } from '../lib/types';

interface Props {
  station: Station;
  onClose: () => void;
}

const LAYOUT: Record<string, unknown> = {
  margin: { t: 8, r: 8, b: 36, l: 42 },
  yaxis: { title: 'livello (m)' },
  showlegend: false,
};

export default function StationPanel({ station, onClose }: Props) {
  const chartRef = useRef<HTMLDivElement | null>(null);

  // (re)disegna il grafico a ogni stazione selezionata
  useEffect(() => {
    // catturo il nodo DOM in una locale: all'unmount React ha già messo
    // chartRef.current = null, e purge(null) crasherebbe (pagina bianca)
    const div = chartRef.current;
    if (!div) return;
    const serie = station.serie ?? [];
    // serie dense (catch-up, 1 punto/ora): i marker si sovrappongono in una
    // massa; serie radi o il singolo punto di adesso: senza marker non si vede nulla
    const radi = serie.length <= 30;
    // la spline ammorbidisce i giunti orari delle serie dense; sulle radi
    // gonfia gli spike isolati (overshoot) — meglio i segmenti retti
    const tracce: unknown[] = [
      {
        x: serie.map((p) => p.ts),
        y: serie.map((p) => p.level_m),
        type: 'scatter',
        mode: radi ? 'lines+markers' : 'lines',
        name: 'livello',
        line: {
          color: '#2166ac', width: 2,
          shape: radi ? 'linear' : 'spline', smoothing: 1.2,
        },
        marker: { size: 7 },
      },
    ];
    if (station.banda_storica && serie.length) {
      tracce.push({
        x: serie.map((p) => p.ts),
        y: serie.map(() => station.banda_storica!.p50),
        type: 'scatter', mode: 'lines', name: 'mediana storica',
        line: { color: '#66c2a5', dash: 'dot' },
      });
    }
    Plotly.react(div, tracce, LAYOUT, { responsive: true, displaylogo: false });
    return () => Plotly.purge(div);
  }, [station]);

  const classe = classeStazione(station);
  const dettaglio =
    classe === 'osservata' && station.soglie && station.soglie[0] !== null
      ? ` — livello sotto la soglia 1 di piena (${station.soglie[0]} m)`
      : '';
  const lagoDiga = station.kind === 'lago_diga';

  return (
    <aside id="pannello">
      <button className="chiudi" title="chiudi" onClick={onClose}>×</button>
      <h2>{station.nome}</h2>
      {lagoDiga && (
        <div className="lago-diga">
          <b>Lago/diga</b> — quota d'invaso: non confrontabile con soglie di piena o
          banda storica dei fiumi
        </div>
      )}
      <div id="p-info">
        <b style={{ color: coloreStazione(station) }}>{ETICHETTE[classe] || classe}{dettaglio}</b>
        <br />
        Livello: <b>{fmtLivello(station.livello_m)}</b> · aggiornato {fmtOra(station.ts)}<br />
        Soglie regionali: {(station.soglie ?? []).map((v) => (v === null ? '—' : v)).join(' / ') || '—'} m<br />
        {lagoDiga ? (
          'Banda storica: non calcolata (lago/diga)'
        ) : station.banda_storica ? (
          <>
            Banda storica oggi: p10 {station.banda_storica.p10} · p50 {station.banda_storica.p50} ·
            p90 {station.banda_storica.p90} m
          </>
        ) : (
          'Banda storica: non ancora disponibile (serve il backfill)'
        )}
        {!lagoDiga && station.livello_m != null && station.livello_m < 0 && (
          <div className="secca">
            <b>⚠ sotto lo zero idrometrico ({station.livello_m.toFixed(2)} m)</b> — livello più
            basso del riferimento fisso della stazione: secca oggettiva
          </div>
        )}
      </div>
      <div id="p-grafico" ref={chartRef} />
    </aside>
  );
}
