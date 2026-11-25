import { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import type { Area } from '../analysis/cartography';

export function useStreetMap(selected: Area) {
  const ref = useRef<HTMLDivElement>(null),
    map = useRef<L.Map | null>(null);
  const [tileError, err] = useState(false);
  useEffect(() => {
    if (!ref.current) return;
    const m = L.map(ref.current, {
      minZoom: 9,
      maxZoom: 18,
      scrollWheelZoom: false,
      zoomSnap: 0.25,
      maxBounds: [
        [40.35, -74.35],
        [40.99, -73.59],
      ],
    });
    map.current = m;
    m.fitBounds(L.geoJSON(selected).getBounds(), { padding: [20, 20], maxZoom: 16 });
    m.attributionControl.setPrefix(false);
    m.attributionControl.addAttribution('Boundaries: NYC Planning');
    const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      keepBuffer: 1,
      attribution:
        '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(m);
    tiles.on('tileerror', () => err(true));
    const ro = new ResizeObserver(() => m.invalidateSize());
    ro.observe(ref.current);
    return () => {
      ro.disconnect();
      m.remove();
      map.current = null;
    };
  }, [selected]);
  return { ref, map, tileError };
}
