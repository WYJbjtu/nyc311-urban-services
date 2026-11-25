# CityQuery design system · accepted NYC atlas

CityQuery is a working atlas of **NYC 311 requests**. A reader should be able to tell which place, population, time window and unit a number describes. Use an atlas index, not a dashboard full of interchangeable cards. The implemented reference is `frontend/src/styles.css` and the four routes in `frontend/src/App.tsx`.

## Type and assets

- **Source Sans 3**: navigation, controls, legends, text, tables, numbers, status messages. Body 1rem/1.45, supporting text .9rem; normal weight for values, 600 for controls/headings. Tabular numerals; group integer counts but never reformat an identifier as a number.
- **Source Serif 4**: CityQuery wordmark, page headings, geographic names and index entries. Page headings 2.25rem, geographic heading 1.8rem. A single large number is appropriate for a confirmed regional count (2.65rem), not for every attribute. Page names are stable: **Explore**, **Quick Analysis**, **Detailed Search**, **Database Lab**. In particular, the Quick Analysis heading never repeats filter selections.
- No CDN or runtime font request to a third party. Vite bundles the normal Latin variable WOFF2s from pinned [`@fontsource-variable/source-sans-3`](https://fontsource.org/fonts/source-sans-3) and [`source-serif-4`](https://fontsource.org/fonts/source-serif-4) packages. Font display is `swap`; system sans/Georgia and platform glyph fallback remain available. Both packages ship identical SIL OFL 1.1 notices, redistributed at `frontend/public/licenses/source-fonts-OFL.txt`. No font modification or subsetting step in this repo.
- Named imports from `lucide-react`: outline icons, typically 16–20px, 1.5–2px strokes. Pair with a visible label; decorative SVGs are hidden from assistive technology. The refresh icon button has an accessible name. Redistribute the package's ISC/Feather MIT notices at `frontend/public/licenses/lucide.txt`. The icon, font and Leaflet notices ship in `dist/licenses/`.

## Palette and spacing

| Token | Value | Use |
|---|---|---|
| `--ink` | `#263C36` | Primary text, section rule |
| `--accent` / `--accent-text` | `#397D75` / `#306E66` | Focus, active underline, one important metric / darker small text and links on warm backgrounds |
| `--canvas` / `--surface` | `#F7F6F2` / white | Warm page behind white information sheets |
| `--muted` | `#556760` | Secondary explanations and units, not faint placeholder data |
| `--rule` / `--control-rule` | `#D6DAD3` / `#788981` | Quiet separators / identifiable input boundaries |
| `--water` / `--parks` | `#C6DCE5` / `#C5D8BB` | Future basemap water / park fills |
| `--buildings` / `--streets` / `--land` | `#D8D4CA` / `#FFFDF8` / `#EAE9E1` | Future building footprints / street lines / land |

Cartographic colors describe features, **not request density**. Reserve a separate, labelled sequential scale for measured aggregates; distinguish missing/suppressed from zero with a label or pattern. No imitation street texture or generated borough shapes while the map is unavailable.

Use the 4, 8, 12, 16, 24, 32, 48px spacing tokens (`--s1` … `--s7` at default font size). Group related evidence on one sheet, with 1px rules between it rather than a tile per metric. Sheet and form corners use `--radius: 5px`. No gradients, frosted surfaces, ornamental badges, shadows or animated loading placeholders.

## Layout and interaction

- Masthead: wordmark and edition at left, process status and refresh at right. One **visible** primary navigation row on desktop; wraps to a two-by-two grid at small widths, with the same labels and order. Active state uses an underline as well as color; `aria-current="page"` announces it. Native links support history and opening in another tab.
- Explore gives the largest sheet to real interactive geography, alongside a collapsible statistics column. At phone widths the map/legend and native region selectors precede the statistics. Attribution stays on the map; the street layer is muted so the polygon outline remains visible. Volume breaks follow the visible positive regional distribution, with a distinct zero; closed percent and median hours have fixed labelled intervals. A gray unavailable feature is not zero. Charts carry numeric values and tables remain available without reading color.
- Use one `h1` and meaningful `h2`s, landmark elements, a keyboard skip link, visible focus rings and focus transfer to main after client navigation. Prefer native labelled select/search/date fields and ordinary buttons. Button group with `aria-pressed` for analysis views; do not use tab semantics without tab keyboard behavior. Controls remain operable without hover. No information conveyed by an icon/color alone.
- Keep selected place, dates and problem **in the controls**. “All NYC” and “All problems” mean no corresponding predicate, not a literal source label. Keep the chosen problem when another filter yields zero; show when the **count is unknown** instead. Exact date labels take precedence over the name of the preset.

## Data presentation rules

| State | Presentation |
|---|---|
| Loading | Brief live status; no number or placeholder chart. |
| Successful, zero | Show zero only for a measured count; explain whether the snapshot is empty or a valid filtered cohort has no matches. No fake example rows. |
| Successful, undated | Keep the accepted count; dates unavailable. No date preset inferred. |
| Dependency unavailable | Identify DB/schema or capability if known. Do not label this “no results.” Process liveness is independent. |
| Read/contract error | Concise read error and manual retry; do not echo server bodies/SQL or retain another scope's answer. |

For reports: use a semantic table with caption, scoped headers, right-aligned numeric columns (`.data-table .number`), units in the header, horizontal rules and no vertical grid. Sort complete result sets by meaningful keys; use a labelled header button and `aria-sort`. Don't claim global ranking by sorting a truncated result or one page. Keep keyset search in contract order. Use horizontal bars for ranked counts, a calendar trend for monthly observations, a table first for cross-tabs and duration denominators. A chart and its accessible table must share one result, ordering, filters and truncation notice. Do not join across missing buckets as if they were zero; label edge months, wall-clock hours, eligible counts and exclusions. Source labels, null, `UNKNOWN` and `Unspecified` stay distinct.
