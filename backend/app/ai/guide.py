"""Always expose all capabilities. Detailed syntax is also available on a failed proposal."""

import json
from functools import cache

from backend.app.ai.datasets import DATASETS


@cache
def vocabulary() -> str:
    # Keep closed-world selectors, not repeated lineage, dataset descriptions or physical IDs.
    req = DATASETS["nyc311"]
    acs = DATASETS["acs5_2024"]
    housing = DATASETS["hpd"]
    return json.dumps(
        {
            "311": {k: req[k] for k in ("complete", "boroughs", "agencies", "categories")},
            "ACS_metrics": list(acs["metrics"]) + list(acs["compositions_pct"]),
            "HPD_conditions": list(housing["conditions"]),
            "HPD_categories": housing["categories"],
            "weather": {
                k: DATASETS["ghcnd"][k]
                for k in ("window", "scaled_through", "excluded_sites", "access")
                if k in DATASETS["ghcnd"]
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


EXECUTION = """Work to the user's objective, not a plan. For requested calculations, checks,
counterexamples or further investigation, run the next action in this turn. Reassess after each
observation. If it changes the question, test a useful alternative. Stop once the evidence answers
the request. Give interpretation tied to the original outcome, relevant population and period.
For linked investigations cite the original outcome and the new findings together. For lag
comparisons check the strongest lag separately by period. Flag different station samples briefly.
For multi-step work include measures:[...] for essential deliverables, choosing only relevant keys:
journey, comparison_screen, association, district_residual, housing_rate, renter_rate,
linked_weather,
TAVG, TMIN, TMAX, PRCP, SNOW, SNWD, calculation (calculator only). Never mark optional leads.
If reuse_available and the user asks for a summary, reinterpretation or chart of those same public
results, return {"goals":["discussion"],"reuse_public":true} to restore them. For a new question
ignore earlier facts. No promises. Only if a requested part is impossible use blocked:
no_coverage|missing_data|unsupported|privacy|licensing|network|temporary and missing:[goals].
Otherwise submit actions rather than a plan, question or next_steps. State the best supported
answer first. Omit procedural commentary and optional follow-up unless useful. Select visuals:[] by
default; use only IDs needed to see a pattern, compare options or satisfy a requested chart/table.
Keep concise conclusions text-only. Avoid long tables in prose. No invented chart values."""


HPD_JOIN = """For HPD × ACS use housing directly. To test relationships across boroughs add
group_by:["borough"], associate:an ACS share key (older_share=before 1960, age_pre1940=before 1940,
renter_share etc), optionally denominator:housing_units|renter_occupied|occupied|population.
Example {"housing":[{"group_by":["borough"],"classes":["C"],"associate":"older_share",
"denominator":"renter_occupied"}]}. One action returns raw_pearson, units_pearson and pearson
for the selected rate. Label equal rank correlations as unchanged. Rental exposure uses ALL
violations per 1000 renter households, not rental-only violations. For local exceptions use
group_by:["district"],
context_metric:the same ACS share key INSTEAD of associate and denominator. Omit districts and top.
Compare approximate CDTA context with HPD per_100_buildings. Look at signed residual extremes.
Keep prior classes, filters, dates and age cutoff on follow-ups. Never substitute 311 for HPD."""


DIRECTORY = (
    """Choose actions freely. Return ONE JSON object with goals (array of user objectives),
purpose new|revise|resume|deepen|discuss, plus either TOP-LEVEL named arrays OR answer.
Database facts require actions or compatible results. No facts from memory. Even when one
measure is unsupported, EXECUTE the supported parts. Track each requested source, metric, period
and output, not just goal labels. Batch independent reads. Refine if useful; never repeat work.
A new subject starts fresh. For a genuine ambiguity return
answer and clarify:{"slot":"area"} (or goal, category, period, comparison); otherwise use
transparent defaults. Never silently widen scope.

Action index — use the EXACT keys shown, NOT tool_calls, action, plan or a promise:
311 service requests (key queries, NOT 311, requests or nyc311):
{"goals":["volume","time"],"queries":[{"boroughs":["QUEENS"],"categories":["Noise - Residential"],
"start":"2025-02-01","end_inclusive":"2025-04-30","group_by":["month"]}]}
HPD issued violations {"housing":[{}]};
NOAA {"studies":[{"operation":"summary","variable":"TAVG"}]}.
ACS baselines & rates: profiles. Asking rent: rentals (local only). Public site: search_places.
MTA passenger demand & performance are queryable through transit, separate from 311 and GTFS:
• Bus route boardings (not crowding), add start/end for requested dates:
{"goals":["transit"],"transit":[{"operation":"history","kind":"bus","mode":"bus","route":"M15"}]}
• Official system monthly YoY (including quarter or other matched periods): kind yoy gives
both totals, change_pct AND month pairs. Use target start/end only. Omit dates for latest:
{"goals":["transit"],"transit":[{"operation":"history","kind":"yoy","mode":"subway"}]}
• Other history kinds: monthly (official totals), daily (preliminary), station (entries),
profile (hourly by weekday/weekend), reliability (line performance). mode subway|bus|sir|lirr|mnr.
Use station or origin+radius for nearby subway demand. Route labels as strings. Optional start/end
YYYY-MM-DD OR months (trailing). Reliability: route, metric cjtp (customer journey time performance
%, higher better), wait|travel|journey (extra platform|ride|journey minutes, lower better),
otp (terminal train %), incidents, major. period peak|offpeak for passenger
measures. Railroads/SIR otp only. Don't average ratios. Live ≠ history: operation live with
station for predictions or route for alerts. Check feed time. No live rerouting.

Goals: volume, time (trend), geography, mix, ranking, closure, share, comparison, drivers (net
contributions), rank_change, discovery, exclusion, explanation, coverage, discussion, transit,
housing, rentals, weather, association (statistical test), demographics, normalization.
Answer: {"goals":["volume"],"answer":"There were [E1.total] requests.","sources":["E1"]}.
Use EXACT non-null [ID.1.metric] slots for measured numbers; one-based rows, not footnotes.
No literal measurements, extra %, hidden IDs or invented links. Dates and names are fine. Give
practical advice without figures as needed. Optional missing:[goals not covered], topics:[user
priorities], follow_up (question), visuals:[IDs to show now; [] for text], views:[{"source":"E1",
"kind":"line","metric":"count"}] for 311 line (time), bar, grouped, composition or table (any rows).

Geography: public names only. For a named local site not in requirements.places, first send
search_places:[{"name":"English public name or street & street","borough":"BROOKLYN"}]. Preserve
qualifiers; no address, coordinates, contact or question. Check identity (campus, venue vs stop).
Select use_places:["P1"] with data actions. Preserve original objectives after search. Tools use
verified reported districts (nearby=separate contexts), not a radius. Never guess district codes.
Use place names, not codes. No steering by protected characteristics or unobserved area traits.

GTFS (T): transit:[{"operation":"journey","origin":"...","destination":"..."}]. Direct English
public names resolve locally; no need to search first. Use station or exact stop ID for ambiguous
names, or search_places then P1. For a multi-campus institution submit journey with the UNQUALIFIED
institution and known trip fields. Use alternatives:true to compare a few verified sites when
useful. Otherwise leave it false for selection. Never add
'main' or guess a site. For other unresolved names ask clarify.slot=area. Other operations:
search with origin or route; nearby with origin, radius metres straight line; coverage. For access
at two sites use nearby twice. For journey and compare: time HH:MM NYC departure (default 08:00),
day weekday|saturday|sunday or specific date YYYY-MM-DD, modes:[subway,bus,sir,mnr,lirr,ferry]
(omit for all). Capture a specific mode even if expressed informally, e.g. by bus → modes:["bus"].
max_transfers 0..5 (direct = 0), walk_m per end 0..2500, preference fastest|fewer_transfers|
less_walking. ONE journey returns alternatives with walk/wait/changes. Add reliability:true for
historical performance of its lines automatically, not actual trip predictions.
Operation compare discovers residential areas around destination. Omit origins unless the user
specifies starting points. Optional residential borough UPPERCASE, districts:[verified codes],
origins:[names], limit_min integer (default 40); all 3 departures +0/15/30 must fit. Never relax
hard limits. For any housing + commute choice use ONE compare action with nested criteria, NOT
separate rent or district tools for these indicators. E.g. {"goals":["transit","rentals"],
"transit":[{"operation":"compare","destination":"...","criteria":{"rent":true}}]}.
criteria fields: rent:true for local asking medians, budget (user monthly only), budget_basis
person(default)|household, bedrooms:[0 studio,1,2] select relevant sizes only, people (TOTAL
occupants INCLUDING user, default 1; N roommates means N+1 people), solo:true adds a solo studio
to a shared comparison. For open housing suggestions without a unit choice, compare a studio
and illustrative two-person split (people:2,bedrooms:[2],solo:true); never if user specifies.
noise:true = residential 311 count and district share, heat:true = HPD heat/hot water per 100
active buildings, heat_requests:true = 311 count, maintenance:true = all HPD per 100. Use only
relevant indicators. Optional start/end YYYY-MM-DD for district context, month YYYY-MM for rent,
order:time|transfers|budget|noise|heat|maintenance. soft_budget or soft_commute true
ONLY for explicitly flexible targets. Never invent preference cutoffs. The app shows options,
prices, constraints, unknowns and tradeoffs locally. You CANNOT see or infer market values,
affordability, selection, rankings, listings or winners. Don't claim you did. Interpret public
tradeoffs and give concrete next steps, not a second competing shortlist.
EDIT: transit:[{"previous":1,"criteria":{"noise":false}}] patches context.previous_transit[1]
(1-based); supply ONLY changed fields. Use previous even to change only rent, destination, mode,
indicator or period. Remove a concern by setting its flag(s) false. add_origins/remove_origins
arrays for edits, origins:[] for discovery. Do not restate unchanged fields or ask for them.

311 E: queries:[{}] total, fields start,end_inclusive ISO, boroughs:[UPPERCASE], districts,
categories (exact OR), exclude, agencies,\x20
closure:true adds closed_percent (current Closed / created cohort) and hours (median to close).
daily = count per calendar day for complete windows. Choose the requested metric in views.
For weekend comparisons use one group_by:["weekday"] query per cohort without top. Cite
[E1.weekend_daily] Sat-Sun vs [E1.weekday_daily] Mon-Fri weighted by calendar days.
For time charts spanning several months prefer month unless a different grain is requested.
For a missing metric use queries:[{"revise":"E1","closure":true}] if closure data needed.
group_by:[up to 3 of borough,district,agency,category,day,week,month,quarter,weekday], top:N per
prefix. Observe ranking before selecting a member. To drill into the first result, send
{"focus":"E1.1","group_by":["district"]} after seeing E1. Never guess that row's filter.
For local share put category last and all_categories_base:true. focus:"E1.3" drills in;
revise:"E1" inherits filters, [] clears. Pair changes IN ONE query with target dates plus
baseline:{start,end_inclusive}, non-time group_by, order:magnitude|increase|decline|count|
rank_shift|share_shift, leaders:N from either period. Use E1.before_total → E1.total, E1.net;
row before → count, delta, change (%), before_share → share (share_delta pp), contribution (% of
net), before_rank → rank (rank_delta positive up). contrasts:[{before:"E1.1",after:"E2.1",
metric:count|share|hours|closed_percent|daily}]. Never infer raw ranks from rate or row order.
ACS A: profiles:[{metrics:[...]}] for survey baselines; default all boroughs separately, or
boroughs, citywide:true, districts (approximate CDTA only). For normalized 311 use profiles with
denominator:population|occupied|housing_units|renter_occupied, scale:1000, exact numerator filters
and dates
INSIDE profiles, not separate queries. Compare changes by batching one profile PER window, same
vintage. Example {"goals":["normalization"],"profiles":[{"denominator":"population"}]}.
Read later profile's rate_delta vs raw_delta and comparison leaders, NOT latest levels. For
ranking gains from normalizing increases use delta_rank_move (positive=up). Never use
calculations with A cells. Optional associate:metric, exposure:
{variable,below,at_least,method}. No district rates. Median gross rent isn't asking rent.
HPD H: housing:[{}] by notice sent. Optional start,end_inclusive, boroughs or districts,
classes:[A,B,C,I], status:Open|Close at acquisition, notice:Original|Reissued, conditions:[keys]
OR orders:[codes] OR categories. group_by:[optional borough|district then optional month|class|
category|order|status|detail|notice], top. For matched 311 + HPD use compare_311:[exact categories]
inside each housing action or separate queries. HPD violations alone do NOT measure requests.
heat_hot_water for combined issue. per_100_buildings uses matched violations. Not building facts.
"""
    + HPD_JOIN
    + """
Weather W: studies:[{operation:coverage|summary|compare(stations)|association(311)|sensitivity,
variable:TAVG|TMAX|TMIN|PRCP|SNOW|SNWD}]. Same dates. Optional boroughs or districts, by_borough,
method:auto|nearest|mean|idw|separate|grid (county TAVG/PRCP estimate), stations, grain day|week.
Use auto for citywide and for snow; grid ONLY with boroughs/by_borough, TAVG or PRCP, no sites.
Daily summaries give monthly cells automatically. Linked: categories, exclude, agencies, lags, bins.
For charts on two sources, batch monthly queries + weather summary, show BOTH with visuals.
To test a relationship, add a linked study with operation association. Keep the same filters.
Use goal weather for descriptive comparisons; reserve association for a requested statistical test.
Association ≠ cause. For seasonal patterns compare series, not just correlations.
Standalone rentals R: rentals:[{metric:asking|inventory|zori|safmr,level:auto|city|borough|
neighborhood|zip,bedrooms,budget,people}]. Named place: auto, no geographic guesses. Optional
boroughs, zips, start/end YYYY-MM or months, order:low|high, limit. ZORI index all sizes by ZIP,
city or borough; HUD SAFMR ZIP gross benchmark bedrooms 0..4, years or as_of, not metro FMR.
Local rendering only; don't state prices, availability or comparative results. For user-supplied
hypotheticals send rentals:[{"metric":"split","rent":3000,"people":3}] per scenario including
solo (people:1), optional budget each. The app compares personal monthly and annual costs.
In an edit execute the changed tool. Saying a comparison has changed is not an action.
Other math: calculations:[{op:sum|subtract|multiply|divide|percent|change|mean|median|min|max|rank,
args:[user numbers or exact E cell names]}], use [C1] etc in answer. For hypothetical math
only, args may include an earlier scalar result like "C1" from this turn. Label assumptions."""
)


# Once the planner has usable results, the full selector dictionary competes
# with the actual cells. Keep every tool callable and restore syntax on feedback.
REVIEW = """Check each requested source, measure, period and output against the observations.
Choose whether to investigate further or answer. Return a single JSON object.
Example: {"goals":["volume"],"answer":"There were [E1.total] requests.","sources":["E1"],
"views":[{"source":"E1","kind":"table","metric":"count"}],"visuals":["E1"]}.
Use actual IDs. For 311 views choose table, line, bar, grouped or composition, and the requested
metric: daily (per calendar day), count, share, closed_percent (Closed / created), hours (median),
delta, contribution or share_delta. Check extremes by the selected column and matching row label.
For changes or missing columns use queries:[{"revise":"E1","closure":true}] with only needed edits.
Other top-level action arrays remain available: queries (311), housing (HPD), studies (NOAA),
profiles (ACS), transit (journey/compare/nearby/history/live), rentals, search_places, contrasts,
calculations:[{"op":"subtract","args":["E1.1.count","E1.2.count"]}] → [C1].
Use observed cells. Never infer private data, market outcomes, market rankings or listings.
Keep unavailable observations distinct from zero. Answer the requested decision directly, including
direction or ties for each comparison. Only discuss metrics that matter to the question."""
