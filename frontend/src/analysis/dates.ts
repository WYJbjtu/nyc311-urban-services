export interface Coverage { first: string; last: string; maxDays?: number }

// The academic reader retains its one-year ceiling. Only verified multi-year
// editions and the research aggregate endpoints admit a two-year window.
export const RESEARCH_DAYS = 731;

export interface DayRange { from: string; through: string }
const DAY = 86_400_000;

// UTC is used only as a calendar arithmetic tool on YYYY-MM-DD, never to rezone
// a source timestamp. Bounds sent to the API are offset-free midnight dates.
function dayNumber(day: string): number {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || day.startsWith('0000')) return NaN;
  const n = Date.parse(`${day}T00:00:00Z`);
  return Number.isFinite(n) && new Date(n).toISOString().startsWith(day) ? n / DAY : NaN;
}
export const validDay = (day: string) => Number.isFinite(dayNumber(day));
const dayString = (n: number) => new Date(n * DAY).toISOString().slice(0, 10);

export function preset(coverage: Coverage, days: 7 | 30): DayRange {
  const through = coverage.last.slice(0, 10);
  const start = Math.max(dayNumber(coverage.first.slice(0, 10)), dayNumber(through) - days + 1);
  return { from: dayString(start), through };
}

export function windowFor(range: DayRange, coverage?: Coverage, maxDays = coverage?.maxDays ?? 366): { start: string; end: string } | null {
  const first = dayNumber(range.from), last = dayNumber(range.through);
  if (!Number.isFinite(first) || !Number.isFinite(last) || last < first || last - first >= maxDays ||
      (coverage && (range.from < coverage.first.slice(0, 10) || range.through > coverage.last.slice(0, 10))) ||
      range.through === '9999-12-31') return null;
  return { start: range.from, end: dayString(last + 1) };
}
