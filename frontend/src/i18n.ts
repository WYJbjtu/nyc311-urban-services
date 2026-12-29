/// <reference types="vite/client" />
import { createContext, useContext, useSyncExternalStore } from 'react';

export type Language = 'en' | 'zh-CN';
export const preferenceKey = 'cityquery.language';
const languages = ['zh-CN', 'en'] as const;
const subscribers = new Set<() => void>();

export function initialLanguage(saved: string | null, browser: string): Language {
  if (saved === 'zh-CN' || saved === 'en') return saved;
  return /^zh(?:-|$)/i.test(browser) ? 'zh-CN' : 'en';
}
function readPreference(): Language {
  let saved: string | null = null;
  try { saved = window.localStorage.getItem(preferenceKey); } catch { /* private browsing */ }
  return initialLanguage(saved, typeof navigator === 'undefined' ? 'en' : navigator.language);
}
let language = readPreference();
if (typeof document !== 'undefined') document.documentElement.lang = language;
export const currentLanguage = () => language;
export const locale = () => language === 'en' ? 'en-US' : 'zh-CN';
export function setLanguage(next: Language) {
  if (!languages.includes(next)) return;
  try { window.localStorage.setItem(preferenceKey, next); } catch { /* in-memory fallback */ }
  if (language === next) return;
  language = next;
  document.documentElement.lang = next;
  subscribers.forEach(notify => notify());
}
function subscribe(notify: () => void) {
  subscribers.add(notify);
  return () => { subscribers.delete(notify); };
}
/** Subscribe once in App. Consumers with memoized presentation can use language as a dependency. */
export const useLanguage = () => useSyncExternalStore(subscribe, currentLanguage, currentLanguage);

// English source messages double as readable fallbacks. Only local, reviewed resource modules
// enter this catalogue. In particular, never translate input values, record IDs or answer prose.
export const catalogues = import.meta.glob<Record<string, string>>('./i18n/*.ts', { eager: true, import: 'default' });
const chinese: Record<string, string> = Object.assign(Object.create(null), ...Object.values(catalogues));
const canonical = new Map(Object.entries(catalogues['./i18n/categories.ts'] ?? {}).map(([k, v]) => [k.toUpperCase(), v]));
const geography = new Map(['New York City', 'Manhattan', 'Bronx', 'Brooklyn', 'Queens', 'Staten Island']
  .map(name => [name.toUpperCase(), name]));
type Values = Record<string, string | number | null | undefined>;
export const PresentationLanguage = createContext<Language | null>(null);
export function useLabels() {
  return labelsFor(useContext(PresentationLanguage) ?? currentLanguage());
}
export function labelsFor(language: Language) {
  const t = (english: string, values?: Values) => translate(language, english, values);
  const locale = () => language === 'en' ? 'en-US' : 'zh-CN';
  return { t, locale, currentLanguage: () => language,
    categoryLabel: (value: string | null | undefined) => category(language, value),
    publicName: (name?: string) => publicLabel(name, t),
    numberLabel: (n: number, digits = 2) => n.toLocaleString(locale(), { maximumFractionDigits: digits }),
    usd: (n: number, digits = 0) => n.toLocaleString(locale(), { style: 'currency', currency: 'USD', maximumFractionDigits: digits }),
    nyClock: (instant?: string | null, includeDate = true) => clock(instant, includeDate, locale()),
  };
}
export const forChinese = (zh: boolean) => labelsFor(zh ? 'zh-CN' : 'en');
export function t(english: string, values?: Values): string {
  return translate(language, english, values);
}
function translate(language: Language, english: string, values?: Values): string {
  if (!english) return english;
  const text = language === 'en' ? english : chinese[english] ?? chinese[geography.get(english.toUpperCase()) ?? ''] ?? canonical.get(english.toUpperCase()) ?? english;
  return values ? text.replace(/\{(\w+)\}/g, (_, key: string) => String(values[key] ?? '—')) : text;
}
/** A publisher's place name is not a UI message. Translate only our reference-point suffix. */
export function publicName(name?: string): string { return publicLabel(name, t); }
function publicLabel(name: string | undefined, t: (key: string) => string): string {
  return (name ?? '').replace(/ · (public reference point|outside gate)(?= → |$)/g, (_, suffix: string) => ` · ${t(suffix)}`);
}
export function categoryLabel(value: string | null | undefined): string { return category(language, value); }
function category(language: Language, value: string | null | undefined): string {
  const t = (key: string) => translate(language, key);
  if (!value) return t('Not reported');
  if (language === 'zh-CN') {
    const label = canonical.get(value.toUpperCase()) ?? t(value);
    return /^(plumbing|elevator|asbestos)$/i.test(value) && label !== value ? label + ' · ' + value : label;
  }
  return value.toUpperCase() === 'HEAT/HOT WATER' ? 'Heat and hot water' : value;
}
export function numberLabel(value: number, maximumFractionDigits = 2) {
  return value.toLocaleString(locale(), { maximumFractionDigits });
}
export function usd(value: number, digits = 0) {
  return value.toLocaleString(locale(), { style: 'currency', currency: 'USD', maximumFractionDigits: digits });
}
/** Calendar periods in local datasets are floating New York dates, not UTC instants. */
export function dateLabel(day: string, lang: Language = language) {
  if (!/^\d{4}-\d\d(-\d\d)?$/.test(day)) return day;
  const instant = Date.parse(day + (day.length === 7 ? '-01' : '') + 'T12:00:00Z');
  return Number.isFinite(instant) ? new Date(instant).toLocaleDateString(lang === "en" ? "en-US" : "zh-CN", {
    timeZone: 'America/New_York', year: 'numeric', month: 'short', day: day.length === 7 ? undefined : 'numeric',
  }) : day;
}
/** Feed receipts carry explicit offsets; changing the browser zone must not move a departure. */
export function nyClock(instant: string | null | undefined, includeDate = true) {
  return clock(instant, includeDate, locale());
}
function clock(instant: string | null | undefined, includeDate: boolean, region: string) {
  if (!instant || !Number.isFinite(Date.parse(instant))) return '—';
  return new Date(instant).toLocaleString(region, { timeZone: 'America/New_York',
    ...(includeDate && { month: 'short', day: 'numeric' }), hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
}
