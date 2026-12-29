// Only analytical marks use source colors. Shell, focus and navigation stay green.
const inks = {
  transit: ['#e4ebf2', '#acc8da', '#6899b7', '#3b708d', '#244e69'],
  requests: ['#d4eee6', '#94d4c3', '#53b1a1', '#208879', '#085e58'],
  housing: ['#f8e4cf', '#f2bd90', '#df8d55', '#c45f32', '#923916'],
  census: ['#e0e8fc', '#b3caf4', '#7c9fe0', '#516fc1', '#334b97'],
  market: ['#eee1f0', '#d4b6df', '#b78ac5', '#925da6', '#69387e'],
  rain: ['#d6eff8', '#99d5ec', '#55afd7', '#237cba', '#14518e'],
  temperature: ['#3564a2', '#80bddc', '#f4edcd', '#e89b56', '#ae452d'],
};
function family(metric: string): keyof typeof inks {
  if (metric === 'transit') return 'transit';
  if (['hpd', 'violations', 'severity', 'class_c', 'buildings', 'per_100_buildings'].includes(metric)) return 'housing';
  if (['acs', 'population', 'units', 'acs_rent'].includes(metric)) return 'census';
  if (['rental', 'asking', 'zori', 'hud', 'safmr'].includes(metric)) return 'market';
  if (['temperature', 'association', 'TAVG', 'TMIN', 'TMAX'].includes(metric)) return 'temperature';
  if (['rain', 'weather', 'PRCP', 'SNOW', 'SNWD'].includes(metric)) return 'rain';
  return 'requests';
}
export const paletteFor = (metric: string): string[] => inks[family(metric)];
export const toneFor = (metric: string): string => paletteFor(metric)[4];

// Categorical lines must be separable, not ordered like a choropleth.
export function seriesColors(metric: string): string[] {
  const colors = [toneFor(metric), inks.requests[4], inks.census[3], inks.housing[3], inks.market[4], '#707522'];
  return [...new Set(colors)].slice(0, 5);
}

// Independent CityQuery mode colors, not operator route badges or logos.
export const transitInk = (mode: string) => ({
  subway: '#305897', bus: '#99531d', sir: '#8b4564', ferry: '#00697b', lirr: '#6b4c93', mnr: '#286745', walk: '#213a35',
}[mode] ?? inks.transit[4]);
export const mapInk = {
  zero: '#fffcf3', missing: '#c4cacb', reference: '#e8ece8', suppressed: '#80768a',
  selected: '#172f40', focus: '#063b78', water: '#deebe9',
};
export type Scale = { stops: number[]; colors: string[]; color: (v: number | null) => string };

/** Supply the whole comparison population, never just the selected district.
 * Breaks are lower bounds. Counts exclude zero, which has its own swatch. */
export function scaleFor(metric: string, values: (number | null)[], cityCount?: number): Scale {
  const positive = values.filter((v): v is number => v != null && v > 0).sort((a, b) => a - b);
  let stops: number[];
  if (metric === 'temperature') stops = [0, 10, 20, 30]; // freezing, cool, mild, warm, hot (°C)
  else if (metric === 'tract_population') stops = [1000, 2500, 4000, 6000];
  else if (metric === 'tract_units') stops = [500, 1000, 1500, 2500];
  else if (metric === 'closed') stops = [60, 80, 90, 98];
  else if (metric === 'hours') stops = [1, 6, 24, 72];
  else if (metric === 'requests' && cityCount != null) {
    // A fixed city reference includes unassigned requests. Not a mean of the displayed boards.
    stops = [0.25, 0.65, 1, 1.5].map(f => Math.round(f * cityCount / 59)).filter(n => n > 1);
  } else {
    stops = positive.length ? [1, 2, 3, 4].map(i => positive[Math.floor(i * positive.length / 5)])
      .map(v => Math.floor(v * 100) / 100).filter(v => v > positive[0]) : [];
  }
  stops = [...new Set(stops)];
  const palette = paletteFor(metric.replace(/^tract_/, ''));
  const colors = Array.from({ length: stops.length + 1 }, (_, i) => palette[stops.length ? Math.round(i * 4 / stops.length) : 2]);
  return { stops, colors, color: (v) => v == null ? mapInk.missing : v === 0 && metric !== 'temperature'
    ? mapInk.zero : colors[stops.filter(t => v >= t).length] };
}
