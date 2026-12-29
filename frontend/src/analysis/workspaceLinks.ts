// Map bookmarks are local filters only: never submit a chat or a live lookup.
export function replacement(search: string, transitMap = false) {
  const p = new URLSearchParams(search);
  const metric = p.get('metric');
  const view = p.get('view');
  const transitView = ['network', 'ridership', 'reliability', 'live', 'history'].includes(view ?? '');
  const transport = transitMap || metric === 'transit' || metric === 'transportation' ||
    (!metric && !p.has('overlay') && (transitView || ['origin', 'destination', 'station', 'route', 'mode'].some(k => p.has(k))));
  if (!transport) {
    // Preserve the native layer, not its retired optional transit overlay.
    // readView still validates the remaining filters, including duplicates.
    if (p.has('overlay')) {
      for (const key of ['overlay', 'mode', 'route', 'station', 'date']) p.delete(key);
      if (transitView) p.delete('view');
      search = p.toString();
    }
    if (p.has('area')) return `#/quick-analysis?${p}`;
    return search ? `#/explore?${search}` : '#/explore';
  }
  const q = new URLSearchParams({ metric: 'transit' });
  const copy = (...keys: string[]) => {
    for (const key of keys) {
      const value = p.get(key);
      if (value && p.getAll(key).length === 1) q.set(key, value);
    }
  };
  if (p.get('origin') || p.get('destination')) {
    copy('origin', 'destination', 'time', 'date', 'preference', 'modes', 'max_transfers', 'walk_m', 'typical', 'limit_min', 'alternative');
  } else if (view === 'ridership' || view === 'reliability' || view === 'history') {
    q.set('view', 'history');
    const bus = p.get('mode') === 'bus';
    q.set('kind', view === 'reliability' ? 'reliability' : bus ? 'bus' : p.has('station') ? 'station' : 'yoy');
    copy('mode', 'route', 'station', 'borough', 'district', 'start', 'end', 'indicator', 'kind', 'period', 'day', 'hour');
  } else if (view === 'live') {
    copy('station', 'route', 'view');
  } else if (p.get('station') && p.getAll('station').length === 1) {
    q.set('nearby', p.get('station')!);
    copy('date');
  } else if (p.get('route') || p.has('mode') || view === 'network' || transitMap || !p.has('borough')) {
    copy('route', 'date', 'mode', 'q');
    return `#/detailed-search?${q}`;
  } else copy('borough', 'date');
  return `#/quick-analysis?${q}`;
}
