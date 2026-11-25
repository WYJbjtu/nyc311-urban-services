import type { XY } from './cartography';

// Public orientation anchors, independent of request data. Sources and derivation:
// docs/map-data-sources.md. `views` are presentation choices, not district assignments.
interface Landmark {
  name: string;
  short: string;
  at: XY;
  symbol: 'park' | 'bridge' | 'monument' | 'building';
  city: boolean;
  views: string[];
}
export const landmarks: Landmark[] = [
  {
    name: 'Central Park',
    short: 'Central Park',
    at: [-73.96552, 40.78253],
    symbol: 'park',
    city: true,
    views: ['MANHATTAN'],
  },
  {
    name: 'Prospect Park',
    short: 'Prospect Park',
    at: [-73.97107, 40.66187],
    symbol: 'park',
    city: true,
    views: ['BROOKLYN'],
  },
  {
    name: 'Flushing Meadows Corona Park',
    short: 'Flushing Meadows',
    at: [-73.84175, 40.74828],
    symbol: 'park',
    city: true,
    views: ['QUEENS'],
  },
  {
    name: 'Van Cortlandt Park',
    short: 'Van Cortlandt',
    at: [-73.89114, 40.89336],
    symbol: 'park',
    city: true,
    views: ['BRONX'],
  },
  {
    name: 'Snug Harbor Cultural Center',
    short: 'Snug Harbor',
    at: [-74.10313, 40.64216],
    symbol: 'building',
    city: true,
    views: ['STATEN ISLAND'],
  },
  {
    name: 'Statue of Liberty National Monument',
    short: 'Statue of Liberty',
    at: [-74.04528, 40.68985],
    symbol: 'monument',
    city: true,
    views: ['MANHATTAN'],
  },
  {
    name: 'Brooklyn Bridge',
    short: 'Brooklyn Bridge',
    at: [-73.99675, 40.70607],
    symbol: 'bridge',
    city: true,
    views: ['BROOKLYN', 'MANHATTAN'],
  },
  {
    name: 'Riverside Park',
    short: 'Riverside Park',
    at: [-73.96863, 40.80685],
    symbol: 'park',
    city: false,
    views: ['MANHATTAN'],
  },
  {
    name: 'Marine Park',
    short: 'Marine Park',
    at: [-73.91835, 40.59573],
    symbol: 'park',
    city: false,
    views: ['BROOKLYN'],
  },
  {
    name: 'Forest Park',
    short: 'Forest Park',
    at: [-73.86094, 40.69876],
    symbol: 'park',
    city: false,
    views: ['QUEENS'],
  },
  {
    name: 'Pelham Bay Park',
    short: 'Pelham Bay',
    at: [-73.79577, 40.86974],
    symbol: 'park',
    city: false,
    views: ['BRONX'],
  },
  {
    name: 'LaTourette Park & Golf Course',
    short: 'LaTourette Park',
    at: [-74.14321, 40.5814],
    symbol: 'park',
    city: false,
    views: ['STATEN ISLAND'],
  },
];
