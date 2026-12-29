// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { atlasLink, boundsFor, fitPeriod, localReview, readView, resolution, scopeOf, validPeriod } from '../src/analysis/atlasLayers';
import { mapInk, paletteFor, scaleFor, seriesColors } from '../src/analysis/palettes';
import { areaCode, decodeLayer, surveyAtlas, surveyShapes } from '../src/api/mapLayers';
import type { Dataset } from '../src/api/research';
import type { Snapshot } from '../src/api/snapshot';
import { AtlasSummary, display } from '../src/components/AtlasSummary';
import { AtlasFilters } from '../src/components/AtlasControls';

const snapshot: Snapshot = { accepted: 12, edition: { verified: true, months: ['2026-11-01'], partial: ['2026-12-01'], version: 'test' },
  coverage: { first: '2025-01-01', last: '2026-12-22', maxDays: 731 } };
const fixture = (id: string, last = '2026-11-30'): Dataset => ({ id, edition: 'test', notes: [],
  first: '2025-01-01', last, complete_through: '2026-11-30' });
const sources = [fixture('311','2026-12-22'),fixture('streeteasy'),fixture('hpd','2026-12-21'),
  { ...fixture('weather','2026-12-22'), grid_last: '2026-12-19', grid_scaled_through: '2026-11-30',
    sources: { grid: {}, ghcnd: { PRCP: { last: '2026-12-12' } } } }];
const read = (query: string) => readView(new URLSearchParams(query), snapshot);
const at = (query = '') => read('borough=BROOKLYN&district=302&' + query)!;
afterEach(cleanup);

it('round trips native map links without passing layer controls to a record query', () => {
  for (const query of ['category_label=Noise', 'metric=class_c', 'metric=asking&bedrooms=0', 'metric=rain&weather=station',
    'metric=population&vintage=acs5_2024', 'metric=buildings&category=MAINTENANCE&severity=B']) {
    const v = at(query);
    expect(read(atlasLink(v).split('?')[1])).toEqual(v);
    expect(scopeOf(v)).not.toHaveProperty('metric');
  }
  expect(at('metric=class_c')).toMatchObject({ metric:'violations',severity:'C' });
});

it('does not silently widen malformed links, request-only search filters or unsupported native units', () => {
  for (const query of ['borough=BRONX&district=302', 'district=102', 'metric=rain&metric=rain', 'status=Closed',
    'metric=acs_rent&unit=cdta&vintage=acs5_2024', 'metric=population&unit=cdta', 'metric=zori&bedrooms=1',
    'metric=violations&weather=station', 'metric=class_c&severity=A', 'metric=rain&category_label=Noise', 'metric=unknown'])
    expect(read(query)).toBeNull();
});

it('separates map depth and 311 disclosure from the actual statistical level', () => {
  for (const metric of ['per_person','per_home','asking','acs_rent','population','temperature','rain'])
    expect(resolution(at('metric=' + metric))).toBe('borough');
  expect(resolution(at('metric=violations'))).toBe('district');
  expect(resolution(at('metric=temperature&weather=station'))).toBe('station');
  expect(resolution(at('metric=units&vintage=acs5_2024'))).toBe('cdta');
  expect(localReview(at('from=2025-01-01&through=2026-01-01'))).toBe(true);
  for (const q of ['from=2025-01-01&through=2026-01-02', 'metric=closed', 'category_label=Noise', 'metric=violations'])
    expect(localReview(at(q))).toBe(false);
});

it('uses source-specific dates, normalizes months only on explicit switches and never accepts an invalid interval', () => {
  expect(boundsFor(at('metric=rain&weather=station'),sources)?.through).toBe('2026-12-12');
  expect(boundsFor(at('metric=temperature&weather=station'),sources)?.through).toBe('2026-12-22');
  expect(boundsFor(at('metric=temperature'),sources)?.through).toBe('2026-12-19');
  const rent = at('metric=asking&bedrooms=0&from=2026-09-03&through=2026-12-20');
  const {range,note} = fitPeriod(rent,sources);
  expect(range).toEqual({from:'2026-11-01',through:'2026-11-30'});
  expect(note).toMatch(/Adjusted/);
  expect(validPeriod(rent,sources)).toBe(false);
  expect(validPeriod({...rent,...range},sources)).toBe(true);
  expect(validPeriod(at('from=2026-12-03&through=2026-11-30'),sources)).toBe(false);
  expect(validPeriod(at('from=2025-02-29'),sources)).toBe(false);
  expect(validPeriod(at(),[])).toBe(false);
});

