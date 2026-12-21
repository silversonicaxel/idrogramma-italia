import { useEffect, useRef } from 'react';
import maplibregl from 'maplibre-gl';
import type { IControl } from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { coloreStazione, sottoZero } from '../lib/constants';
import type { Station } from '../lib/types';

interface Props {
  stazioni: Station[];
  onSelect: (s: Station) => void;
  onLegendToggle: () => void;
  /** ?stazione=er:12765 dall'URL: al load centra la vista sulla stazione */
  urlStazione?: string | null;
  /** stazione aperta nel pannello: il suo cerchio pulsa viola */
  selezionata?: Station | null;
}

export default function MapView({ stazioni, onSelect, onLegendToggle, urlStazione, selezionata }: Props) {
  const mapDiv = useRef<HTMLDivElement | null>(null);

  // la mappa nasce solo quando i dati sono pronti: source e layer vengono
  // creati in un colpo solo, senza stati intermedi
  useEffect(() => {
    if (stazioni.length === 0 || !mapDiv.current) return;

    const map = new maplibregl.Map({
      container: mapDiv.current,
      style: 'https://tiles.openfreemap.org/styles/liberty',
      center: [11.3, 44.5],
      zoom: 7.5,
    });
    window.__map = map; // handle per test/debug (project, queryRenderedFeatures)

    // arrivo da /dati o da un link condiviso: centro la vista sulla stazione
    if (urlStazione) {
      const s = stazioni.find((x) => `${x.source}:${x.id}` === urlStazione);
      if (s) map.jumpTo({ center: [s.lon, s.lat], zoom: 9.5 });
    }

    map.addControl(new maplibregl.NavigationControl({ showCompass: false }));

    // bottone "legenda" come control della mappa (stesso stile degli zoom)
    const legendaControl: IControl = {
      onAdd(): HTMLElement {
        const container = document.createElement('div');
        container.className = 'maplibregl-ctrl maplibregl-ctrl-group';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.title = 'Legenda';
        btn.setAttribute('aria-label', 'Legenda');
        btn.className = 'ctrl-legenda';
        // contenuto centrato nel viewBox (x 1.75–18, y 2.25–17.75); pallini
        // r=2.25 a passo 5.5 per non sovrapporsi; barre #333 come le icone zoom
        btn.innerHTML =
          '<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">' +
          '<circle cx="4" cy="4.5" r="2.25" fill="#b2182b"/>' +
          '<circle cx="4" cy="10" r="2.25" fill="#66c2a5"/>' +
          '<circle cx="4" cy="15.5" r="2.25" fill="#2166ac"/>' +
          '<rect x="9" y="3.25" width="9" height="2.5" rx="1.25" fill="#333"/>' +
          '<rect x="9" y="8.75" width="9" height="2.5" rx="1.25" fill="#333"/>' +
          '<rect x="9" y="14.25" width="9" height="2.5" rx="1.25" fill="#333"/></svg>';
        btn.onclick = onLegendToggle;
        container.appendChild(btn);
        return container;
      },
      onRemove() {},
    };
    map.addControl(legendaControl);

    map.on('load', () => {
      // oggetti stazione VERI per id: al click le proprietà delle feature MapLibre
      // arrivano serializzate a stringa (array -> testo), inutilizzabili per il pannello
      const perId = new Map<string, Station>(stazioni.map((s) => [`${s.source}:${s.id}`, s]));

      // MapLibre non richiama funzioni JS nelle espressioni: proprietà precalcolate
      map.addSource('stazioni', {
        type: 'geojson',
        data: {
          type: 'FeatureCollection',
          features: stazioni.map((s) => ({
            type: 'Feature' as const,
            geometry: { type: 'Point' as const, coordinates: [s.lon, s.lat] },
            properties: {
              source: s.source,
              id: s.id,
              colore: coloreStazione(s),
              sottozero: sottoZero(s),
              lagodiga: s.kind === 'lago_diga',
            },
          })),
        },
      });
      map.addLayer({
        id: 'cerchi',
        type: 'circle',
        source: 'stazioni',
        filter: selezionata
          ? ['!', ['==', ['concat', ['get', 'source'], ':', ['get', 'id']], `${selezionata.source}:${selezionata.id}`]]
          : true,
        paint: {
          'circle-color': ['get', 'colore'],
          'circle-radius': 7,
          // anello rosso per le stazioni sotto lo zero idrometrico (secca oggettiva);
          // bordo tratteggiato per lago/diga (quota d'invaso, non livello di fiume)
          // NB: match() qui non accetta booleani, serve case/==
          'circle-stroke-width': ['case',
            ['==', ['get', 'sottozero'], true], 2.5,
            ['==', ['get', 'lagodiga'], true], 2,
            1],
          'circle-stroke-color': ['case',
            ['==', ['get', 'sottozero'], true], '#b2182b',
            ['==', ['get', 'lagodiga'], true], '#333',
            '#fff'],
        },
      });

      // alone viola/lilla pulsante sulla stazione selezionata: un layer a parte
      // con opacity che respira, il cerchio originario è nascosto dal filtro
      map.addLayer({
        id: 'selezionata',
        type: 'circle',
        source: 'stazioni',
        filter: selezionata
          ? ['==', ['concat', ['get', 'source'], ':', ['get', 'id']], `${selezionata.source}:${selezionata.id}`]
          : ['==', ['get', 'id'], '__nessuna__'],
        paint: {
          'circle-color': '#9b59b6',
          'circle-radius': 7,
          'circle-stroke-width': 2.5,
          'circle-stroke-color': '#fff',
        },
      });

      map.on('click', 'cerchi', (e) => {
        const p = e.features?.[0]?.properties;
        if (!p) return;
        const stazione = perId.get(`${p.source}:${p.id}`);
        if (stazione) onSelect(stazione); // oggetto vero, non le proprietà serializzate
      });
      map.on('mouseenter', 'cerchi', () => (map.getCanvas().style.cursor = 'pointer'));
      map.on('mouseleave', 'cerchi', () => (map.getCanvas().style.cursor = ''));
    });

    return () => map.remove();
  }, [stazioni, onSelect, onLegendToggle, urlStazione]);

  // la selezione cambia i filtri di 'cerchi' e 'selezionata' e fa partire il
  // polso (rAF): l'effect della mappa sopra non deve dipendere da `selezionata`
  // o ricreerebbe tutta la mappa a ogni click
  useEffect(() => {
    const map = window.__map as maplibregl.Map | undefined;
    if (!map || !map.isStyleLoaded()) return;
    const chiave = selezionata ? `${selezionata.source}:${selezionata.id}` : null;

    map.setFilter(
      'cerchi',
      chiave
        ? ['!', ['==', ['concat', ['get', 'source'], ':', ['get', 'id']], chiave]]
        : true,
    );
    map.setFilter(
      'selezionata',
      chiave
        ? ['==', ['concat', ['get', 'source'], ':', ['get', 'id']], chiave]
        : ['==', ['get', 'id'], '__nessuna__'],
    );

    // polso: raggio fisso, respiro sull'opacity dell'alone
    let raf = 0;
    const t0 = performance.now();
    const tick = (t: number) => {
      const fase = (t - t0) / 1200; // periodo del respiro, ms
      const onda = (Math.sin(fase * 2 * Math.PI) + 1) / 2; // 0..1 morbido
      map.setPaintProperty('selezionata', 'circle-stroke-opacity', 0.35 + 0.65 * onda);
      map.setPaintProperty('selezionata', 'circle-opacity', 0.55 + 0.45 * onda);
      raf = requestAnimationFrame(tick);
    };
    if (chiave) raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [selezionata]);

  return <div id="mappa" ref={mapDiv} />;
}
