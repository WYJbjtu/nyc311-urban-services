import { locale } from '../i18n';

// Tables keep every digit shipped by the API. Chart labels never set bar lengths.
export function exact(value?: number | null) {
  if (value == null) return '—';
  return Number.isInteger(value) ? value.toLocaleString(locale()) : String(value);
}

export function compact(value?: number | null, peers: (number | null)[] = []) {
  if (value == null) return '—';
  if (Number.isInteger(value)) return exact(value);
  const size = Math.abs(value);
  let places = size >= 10 ? 0 : size >= 0.1 ? 1 : Math.ceil(-Math.log10(size));
  // Preserve very small values, a near-100% remainder and genuine close comparisons.
  if (size < 100 && size >= 99.5) places = Math.ceil(-Math.log10(100 - size));
  while (places < 6 && peers.some(n => n != null && n !== value && n.toFixed(places) === value.toFixed(places))) ++places;
  return places > 6 ? value.toPrecision(2) : String(+value.toFixed(places));
}