it('uses distinct palettes, stable city references, meaningful zero, negative temperatures and nulls', () => {
  const ids = ['requests','buildings','units','zori','rain','temperature'];
  expect(new Set(ids.map(k => paletteFor(k)[4])).size).toBe(ids.length);
  for (const id of ids) expect(new Set(seriesColors(id)).size).toBe(5);
  const scale = scaleFor('requests',[1,5,10],5900);
  expect(scale.stops).toEqual([25,65,100,150]);
  expect(scale.color(150)).toBe(scaleFor('requests',[1,500,1000],5900).color(150));
  expect(scale.color(null)).toBe(mapInk.missing);
  expect(scale.color(0)).toBe(mapInk.zero);
  const temp = scaleFor('temperature',[-4,0,15]);
  expect(temp.color(-1)).not.toEqual(temp.color(0));
  expect(temp.color(0)).not.toEqual(mapInk.zero);
  expect(scaleFor('rain',[0,null,1,1,1]).stops).toEqual([]);
  expect(display(null)).toBe('—'); expect(display(.001)).not.toBe('0');
});

it('keeps census shapes keyed by native identifiers and rejects ambiguous layer data', () => {
  const items = [{ code:'BK02', borough:'BROOKLYN', district:302, name:'Test', anchor:[-73.9,40.68], geometry:{type:'Polygon',coordinates:[]} }];
  const atlas = surveyAtlas({type:'FeatureCollection',features:[]},surveyShapes({items}));
  expect(areaCode(atlas.features[0])).toBe('BK02');
  expect(() => surveyShapes({items:[{...items[0],district:202}]})).toThrow();
  const layer = {source:'Test',unit:'people',notes:[]};
  const row = {code:'BK02',name:'Test',value:null,borough:'BROOKLYN'};
  expect(decodeLayer({...layer,rows:[row]}).rows[0].value).toBeNull();
  for (const rows of [[row,row],[{...row,value:NaN}],[{...row,moe:-1}],[{...row,lat:41}]])
    expect(() => decodeLayer({...layer,rows})).toThrow();
});

it('does not show incident dates or allow CDTA medians in census controls', () => {
  const edit = vi.fn();
  render(<AtlasFilters v={at('metric=units&vintage=acs5_2024')} snapshot={snapshot} bounds={null} valid edit={edit} reset={vi.fn()} />);
  expect(screen.queryByLabelText('From')).toBeNull();
  fireEvent.change(screen.getByLabelText('Metric'),{target:{value:'acs_rent'}});
  expect(edit).toHaveBeenCalledWith({metric:'acs_rent',unit:'county'},true);
});

it('names a cross-borough reference as a station, never as a district reading or NYC range', () => {
  const v = at('metric=temperature&weather=station');
  const row = {code:'SITE',name:'Test station',borough:'QUEENS',value:-4,n:5,partial:true};
  const data = {source:'Test',unit:'°C',notes:[],rows:[row,{...row,code:'OUT',borough:null,value:25}]};
  render(<AtlasSummary v={v} snapshot={snapshot} scale={scaleFor('temperature',[-4])} data={data} selectedCode="SITE" row={row}
    highlight="" hover={vi.fn()} activate={vi.fn()} stations={[row]} />);
  expect(screen.getByText(/No reporting site in Brooklyn/).textContent).toMatch(/Queens · SITE.*Nearby reference only/);
  expect(screen.getByText('5 observed days')).toBeTruthy();
  expect(screen.queryByText(/25/)).toBeNull();
});
