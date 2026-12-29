"""Resolve study cells locally; do not let model-generated chart data become evidence."""

import re
from collections import Counter
from datetime import datetime

from backend.app.ai import journey_review
from backend.app.ai.acs_metrics import MEASURES
from backend.app.ai.area_context import title
from backend.app.ai.calculation import Result
from backend.app.ai.claims import (
    HIGHER,
    LOWER,
    POINTS,
    direction,
    local_count_scope,
    subperiod_scope,
)
from backend.app.ai.datasets import EXCLUDED_SITES, VARIABLES, StudyResult
from backend.app.ai.decisions import Decision, Reply, Trace
from backend.app.ai.geography import PublicArea, extract
from backend.app.ai.grounding import (
    CALENDAR,
    FIGURE,
    bind,
    brief_measurement,
    check_district,
    cited_values,
    district_label,
    views,
    without_labels,
)
from backend.app.ai.housing import SHARES, HousingResult
from backend.app.ai.objectives import capacity
from backend.app.ai.presentation import (
    UNRESOLVED,
    canonical_refs,
    check_proxy_claim,
    correct_district,
    display_value,
    district_codes,
    numeric_places,
    sentences,
)
from backend.app.ai.profiles import ProfileResult
from backend.app.ai.rentals import RentalResult
from backend.app.ai.semantic import InvalidAction, Table
from backend.app.ai.transit_tools import TransitResult

SLOT = re.compile(r"\[([WAHT][1-9]\d{0,7})\.([1-9]\d{0,7})\.([a-zA-Z_0-9]+)\]")
STATION = re.compile(r"(?<![a-zA-Z0-9])US[A-Z0-9]{9}(?![a-zA-Z0-9])", re.I)
CURRENCY = re.compile(r"\$|美元|美金|\b(?:USD|dollars?)\b", re.I)
# Rank movements use the analytical service's positive-up convention.
SIGNED_CHANGES = {
    "change_pct",
    "rate_delta",
    "raw_delta",
    "normalization_shift",
    "rate_rank_move",
    "raw_rank_move",
    "delta_rank_move",
}


def supported(
    studies: list[StudyResult],
    profiles: list[ProfileResult] | None = None,
    housing: list[HousingResult] | None = None,
    rentals: list[RentalResult] | None = None,
    transit: list[TransitResult] | None = None,
    *,
    question: str = "",
) -> set[str]:
    goals = set()
    for t in transit or []:
        if t.comparison is not None and t.checked:
            # The screen is useful even if every anchor fails the route constraints.
            # Never consult offers, their order or commercial availability for planner feedback.
            q = t.comparison.criteria
            goals.update({"transit", "comparison", "discovery", "geography"})
            if q.rent or q.budget is not None:
                goals.add("rentals")
            public = {k for r in t.rows for k, value in r.metrics.items() if value is not None}
            if (q.heat and "heat_per_100" in public) or (
                q.maintenance and "maintenance_per_100" in public
            ):
                goals.update({"housing", "normalization"})
            if (q.noise and "residential_noise" in public) or (
                q.heat_requests and "heat_requests" in public
            ):
                goals.add("volume")
            if q.noise and "noise_share_pct" in public:
                goals.add("share")
        if t.rows:
            goals.update({"transit", "geography"})
            if t.query.operation == "history":
                if not any(v is not None for r in t.rows for v in r.metrics.values()):
                    continue
                if t.query.kind in {"daily", "monthly", "profile", "reliability", "yoy"}:
                    goals.add("time")
                if t.query.kind in {"station", "bus"}:
                    goals.update({"ranking", "discovery"})
                    # A per-observed-day statistic answers a daily average, not a series.
                    if (
                        re.search(
                            r"日均|平均每天|daily average|per day|average daily", question, re.I
                        )
                        and not re.search(
                            r"趋势|逐日|逐月|按天|每天的|trend|each day|day.by.day|over time",
                            question,
                            re.I,
                        )
                        and all(
                            (r.metrics.get("days") or 0) > 0
                            and r.metrics.get("average") is not None
                            for r in t.rows
                        )
                    ):
                        goals.add("time")
                if t.query.kind != "reliability":
                    goals.add("volume")
                if t.query.kind == "yoy" and any(
                    r.metrics.get("prior") is not None for r in t.rows
                ):
                    goals.add("comparison")
            if t.query.operation == "coverage":
                goals.add("coverage")
            if t.query.operation == "compare":
                goals.update({"discovery", "comparison", "ranking"})
            if len(t.rows) > 1 or len(transit) > 1:
                goals.add("comparison")
            if (
                len(
                    {
                        (s.date, s.query.time)
                        for s in transit
                        if s.query.operation in {"journey", "compare"}
                    }
                )
                > 1
            ):
                goals.add("time")
    for result in rentals or []:
        if result.private:
            # Only the requested selectors can shape another model call. Completeness,
            # ranking and availability are audited after the final call, in compose().
            req = result.query
            goals.update({"rentals", "geography"})
            if req.start and req.start != req.end or (req.months or 1) > 1:
                goals.add("time")
            if req.order or req.level in {"borough", "neighborhood", "zip"}:
                goals.add("ranking")
            if (
                req.order
                or req.budget
                or profiles
                or len(rentals) > 1
                or len(req.bedrooms) > 1
                or req.level != "city"
            ):
                goals.add("comparison")
            if req.metric == "inventory":
                goals.add("volume")
            continue
        if result.available:
            goals.add("rentals")
            if result.query.metric != "split":
                goals.add("geography")
            if len({row.period for row in result.rows}) > 1:
                goals.add("time")
            if len(result.rows) > 1 or result.query.budget or len(rentals) > 1 or profiles:
                goals.add("comparison")
            if result.query.order or len({row.region_id for row in result.rows}) > 1:
                goals.add("ranking")
            if result.query.metric == "inventory":
                goals.add("volume")
    for h in housing or []:
        if not h.rows:
            continue
        goals.update({"housing", "volume", "geography", "share"})
        if any(r.metrics.get("per_100_buildings") is not None for r in h.rows):
            goals.add("normalization")
        if h.query.split == "month":
            goals.add("time")
        elif h.query.split:
            goals.add("mix")
        if h.query.split == "status" or h.query.status:
            goals.add("closure")
        if len(h.rows) > 1 or h.query.compare_311 or len(housing) > 1:
            goals.update({"comparison", "ranking"})
        if len(h.query.areas) > 1 and any(r.metrics.get("rate_rank") for r in h.rows):
            goals.add("rank_change")
        if h.query.axes and any(r.metrics.get("pearson") is not None for r in h.rows):
            goals.add("association")
        if (h.query.associate in SHARES or h.query.context_metric) and any(
            r.metrics.get(h.query.axes[0]) is not None for r in h.rows
        ):
            goals.add("demographics")
    for profile in profiles or []:
        q = profile.query
        goals.update({"demographics", "geography"})
        if q.denominator and any(r.metrics.get("rate") is not None for r in profile.rows):
            goals.update({"normalization", "volume"})
            if profile.baseline_id:
                goals.update({"comparison", "time"})
            if len(profile.rows) > 1:
                goals.add("rank_change")
        if any(d.unit == "%" for d in profile.definitions.values()):
            goals.update({"share", "mix"})
        if len(profile.rows) > 1:
            goals.update({"comparison", "ranking"})
        elif len(profile.definitions) > 1:
            goals.add("comparison")
        if q.exposure:
            goals.add("weather")
        if q.associate and any(r.metrics.get("pearson") is not None for r in profile.rows):
            goals.add("association")
    if len({(tuple(s.query.boroughs), tuple(s.query.districts)) for s in studies if s.rows}) > 1:
        goals.update({"comparison", "geography"})
    if len({s.query.method for s in studies if s.rows}) > 1:
        goals.add("comparison")
    for study in studies:
        if not study.rows:
            continue
        goals.update({"weather", "coverage"})
        if study.series:
            goals.add("time")
        if study.query.operation == "coverage" or len(study.series) > 1:
            goals.update({"geography", "comparison"})
        if study.query.linked and any(r.lag is not None and r.metrics.get("n") for r in study.rows):
            goals.update({"association", "volume"})
    return goals


def column(study: StudyResult | ProfileResult | HousingResult | TransitResult, metric: str) -> str:
    # Temperature and precipitation can both be called daily_mean.
    return f"{study.query.variable}:{metric}" if isinstance(study, StudyResult) else metric


def cited_study_values(
    text: str, results: list[StudyResult | ProfileResult | HousingResult | TransitResult]
) -> dict[str, set[float]]:
    peers: dict[str, set[float]] = {}
    for sid, position, metric in SLOT.findall(text):
        study = next((s for s in results if s.id == sid), None)
        if study and int(position) <= len(study.rows):
            value = study.rows[int(position) - 1].metrics.get(metric)
            if value is not None:
                peers.setdefault(column(study, metric), set()).add(value)
    return peers


def live_direction(text: str) -> str | None:
    directions = [
        key
        for key, pattern in {
            "N": r"(?:向|往|朝)北|北行|northbound",
            "S": r"(?:向|往|朝)南|南行|southbound",
            "E": r"(?:向|往|朝)东|东行|eastbound",
            "W": r"(?:向|往|朝)西|西行|westbound",
        }.items()
        if re.search(pattern, text, re.I)
    ]
    return directions[0] if len(directions) == 1 else None


def check_live_clock(
    text: str, start: int, end: int, metric: str, direction: str | None, routes: list[str]
) -> bool:
    boundary = r"[,，;；()（）]"
    clause = re.split(boundary, text[:start])[-1] + re.split(boundary, text[end:])[0]
    clause = SLOT.sub(" ", clause)
    if re.search(r"发布|更新|feed|updated|issued", clause, re.I):
        return metric == "feed_time"
    if re.search(r"查[询看]时间|checked|as of", clause, re.I):
        return metric == "checked"
    named = re.findall(
        r"(?<![a-zA-Z0-9])([a-zA-Z]?\d+[a-zA-Z]?)\s*(?:号线|train\b|bus\b)", clause, re.I
    )
    if named and any(route.upper() not in routes for route in named):
        return False
    if re.search(r"到站|到达|arriv", clause, re.I) and metric != "arrival":
        return False
    if re.search(r"出发|发车|depart", clause, re.I) and metric != "departure":
        return False
    return not (target := live_direction(clause)) or direction == target


def check_market_claim(sentence: str) -> None:
    """A local screen can be recommended, but its findings are not model evidence."""
    if re.match(
        r"\s*(?:check|use|filter|compare|look for|请?查看|先看|按预算筛选)", sentence, re.I
    ) and not re.search(r"[;；,，:：]|\b(?:is|are|was|were|because)\b|因为|更便宜", sentence, re.I):
        return
    if re.search(
        r"\b(?:cheaper|cheapest|pricier|affordable|unaffordable|overpriced|best overall)\b|"
        r"\b(?:fits?|meets?|within|under|over|exceeds?) (?:the |your |both )?(?:budget|limits?)\b|"
        r"(?:rent|asking price)s? (?:is|are|was|were|look|seem)\b|"
        r"(?:meets?|satisfies?) (?:all|both) (?:your )?(?:criteria|constraints|requirements)\b|"
        r"(?:I|we) (?:saw|checked|reviewed|compared|ranked) (?:the )?(?:rents?|prices?)\b|"
        r"便宜|更贵|负担得起|超预算|预算内|(?:符合|满足|低于|高于|超过)(?:你的|全部|所有)?(?:预算|条件)|"
        r"(?:房租|租金|挂牌价)(?:为|是|最|较|更)|我(?:已)?(?:查过|看过|比较了)(?:租金|挂牌价)",
        sentence,
        re.I,
    ):
        raise InvalidAction(
            "Only the local screen can assess prices, affordability and overall fit. "
            "Give independent practical checks or cite public transit and district evidence."
        )


def mask_inputs(
    sentence: str, transit: list[TransitResult], rentals: list[RentalResult], question: str
) -> tuple[str, list[str]]:
    """Protect typed decision inputs only in their role, never as observed measures."""
    if "\ufff9" in sentence:
        raise InvalidAction("Invalid display")
    saved: list[str] = []
    screens = [t for t in transit if t.query.operation == "compare"]
    criteria = [t.comparison.criteria for t in screens if t.comparison is not None]
    plans = [*criteria, *(r.query for r in rentals)]
    budgets = {p.budget for p in plans if p.budget is not None}
    bedrooms = {n for p in plans for n in p.bedrooms}
    occupants = {p.people for p in plans if p.people is not None}
    limits = {t.query.max_transfers for t in screens}

    def protect(m: re.Match[str]) -> str:
        if m[0].endswith(("%", "％")):
            return m[0]
        n = float(m[0].replace(",", "").replace("−", "-"))
        before, after = sentence[: m.start()], sentence[m.end() :]
        if plans and (
            re.search(r"(?:\bbudget|预算)\s*(?:of|is|为|是|[:：])?\s*\$?\s*$", before, re.I)
            or re.match(r"\s*(?:美元|USD)?(?:的|\s)*(?:月?预算|(?:monthly )?budget\b)", after, re.I)
        ):
            if n not in budgets:
                raise InvalidAction("Keep the supplied budget unchanged.")
        elif n in bedrooms and re.match(r"[ -]*(?:卧|居室?|bedrooms?\b|BR\b)", after, re.I):
            pass
        elif n in occupants and re.match(
            r"[ -]*(?:人(?:合租|均摊|分摊)|way split|people\b)", after, re.I
        ):
            pass
        elif n in limits and (
            re.search(r"(?:at most|up to|max(?:imum)?|最多|至多|不超过)\s*$", before, re.I)
            and re.match(r"\s*(?:次换乘|transfers?\b)", after, re.I)
        ):
            pass
        elif (
            transit
            and re.match(r"\s*(?:if\b|假设|如果)", before, re.I)
            and "," not in before
            and "，" not in before
        ):
            # An explicit user-supplied hypothetical duration is not a measured journey.
            unit = re.match(r"[ -]*(?:分钟|min(?:ute)?s?\b)", after, re.I)
            if not unit or not re.search(rf"(?<![\d.]){re.escape(m[0] + unit[0])}", question, re.I):
                return m[0]
        else:
            return m[0]
        saved.append(m[0])
        return "\ufff9"

    return FIGURE.sub(protect, sentence), saved


def study_text(
    sentence: str,
    studies: list[StudyResult],
    profiles: list[ProfileResult] | None = None,
    *,
    brief: bool = False,
    peers: dict[str, set[float]] | None = None,
    districts: set[int] | None = None,
    places: list[PublicArea] | None = None,
    currency_in_context: bool = False,
    housing: list[HousingResult] | None = None,
    transit: list[TransitResult] | None = None,
) -> tuple[str, list[str]]:
    sentence = canonical_refs(sentence)
    refs = []
    profiles = profiles or []
    housing = housing or []
    results = [*studies, *profiles, *housing]
    projections = [*results, *(transit or [])]
    check_local_cells(sentence, projections)
    if peers is None:
        peers = cited_study_values(sentence, projections) if brief else {}

    def value(m: re.Match) -> str:
        sid, position, metric = m.groups()
        study = next((s for s in projections if s.id == sid), None)
        if not study or int(position) > len(study.rows):
            raise InvalidAction("Unknown study row")
        row = study.rows[int(position) - 1]
        if isinstance(study, TransitResult) and metric in {"arrival", "departure", "feed_time"}:
            stamp = getattr(row, metric)
            if (
                not stamp
                or sentence[m.end() :].startswith(("%", "％"))
                or not check_live_clock(
                    sentence, m.start(), m.end(), metric, row.direction, row.routes
                )
            ):
                raise InvalidAction("Missing or incorrectly scaled live timestamp.")
            refs.append(m[0][1:-1])
            return stamp[11:19]
        v = getattr(row, "lag", None) if metric == "lag" else row.metrics.get(metric)
        definition = (
            study.definitions.get(metric.removesuffix("_moe"))
            if isinstance(study, ProfileResult)
            else None
        )
        percentage = bool(definition and definition.unit == "%") or (
            isinstance(study, HousingResult | TransitResult | ProfileResult)
            and metric.endswith("_pct")
        )
        suffix = sentence[m.end() :].startswith(("%", "％"))
        if (
            v is None
            or (suffix and not percentage)
            or (percentage and POINTS.match(sentence[m.end() :]))
        ):
            raise InvalidAction("Missing or incorrectly scaled study metric")
        correlation = metric.endswith(("pearson", "spearman")) or metric in {
            "change_r",
            "within_month_weekday_r",
        }
        if correlation:
            clause = re.split(r"[，,；;。]", sentence[: m.start()])[-1]
            if (v < 0 and re.search(r"正相关|positive correlation", clause, re.I)) or (
                v > 0 and re.search(r"负相关|negative correlation", clause, re.I)
            ):
                raise InvalidAction("Correlation sign mismatch")
        refs.append(m[0][1:-1])
        text = display_value(
            v,
            brief=brief,
            peers=peers.get(column(study, metric), ()),
            percentage=percentage,
            correlation=correlation,
        )
        if (
            brief
            and metric in {"rate", "rate_delta", "change_pct"}
            and len(text.partition(".")[2]) < 2
        ):
            # Retain hundredths of a rate or change, but never reduce the extra precision
            # chosen by display_value to distinguish close peers or nonzero deltas.
            text = f"{v:,.2f}".rstrip("0").rstrip(".")
        if (
            v < 0
            and metric in SIGNED_CHANGES
            and re.search(
                r"(?:fell by|decreased by|declined by|dropped by|下降了?|减少了?)\s*$",
                sentence[: m.start()],
                re.I,
            )
        ):
            # In prose the verb carries the sign. Keep the original signed evidence.
            text = text.removeprefix("-")
        if (
            brief
            and definition
            and definition.unit.startswith("USD/")
            and not currency_in_context
            and not CURRENCY.search(sentence)
        ):
            text = "$" + text
        return text + ("%" if percentage and not suffix and not metric.endswith("_moe") else "")

    plain = numeric_places(places).sub(" ", SLOT.sub("", sentence))
    if transit:
        # Verified station names, route designators and clock times are dimensions,
        # not measured durations. Never mask an isolated number as a line name.
        names, times, routes, dates = set(), set(), set(), set()
        predictions = []
        plain = plain.replace("（", "(").replace("）", ")").replace("：", ":")
        for result in transit:
            dates.update(re.findall(r"20\d\d-\d\d-\d\d", result.date))
            if result.query.operation == "live":
                predictions.append((result.date, "checked", None, []))
            if result.query.operation != "history" or result.query.kind != "reliability":
                names.add(result.destination)
            if result.query.operation in {"journey", "compare"}:
                times.add(result.query.time)
            if result.query.operation == "compare":
                limit = result.query.limit_min
                plain = re.sub(
                    rf"(?:不超过|限制(?:在|为)?|控制在|上限(?:是|为)?|within|under|limit of)"
                    rf"\s*{limit}[ -]*(?:分钟|min(?:utes?)?\b)|"
                    rf"(?<![\d.]){limit}[ -]*(?:分钟(?:通勤)?(?:上限|限制|以内|内)|"
                    r"min(?:ute)?s? (?:commute )?(?:limit|cap)\b)",
                    " ",
                    plain,
                    flags=re.I,
                )
            if result.query.origin and result.query.kind in {"station", "profile"}:
                plain = re.sub(
                    rf"(?<![\d.]){result.query.radius}\s*(?:米|m(?:eters?)?\b)"
                    r"(?=\s*(?:半径|范围|之?内|radius))",
                    " ",
                    plain,
                    flags=re.I,
                )
            if result.query.kind == "profile":
                hours = {
                    int(hour)
                    for row in result.rows
                    if (hour := row.metrics.get("hour")) is not None
                }
                for hour in hours:
                    times.update({f"{hour:02}:00", f"{hour}:00"})
                    plain = re.sub(rf"(?<![\d.])0?{hour}(?=\s*点)", " ", plain)
            for entry in result.rows:
                for metric in ("arrival", "departure", "feed_time"):
                    if stamp := getattr(entry, metric):
                        dates.add(stamp[:10])
                        predictions.append((stamp, metric, entry.direction, entry.routes))
                if re.fullmatch(r"20\d\d-\d\d-\d\d", entry.label):
                    dates.add(entry.label)
                elif result.query.kind != "reliability":
                    names.update(entry.label.split(" · "))
                if entry.stop_id and result.query.kind == "station":
                    # Complex names may end in a service list. Keep internal street
                    # parentheses; neither a bare street number nor a new route is a name.
                    base = re.sub(r"\s+\([A-Z0-9]+(?:[, /-]+[A-Z0-9]+)*\)$", "", entry.label)
                    names.add(base)
                routes.update(entry.routes)
                for leg in entry.legs:
                    names.update((leg.from_name, leg.to_name, leg.headsign))
                    times.update((leg.departure, leg.arrival, leg.departure[:5], leg.arrival[:5]))
        if any(t.query.operation == "journey" for t in transit):
            # Only checked option numbers are dimensions, not measured durations.
            journeys = [t for t in transit if t.query.operation == "journey"]
            if len(journeys) == 1 and len(journeys[0].rows) > 1:
                plain = journey_review.OPTION.sub(" ", plain)
            # Reject explicit instructions to board a line missing from every option.
            # Numeric labels also go through the literal checks below; letters do not.
            planned = {
                route.upper()
                for t in transit
                if t.query.operation == "journey"
                for row in t.rows
                for route in row.routes
            }
            boarded = re.findall(
                r"(?:(?i:\b(?:take|ride|transfer to|switch to) (?:the )?)|乘坐|搭乘|换乘)"
                r"([A-Z]|[A-Z]{1,3}\d{1,3}[A-Z]?)(?=号?线| (?:train|bus|to)\b)",
                plain,
            )
            if set(boarded) - planned:
                raise InvalidAction("Use a service on a verified scheduled journey.")
        for name in sorted(names, key=len, reverse=True):
            if name and re.search(r"[a-zA-Z]", name) and any(c.isdigit() for c in name):
                pattern = re.escape(name).replace(r"\ \(", r"\s*\(").replace(r"\-", "[-–‑]")
                plain = re.sub(rf"(?<![a-zA-Z0-9]){pattern}(?![a-zA-Z0-9])", " ", plain, flags=re.I)
        # Check full service dates before the generic study calendar strips years.
        if not results:
            if re.search(
                r"(?<!\d)(?:20\d\d|311)\s*(?:分钟|米|次|人次|min(?:utes?)?\b|rides?\b|transfers?\b|[%％])",
                plain,
                re.I,
            ):
                raise InvalidAction("Use a measured transit cell, not a calendar or source number.")
            for match in re.finditer(
                r"(?<!\d)(20\d\d)[年/-](\d{1,2})(?:月(?=\d{1,2}日)|[/-])(\d{1,2})日?(?!\d)", plain
            ):
                if f"{match[1]}-{int(match[2]):02}-{int(match[3]):02}" not in dates:
                    raise InvalidAction("Use a verified transit service or observation date.")

        def clock_label(match: re.Match[str]) -> str:
            stamp = match[0].zfill(8 if match[0].count(":") == 2 else 5)
            if stamp in times or any(
                observed[11:].startswith(stamp)
                and check_live_clock(plain, match.start(), match.end(), metric, direction, lines)
                for observed, metric, direction, lines in predictions
            ):
                return " "
            raise InvalidAction("Use a verified transit clock time or timestamp slot.")

        plain = re.sub(r"(?<!\d)\d{1,2}:\d\d(?::\d\d)?(?!\d|:\d)", clock_label, plain)
        for route in routes:
            if route and any(c.isdigit() for c in route):
                plain = re.sub(
                    rf"(?<![a-zA-Z\d.]){re.escape(route)}(?=\s*(?:号线|路车|线|train\b|bus\b|line\b|→))",
                    " ",
                    plain,
                    flags=re.I,
                )
                # Bare numbers remain measurements. A verified numbered service can
                # also appear after a direction or as the subject of a transfer.
                plain = re.sub(
                    rf"\b(?:southbound|northbound|eastbound|westbound|the)\s+{re.escape(route)}"
                    r"(?=\s+(?:to|towards?|arriv\w*|depart\w*|is\b)|[:;,.)]|$)",
                    " ",
                    plain,
                    flags=re.I,
                )
                plain = re.sub(
                    r"(?:\b(?:line|route|take the)\s+|乘坐|搭乘|换乘|坐)"
                    rf"{re.escape(route)}(?![a-zA-Z\d]|\.\d|\s*(?:分钟|次|米|[%％]|min|transfers?))",
                    " ",
                    plain,
                    flags=re.I,
                )
        if not re.search(r"无法|不|不能|未|\b(?:no|not|cannot|can't|unavailable)\b", plain, re.I):
            if re.search(
                r"\bguaranteed\b|保证准时|全程无障碍|必然拥挤|proves? overcrowding", plain, re.I
            ):
                raise InvalidAction("No guarantee of service or crowding evidence.")
            if (
                re.search(r"live arrivals?|实时到站", plain, re.I)
                and not re.search(
                    r"(?:查|核对|确认|留意|看).{0,8}实时到站|"
                    r"\b(?:check|verify|consult|watch)\b.{0,24}live arrivals?",
                    plain,
                    re.I,
                )
                and not any(row.arrival for t in transit for row in t.rows)
            ):
                raise InvalidAction("No current arrival prediction.")
            if re.search(r"on[- ]time performance|终点准点率", plain, re.I) and not any(
                row.metrics.get("otp_pct") is not None for t in transit for row in t.rows
            ):
                raise InvalidAction("Historical terminal performance needs an OTP observation.")
    if profiles and re.search(r"(?:±|\+/-|正负)\s*90\s*[%％]", plain):
        raise InvalidAction("90% is confidence, not the size of an error. Use _moe slots.")
    if (profiles or housing) and re.search(r"依次|分别为|respectively", plain, re.I):
        # Compare like-for-like lists only; an earlier column can have the right
        # ordering while a second column silently swaps two boroughs.
        names = extract(plain).parents
        for profile in [*profiles, *housing]:
            columns: dict[str, list[str]] = {}
            for sid, position, metric in SLOT.findall(sentence):
                if sid == profile.id and int(position) <= len(profile.rows):
                    if area := profile.rows[int(position) - 1].borough:
                        columns.setdefault(metric, []).append(area)
            for areas in columns.values():
                if len(names) > 1 and sorted(names) == sorted(areas) and list(names) != areas:
                    raise InvalidAction("Borough order mismatch. Label each row separately.")
    if UNRESOLVED.search(plain) or re.search(
        r"[\[［【{]\s*[RP]\d|<[^>]+>|https?://|```|\bsk-", plain, re.I
    ):
        raise InvalidAction("Unknown study reference or invalid display")
    if not re.search(
        r"不|未|并非|无法|\b(?:no|not|cannot|can't|doesn't)\b", plain, re.I
    ) and re.search(
        r"证明了?.{0,6}因果|必然导致|有统计显著性|proves? causation|statistically significant",
        plain,
        re.I,
    ):
        raise InvalidAction("No causal or significance test")
    if (
        studies
        and all(s.query.operation == "coverage" for s in studies)
        and re.search(
            r"覆盖率门槛|最低覆盖率|不等于逐日|minimum threshold|each had \d{4} station",
            plain,
            re.I,
        )
    ):
        raise InvalidAction("Complete requires all days, not a threshold; use station_days.")
    known = {s.id for r in studies for s in r.stations}
    if set(STATION.findall(plain)) - known:
        raise InvalidAction("Unobserved station")
    plain = STATION.sub("", plain)
    for r in studies:
        for s in r.stations:
            plain = plain.replace(s.name, "")
    # Dates, lags, bin edges and station IDs are dimensions. All other measured
    # literals must be present in this turn's reviewed projection (slots preferred).
    # Durations are sample-size claims here, not free-form calendar literals.
    durations = {n for s in studies for n in (len(s.query.days), *s.query.lags)}
    durations.update(len(p.query.study().days) for p in profiles if p.query.denominator)
    durations.update(
        v
        for s in results
        for row in s.rows
        for k, v in row.metrics.items()
        if k in {"n", "change_n", "within_n", "common_n", "gaps", "derived_periods", "available"}
        or k.endswith("_days")
    )
    for match in re.finditer(
        r"(?<![\d.])(\d{1,8})\s*(?:天|周(?![一二三四五六日天])|days?\b|weeks?\b)", plain, re.I
    ):
        n = int(match[1])
        if n in durations or (n == 7 and any(s.query.grain == "week" for s in studies)):
            continue
        if not any(
            n in site.days.values() and (site.id in sentence or site.name in sentence)
            for s in studies
            for site in s.stations
        ):
            raise InvalidAction("Use the correct matched period count for this sample")
    if housing or any(t.comparison is not None for t in transit or []):
        # Only allow scales in a unit phrase, not arbitrary 100 or 1,000 measurements.
        plain = re.sub(
            r"(?:每|\bper\s+)(?:1,?000|100)(?=\s*(?:人|套|户|栋|幢|住房|租住|出租|HPD|residents|people|housing|units|buildings|renter|occupied|active))",
            "",
            plain,
            flags=re.I,
        )
        for item in housing:
            for row in item.rows:
                if row.context_label:
                    plain = plain.replace(row.context_label.split(" ", 1)[0], "")
    # Calendar-looking dollar figures are still measurements, not years.
    if re.search(r"(?:\$|\bUSD)\s*\d|\d\s*(?:美元|美金|USD\b|dollars?\b)", plain, re.I):
        raise InvalidAction("Use a verified monetary cell or a labelled user budget.")
    plain = CALENDAR.sub(" ", plain)
    plain = re.sub(
        r"24\s*(?:小时|hours?)|30\s*(?:公里|km)|TMAX\s*\+\s*TMIN\)?\s*/\s*2", "", plain, flags=re.I
    )
    districts = (districts or set()) | {d for s in results for d in s.query.districts}
    # Dimensions in the reviewed ACS definitions are not new measured claims.
    dimensions = {
        float(n)
        for p in profiles
        for d in p.definitions.values()
        for n in re.findall(r"\d+", d.label)
    }
    for h in housing:
        key = h.query.associate or h.query.context_metric
        if key in SHARES:
            dimensions.update(float(n) for n in re.findall(r"\d+", MEASURES[key].label))
        if key == "age_pre1940":
            dimensions.add(1940)
    for scale in {p.query.scale for p in profiles if p.query.denominator}:
        plain = re.sub(
            rf"(?:每|\bper\s+)(?:{scale}|{scale:,})(?=\s*(?:人|套|户|居民|residents|people|housing|units|homes|occupied|renter))",
            "",
            plain,
            flags=re.I,
        )
    dimensions.update(
        v
        for p in profiles
        if (e := p.query.exposure)
        for v in (e.below, e.at_least)
        if v is not None
    )
    for m in FIGURE.finditer(plain):
        text = m[0]
        n = float(text.strip("%％").replace(",", "").replace("−", "-"))
        if (
            profiles
            and text in {"90%", "90％"}
            and re.search(
                r"置信|信赖|confidence|\bMOE\b", plain[max(0, m.start() - 20) : m.end() + 20], re.I
            )
        ):
            continue
        if (
            (profiles or housing)
            and n in dimensions
            and not text.endswith(("%", "％"))
            and not re.match(
                r"\s*(?:次|条|宗|件|人次|分钟|requests?|reports?|minutes?|rides?)",
                plain[m.end() :],
                re.I,
            )
        ):
            continue
        if district_label(plain, m.start(), m.end(), districts):
            continue
        if n in {k for r in studies for k in [*r.query.lags, *r.query.bins]} and not text.endswith(
            ("%", "％")
        ):
            continue
        if text.endswith(("%", "％")) and any(n == r.query.min_coverage * 100 for r in studies):
            continue
        matches = [
            f"{s.id}.{pos}.{k}"
            for s in results
            for pos, row in enumerate(s.rows, 1)
            for k, v in row.metrics.items()
            if v is not None and n == v
        ]
        if matches:
            # A coincidentally equal number elsewhere is not a citation. Reuse the
            # same subject/role checks as for slots; ambiguous literals need repair.
            compatible = []
            for ref in matches:
                try:
                    check_local_cells(plain[: m.start()] + f"[{ref}]" + plain[m.end() :], results)
                except InvalidAction:
                    continue
                compatible.append(ref)
            matches = compatible if len(compatible) == 1 else []
        if not matches and transit and not text.endswith(("%", "％")):
            # Repair a literal only if its *unit and identity* unambiguously bind a single
            # observed value. A line number or maximum commute isn't a duration observation.
            tail = plain[m.end() :].lstrip()
            field = None
            if re.match(r"(?:米|m(?:et(?:ers?|res?))?\b)", tail, re.I):
                field = "distance_m"
            elif re.match(r"(?:次换乘|transfers?\b)", tail, re.I):
                field = "transfers"
            elif re.match(r"(?:分钟|min(?:utes?)?\b)", tail, re.I):
                prefix = plain[: m.start()]
                if re.search(
                    r"(?:中位(?:数)?|median)(?: duration| commute| time)?(?: is|为|约)?\s*$",
                    prefix,
                    re.I,
                ):
                    field = "median"
                elif not re.search(r"步行|等待|候车|walk|wait|ride", prefix, re.I):
                    field = "minutes"
            if field:
                matches = [
                    f"{t.id}.{pos}.{field}"
                    for t in transit
                    for pos, row in enumerate(t.rows, 1)
                    if row.metrics.get(field) == n
                    and (len(t.rows) == 1 or row.label in sentence)
                    and t.query.operation in {"journey", "nearby", "compare"}
                ]
                if len(matches) != 1:
                    matches = []
        if not matches and not text.endswith(("%", "％")):
            # Individual coverage counts are also present in the compact projection.
            matches = [
                f"{s.id}.{site.id}.{key}"
                for s in studies
                for site in s.stations
                for key, v in site.days.items()
                if n == v
                and s.query.operation == "coverage"
                and (site.id in sentence or site.name in sentence)
            ]
        if not matches or text.endswith(("%", "％")):
            if transit:
                raise InvalidAction(
                    "Use [Tn.row.metric] slots for every measure, including minutes, transfers, "
                    "percentages and rides. Omit literal counts, thresholds and source IDs."
                )
            raise InvalidAction("Use study value slots rather than unverified figures")
        refs.append(matches[0])
    return SLOT.sub(value, sentence), refs


def next_prediction(t: TransitResult, direction: str, zh: bool) -> tuple[str, str] | None:
    """Only use confirmed direction, route and feed time at the recorded snapshot."""
    options = []
    if not t.query.station and not t.query.origin:
        return None
    try:
        checked = datetime.fromisoformat(t.date)
        if checked.tzinfo is None:
            return None
        for pos, r in enumerate(t.rows, 1):
            if (
                r.category != "prediction"
                or r.direction != direction
                or not r.arrival
                or not r.feed_time
                or len(r.routes) != 1
                or (t.query.route and t.query.route not in r.routes)
            ):
                continue
            at = datetime.fromisoformat(r.arrival)
            published = datetime.fromisoformat(r.feed_time)
            if at >= checked and 0 <= (checked - published).total_seconds() <= 60:
                options.append((at, pos, r.routes[0]))
    except (TypeError, ValueError):
        return None
    if not options:
        return None
    at, pos, route = min(options)
    name = {
        "N": ("北行", "northbound"),
        "S": ("南行", "southbound"),
        "W": ("西行", "westbound"),
        "E": ("东行", "eastbound"),
    }[direction][not zh]
    date = at.strftime("%H:%M:%S" if at.date() == checked.date() else "%Y-%m-%d %H:%M:%S")
    return (
        f"{t.destination} · {route} {name}：纽约时间 {checked:%Y-%m-%d %H:%M:%S} 查询，"
        f"下一班预计 {date} 到站。"
        if zh
        else f"{t.destination} · {route} {name}: at {checked:%Y-%m-%d %H:%M:%S} New York time, "
        f"the next predicted arrival was {date}.",
        f"{t.id}.{pos}.arrival",
    )


# A request may be batched as one read per line, or several lines in one
# read. Compare the same published monthly statistic across either shape.
_RELIABILITY = {
    "cjtp": ("cjtp_pct", "旅程时间达标率", "Journey time performance", "%"),
    "wait": ("wait_min", "额外等候", "Extra wait", " min"),
    "travel": ("travel_min", "额外乘车时间", "Extra travel", " min"),
    "journey": ("journey_min", "额外旅程时间", "Extra journey time", " min"),
}


def reliability_comparisons(reply: Reply, zh: bool) -> tuple[list[str], list[str]]:
    """Restore omitted comparisons within a month, never combine scores or average ratios."""
    groups: dict[tuple, list[tuple[str, float, str]]] = {}
    for t in reply.transit:
        q = t.query
        if (
            q.operation != "history"
            or q.kind != "reliability"
            or q.metric not in _RELIABILITY
            or not t.rows
            or t.checked > len(t.rows)
        ):
            continue
        key = _RELIABILITY[q.metric][0]
        scope = {(r.label, r.period, r.mode, r.category, r.borough, r.day) for r in t.rows}
        if len(scope) != 1 or any(
            len(r.routes) != 1 or r.metrics.get(key) is None or r.period != q.period for r in t.rows
        ):
            continue
        cohort = (q.metric, t.edition, t.date, q.mode, *scope.pop())
        groups.setdefault(cohort, []).extend(
            (r.routes[0], r.metrics[key], f"{t.id}.{i}.{key}") for i, r in enumerate(t.rows, 1)
        )

    lines, refs = [], []
    for (metric, _, _, _, month, period, *_), cells in groups.items():
        if not 2 <= len(cells) <= 4 or len({route for route, _, _ in cells}) != len(cells):
            continue
        missing = [ref for _, _, ref in cells if ref not in reply.study_references]
        if not missing:
            continue
        _, chinese, english, unit = _RELIABILITY[metric]
        if zh:
            period = "高峰" if period == "peak" else "非高峰"
            unit = "%" if unit == "%" else " 分钟"
        shown = "; ".join(f"{route}: {v:.2f}{unit}" for route, v, _ in cells)
        # Do not assert a visible difference when rounding makes two lines indistinguishable.
        best = (max if metric == "cjtp" else min)(v for _, v, _ in cells)
        leaders = [route for route, v, _ in cells if f"{v:.2f}" == f"{best:.2f}"]
        if len(leaders) == 1:
            direction = (
                ("最高" if zh else "Highest")
                if metric == "cjtp"
                else ("最短" if zh else "Shortest")
            )
        else:
            direction = (
                ("显示精度下并列最高" if zh else "Joint highest at shown precision")
                if metric == "cjtp"
                else ("显示精度下并列最短" if zh else "Joint shortest at shown precision")
            )
        lines.append(
            f"{month[:7]} · {period} · {chinese if zh else english} · "
            f"{direction}: {', '.join(leaders)} ({shown})"
        )
        refs.extend(missing)
    return lines, refs


def restore_transit_findings(reply: Reply, zh: bool, question: str = "") -> None:
    """Keep paired totals visible, and restore measures lost to verification."""
    if reply.status not in {"success", "partial"} or reply.rentals:
        return
    recovering = reply.status == "partial" and (
        reply.execution.removed_claims or reply.execution.fallback
    )
    lines, refs = reliability_comparisons(reply, zh) if recovering else ([], [])
    journeys = [t for t in reply.transit if t.query.operation == "journey"]
    if (
        recovering
        and journeys
        and len(journeys) == len(reply.transit)
        and any(t.rows and t.rows[0].legs for t in journeys)
        and not (reply.study_references or reply.references)
        and re.match(r"^\s*\d+[)）.、]", reply.answer)
    ):
        # When every cited route was rejected, do not concatenate an orphaned
        # numbered heading with the verified itineraries below.
        reply.answer = ""
        reply.execution.fallback = True
    if (
        recovering
        and len(journeys) > 1
        and reply.execution.removed_claims
        and all(t.rows and t.rows[0].legs for t in journeys)
        and not (reply.evidence or reply.housing or reply.profiles or reply.studies)
        and not any(
            ref.split(".")[0] not in {t.id for t in journeys} for ref in reply.study_references
        )
    ):
        itineraries = [journey_review.itinerary(t, zh, compare=False) for t in journeys]
        if all(line for line, _ in itineraries):
            reply.answer = "\n\n".join(line for line, _ in itineraries)
            reply.study_references = [cell for _, cells in itineraries for cell in cells]
            reply.execution.explanation_source = "renderer"
            reply.execution.grounded = reply.execution.fallback = True
            return
    cited_journeys = {
        (t.date, t.query.time, r.label, tuple(r.routes), r.metrics.get("minutes"))
        for t in journeys
        if any(ref.startswith(t.id + ".") for ref in reply.study_references)
        for r in t.rows
    }
    for t in reply.transit:
        if not recovering and t.query.kind != "yoy":
            continue
        if (
            t.query.operation == "live"
            and (direction := live_direction(question))
            and re.search(r"next|arrival|下一|到站", question, re.I)
            and not any(
                ref.startswith(t.id + ".") and ref.endswith(".arrival")
                for ref in reply.study_references
            )
            and (finding := next_prediction(t, direction, zh))
        ):
            lines.append(finding[0])
            refs.append(finding[1])
            continue
        if recovering and t.query.operation == "journey" and t.rows and t.rows[0].legs:
            # A good answer need not cite every wait and ride cell. Only recover
            # an omitted duration, tied to this itinerary's exact origin and end.
            if any(
                ref.startswith(t.id + ".") and ref.endswith(".minutes")
                for ref in reply.study_references
            ):
                continue
            summary, cells = journey_review.itinerary(t, zh, compare=len(journeys) == 1)
            if summary:
                lines.append(summary)
                refs.extend(ref for ref in cells if ref not in reply.study_references)
                if (
                    len(reply.transit) == 1
                    and not (reply.evidence or reply.housing or reply.profiles or reply.studies)
                    and reply.study_references
                ):
                    # Avoid appending fragments of an incomplete route comparison
                    # that may have lost their subject to the rejected sentence.
                    reply.answer = ""
                    reply.execution.fallback = True
                continue
        # A component citation doesn't establish the total or compare alternatives.
        # As in check_local_cells, option numbers must identify a single schedule.
        if recovering and len(journeys) == 1 and t is journeys[0] and len(t.rows) > 1:
            choices, cells = journey_review.conditional_choices(t, zh)
            if missing := [ref for ref in cells if ref not in reply.study_references]:
                lines.append(choices)
                refs.extend(missing)
            if cells:
                continue
        if not t.rows or (
            t.query.kind != "yoy"
            and any(ref.startswith(t.id + ".") for ref in (*reply.study_references, *refs))
        ):
            continue
        if t.query.kind == "yoy":
            row = t.rows[0]
            keys = ("prior", "rides", "change_pct", "months")
            if all(f"{t.id}.1.{k}" in reply.study_references for k in keys[:3]):
                continue
            if not all(row.metrics.get(k) is not None for k in keys):
                continue
            prior, rides, change, months = (row.metrics[k] for k in keys)
            label = (
                "正式月报，同期上年 → 本期"
                if zh
                else "Official monthly rides, prior year → current"
            )
            unit = "个可比月" if zh else " matched months"
            mode = row.mode or t.query.mode or "subway"
            network = {"subway": "地铁", "bus": "公交"}.get(mode, mode.upper()) if zh else mode
            lines.append(
                f"{network} · {t.date} · {months:g}{unit} · {label}: "
                f"{prior:,.0f} → {rides:,.0f} ({change:+.2f}%)"
            )
            refs.extend(
                ref for key in keys if (ref := f"{t.id}.1.{key}") not in reply.study_references
            )
        elif (
            t.query.kind == "bus"
            and len(t.rows) == 1
            and not (t.query.day or t.query.hour is not None)
        ):
            row = t.rows[0]
            rides = row.metrics.get("rides")
            if len(row.routes) == 1 and rides is not None:
                label = (
                    "估计上车人次（含换乘，不是拥挤度）"
                    if zh
                    else "Estimated boardings including transfers, not crowding"
                )
                lines.append(f"{t.date} · {row.routes[0]} · {label}: {rides:,.0f}")
                refs.append(f"{t.id}.1.rides")
        elif t.query.kind == "station":
            rows = []
            for pos, row in enumerate(t.rows[:3], 1):
                if row.stop_id and (rides := row.metrics.get("rides")) is not None:
                    rows.append(f"{row.label}: {rides:,.0f}")
                    refs.append(f"{t.id}.{pos}.rides")
            if rows:
                label = (
                    "已观测期间估计进站人次（含换乘）"
                    if zh
                    else "Estimated entries including transfers"
                )
                lines.append(f"{t.date} · {label}: " + "; ".join(rows))
        elif t.query.operation == "journey":
            for pos, row in enumerate(t.rows[:3], 1):
                if row.routes and (minutes := row.metrics.get("minutes")) is not None:
                    key = (t.date, t.query.time, row.label, tuple(row.routes), minutes)
                    if key in cited_journeys:
                        continue
                    cited_journeys.add(key)
                    label = "计划行程" if zh else "Scheduled"
                    duration = f"{minutes:.1f} 分钟" if zh else f"{minutes:.1f} min"
                    lines.append(f"{label} · {t.query.time} · {' → '.join(row.routes)}: {duration}")
                    refs.append(f"{t.id}.{pos}.minutes")
        elif t.query.kind == "reliability" and t.query.metric in _RELIABILITY:
            # One route over several months permits a range, never a pooled score.
            series = {(tuple(r.routes), r.period, r.category, r.borough, r.mode) for r in t.rows}
            if (
                len(series) != 1
                or t.checked > len(t.rows)
                or any(len(r.routes) != 1 for r in t.rows)
            ):
                continue
            key, chinese, english, unit = _RELIABILITY[t.query.metric]
            label = chinese if zh else english
            if zh and unit == " min":
                unit = " 分钟"
            values = [
                (v, i) for i, r in enumerate(t.rows, 1) if (v := r.metrics.get(key)) is not None
            ]
            if not values:
                continue
            period = ("高峰" if t.query.period == "peak" else "非高峰") if zh else t.query.period
            observations = []
            for v, pos in dict.fromkeys([min(values), max(values)]):
                observations.append(f"{v:.2f}{unit} ({t.rows[pos - 1].label[:7]})")
                refs.append(f"{t.id}.{pos}.{key}")
            heading = (
                ("已观测月度范围" if zh else "Observed monthly range")
                if len(values) > 1
                else ("当月观测" if zh else "Observed month")
            )
            lines.append(
                f"{t.rows[0].routes[0]} · {period} · {label} · {heading}: "
                + " – ".join(observations)
            )
    if lines:
        if reply.evidence or reply.housing or reply.profiles or reply.studies:
            reply.details = "\n\n".join(filter(None, (reply.details, "\n".join(lines))))
        else:
            reply.answer = ("\n".join(lines) + "\n\n" + reply.answer).strip()
        reply.study_references.extend(refs)
        reply.execution.checked_metrics += len(refs)
        reply.execution.grounded = True


def data_note(study: StudyResult, zh: bool) -> str:
    """A stable, verified disclosure of panel, station role, and representativeness."""
    q = study.query
    if q.operation == "coverage" and study.rows:
        n = len(q.days)
        if len(q.boroughs) == 1 and not q.stations and not any(s.borough for s in study.stations):
            area = title(q.boroughs[0], None, zh)
            return (
                f"{area}有气象站，但本期资料库中没有可用于分析的当地站点观测。"
                "可另选邻近站代理或 NOAA 县域格网估计，两者均不是本地站实测。"
                if zh
                else f"{area} has a station, but no usable local observations in this archive. "
                "A nearby proxy or NOAA county estimate is not a local station reading."
            )
        nyc = [s for s in study.stations if s.borough]
        complete = [s.name for s in nyc if all(v == n for v in s.days.values())]
        temp = [s for s in nyc if s.days["TAVG"]]
        derived = sum(s.derived for s in temp)
        sites = ", ".join(complete) or ("无" if zh else "none")
        tnames = ", ".join(s.name for s in temp) or ("无" if zh else "none")
        outside = len(study.stations) - len(nyc)
        if zh:
            return (
                f"所选市内站 {len(nyc)} 个，另列市外参考站 {outside} 个。"
                f"六项均覆盖 {n} 天（含推算）的市内站：{sites}。"
                f"市内有均温的站点：{tnames}；其中 {derived} 个站日用最高、最低气温中点推算。"
            )
        return (
            f"{len(nyc)} selected NYC sites, {outside} external references. "
            f"All six fields for {n} days including derivations: {sites} (NYC). "
            f"NYC TAVG sites: {tnames}; {derived} station-days derived from daily extremes."
        )
    if len(study.series) != 1:
        if q.operation in {"compare", "sensitivity"}:
            sizes = Counter(s.label.partition(" · ")[0] for s in study.series)
            single = ", ".join(k for k, n in sizes.items() if n < 2)
            if single:
                return (
                    f"{single}：仅一个合格站，不能在该范围判断换站后的差异。"
                    if zh
                    else f"{single}: only one eligible station. No within-area station contrast."
                )
        return ""
    s = study.series[0]
    if s.method == "proxy":
        (member,) = s.members
        station = next(p for p in study.stations if p.id == member.id)
        anchors = {
            "landmark": ("地标", "the landmark"),
            "borough_centroid": ("行政区质心", "the borough centroid"),
            "district_centroid": ("社区区质心", "the district centroid"),
            "city_reference": ("全市参考点", "the city reference point"),
        }
        anchor = anchors.get(study.distance_origin, ("分析参考点", "the analysis reference"))[
            not zh
        ]
        if study.distance_origin == "landmark" and study.notes:
            anchor = (
                study.notes[0].removeprefix("Distance from landmark: ")
                if study.notes[0].startswith("Distance from landmark:")
                else anchor
            )
        place = station.borough or ("市外" if zh else "external")
        label = f"{station.name} ({station.id}, {place})"
        if zh:
            return (
                f"{q.variable} 代理站：{label}，距{anchor} {member.distance_km:g} km。"
                "不是当地逐点或全区实测。"
            )
        return (
            f"{q.variable} proxy: {label}, {member.distance_km:g} km from {anchor}. "
            "Not a neighborhood or area-wide observation."
        )
    if s.method in {"mean", "idw"}:
        kind = ("等权站均" if s.method == "mean" else "反距离平方加权") if zh else s.method
        if zh:
            return f"{q.variable} · {len(s.members)} 站{kind}估计，不是面积加权实测。"
        return f"{q.variable} · {len(s.members)}-station {kind} estimate; not area-weighted."
    return ""


def inventory(study: StudyResult, zh: bool) -> tuple[str, list[str]]:
    """Station-days, site counts and calendar days cannot safely substitute for one another."""
    q = study.query
    networks = sorted({s.network for s in study.stations})
    parts = [f"{q.start} – {q.end_inclusive} · " + ", ".join(networks), data_note(study, zh)]
    parts.append(
        "下列数字是各站的可用日数。未列出的变量没有可用观测，不表示测量值为零。"
        if zh
        else "Usable days per station. Omitted variables have no data, not zero readings."
    )
    refs = []
    for i, row in enumerate(study.rows, 1):
        refs.append(f"{study.id}.{i}.stations")
        if row.label == "External references":
            if not q.stations and not q.include_external:
                continue
            label = "市外参考站" if zh else row.label
        else:
            label = title(row.label, None, zh)
        names = []
        for s in study.stations:
            if (s.borough or "External references") != row.label:
                continue
            groups = {}
            for k in VARIABLES:
                if s.days[k]:
                    groups.setdefault(s.days[k], []).append(k)
            days = ", ".join(f"{'/'.join(v)} {n}" for n, v in groups.items())
            derived = (
                (f"，其中推算均温 {s.derived} 天" if zh else f", {s.derived} derived TAVG")
                if s.derived
                else ""
            )
            names.append(f"{s.name}: {days}{derived}")
        if not names:
            names.append("没有符合选择条件的可用站点" if zh else "No matching accepted sites")
        if (
            row.label in EXCLUDED_SITES
            and not q.stations
            and (not names or not row.metrics.get(q.variable + "_stations"))
        ):
            sid = EXCLUDED_SITES[row.label]
            names.append(
                f"另有公开登记的 NYS Mesonet 站 {sid}，因研究使用和转发条款未纳入观测。"
                if zh
                else f"NYS Mesonet site {sid} is listed separately. Its observations are "
                "excluded due to research and redistribution terms."
            )
        parts.append(label + " · " + "; ".join(names))
    return "\n\n".join(parts), refs


def check_housing_order(sentence: str, ranks: dict, question: str) -> None:
    """Reject only direct, unambiguous borough comparisons within a single projection."""
    by_rate = dict(ranks["rate_rank"])
    # Don't infer the unit for a paired rank from the order of the returned rows.
    if re.search(
        r"每千套|每\s*1,?000\s*套|per (?:1,?000|thousand) (?:units|homes|housing)", question, re.I
    ):
        paired = dict(ranks["311_ranks"].get("requests_per_1000_units", []))
        if paired:
            for clause in re.split(r"[；;。]", sentence):
                claim = re.search(
                    r"(?:两项|两边|两者|两种率|两项指标)(?:均|都)?(?:排名?|位列|是)?第([一二三四五])",
                    clause,
                )
                if claim and len(names := extract(clause).parents) == 1 and names[0] in paired:
                    n = "一二三四五".index(claim[1]) + 1
                    if paired[names[0]] != n or by_rate[names[0]] != n:
                        raise InvalidAction(
                            "HPD ranking differs from 311. Use separate rate ranks."
                        )
    # With a stated violation rate, distinguish 'lower than X and Y' from a count claim.
    match = re.search(
        r"(?:违规率|每千套违规数|violation rates?)\s*(?:却|仍|也|is |was )?"
        r"(低于|高于|lower than|higher than)",
        sentence,
        re.I,
    )
    if not match:
        return
    subject = extract(sentence[: match.start()]).parents
    peers = extract(re.split(r"[，,；;。]", sentence[match.end() :])[0]).parents
    if len(subject) != 1 or not peers or not set((*subject, *peers)) <= by_rate.keys():
        return
    lower = match[1].lower() in ("低于", "lower than")
    for peer in peers:
        diff = by_rate[subject[0]] - by_rate[peer]
        if not diff or (diff > 0) != lower:
            raise InvalidAction("HPD ranking contradicts the stated rate comparison.")


def check_pair(
    clause: str,
    study: StudyResult | ProfileResult | HousingResult | TransitResult,
    other: StudyResult | ProfileResult | HousingResult | TransitResult,
) -> None:
    """Compare like columns even when two lines came from separate history reads."""
    first, second = SLOT.finditer(clause)
    a, b = int(first[2]) - 1, int(second[2]) - 1
    if a >= len(study.rows) or b >= len(other.rows):
        return  # slot binding will reject a nonexistent row
    if study is not other and not (
        isinstance(study, TransitResult)
        and isinstance(other, TransitResult)
        and study.query.kind == other.query.kind == "reliability"
        and study.query.metric == other.query.metric
        and study.edition == other.edition
        and first[3] == second[3]
    ):
        return
    x = study.rows[a].metrics.get(first[3])
    y = other.rows[b].metrics.get(second[3])
    if x is None or y is None:
        return
    gap = clause[first.end() : second.start()]
    movement = re.search(r"(?<!compared )\bto\b|→|至|到", gap, re.I)
    if isinstance(study, TransitResult) and study.query.kind == "yoy" and movement:
        if {first[3], second[3]} == {"prior", "rides"}:
            if a != b or first[3] != "prior":
                raise InvalidAction("Use prior then rides from the same matched-month row.")
            direction(clause, y - x)
    if first[3].endswith("_rank") and second[3].endswith("_rank"):
        if isinstance(study, ProfileResult) and movement:
            if study.rows[a].borough != study.rows[b].borough:
                raise InvalidAction("Compare the same borough when describing a rank change.")
            direction(clause, x - y)  # lower rank number is a move up
        return
    if first[3] == second[3] and (HIGHER.search(gap) and x <= y or LOWER.search(gap) and x >= y):
        raise InvalidAction("Reversed ordering for the cited measure.")


def check_local_cells(
    sentence: str, analyses: list[StudyResult | ProfileResult | HousingResult | TransitResult]
) -> None:
    """Check clearly labelled single-subject claims, including mixed E/A/H sentences."""
    index = {s.id: s for s in analyses}
    if re.search(r"最强|最大相关|strongest|largest absolute", sentence, re.I):
        for sid, pos, metric in SLOT.findall(sentence):
            study = index.get(sid)
            if (
                not isinstance(study, StudyResult)
                or metric != "pearson"
                or int(pos) > len(study.rows)
            ):
                continue
            row = study.rows[int(pos) - 1]
            # One cited coefficient per panel in a claim about the strongest lag.
            # A comparison citing several lags can explicitly discuss weaker lags.
            if (
                row.lag is None
                or sum(s == sid and key == metric for s, _, key in SLOT.findall(sentence)) != 1
            ):
                continue
            fits = [
                abs(r.metrics[metric])
                for r in study.rows
                if r.lag is not None
                and r.series == row.series
                and r.metrics.get(metric) is not None
            ]
            if (
                fits
                and row.metrics.get(metric) is not None
                and abs(row.metrics[metric]) < max(fits)
            ):
                raise InvalidAction("Check the strongest lag separately for each panel.")
    journeys = [
        s for s in analyses if isinstance(s, TransitResult) and s.query.operation == "journey"
    ]
    if len(journeys) == 1:
        journey_review.check(sentence, journeys[0])
    for clause in re.split(r"[。；;，]|,\s+", sentence):
        parents = extract(clause).parents
        slots = SLOT.findall(clause)
        if (
            slots
            and re.search(r"残差|residual", clause, re.I)
            and all(sid.startswith("H") and metric.startswith("per_") for sid, _, metric in slots)
            and not re.search(r"actual|observed|实测|实际", clause, re.I)
        ):
            raise InvalidAction("Cite the residual cell for a residual, not the observed rate.")
        if len(slots) == 2 and all(sid in index for sid, _, _ in slots):
            check_pair(clause, index[slots[0][0]], index[slots[1][0]])
        if len(parents) > 1 or len(slots) != 1:
            continue
        sid, pos, metric = slots[0]
        study = index.get(sid)
        if not study or int(pos) > len(study.rows):
            continue
        row = study.rows[int(pos) - 1]
        area = getattr(row, "borough", None)
        if area and parents and area not in parents:
            raise InvalidAction("Borough and cited cell disagree. Label each area separately.")
        if board := getattr(row, "district", None):
            check_district(clause, {board})
        match = SLOT.search(clause)
        before, after = clause[: match.start()], clause[match.end() :]
        if (area or board) and metric in {
            "count",
            "violations",
            "requests",
            "base",
            "population",
            "housing_units",
        }:
            local_count_scope(before)
        if (
            isinstance(study, HousingResult)
            and study.query.split == "month"
            and (
                study.query.start[:7] != study.query.end_inclusive[:7]
                and metric in {"violations", "requests"}
            )
        ):
            subperiod_scope(before)
        if metric.endswith("_pct") and POINTS.match(after):
            raise InvalidAction("A percentage is not a percentage-point difference.")
        if metric in {"violations", "heat_per_100", "maintenance_per_100"} and (
            re.search(r"(?:complaints?|投诉[量数]?)\s*(?:[:：]|为)?\s*$", before, re.I)
            or re.match(r"\s*(?:complaints?\b|[宗件条]?投诉)", after, re.I)
        ):
            raise InvalidAction("HPD violations are not 311 complaints.")
        if metric in SIGNED_CHANGES and (value := row.metrics.get(metric)) is not None:
            direction(re.sub(r"增长率|变化率", "", before), value)
        if isinstance(study, ProfileResult) and study.query.denominator:
            if metric.endswith("_rank_move") or metric == "normalization_shift":
                if re.search(
                    r"第\s*$|(?:从|原来[的为]?|原先[的为]?)\s*$|"
                    r"\b(?:from (?:position )?|rank(?:ed)?\s*#?\s*)$",
                    before,
                    re.I,
                ):
                    raise InvalidAction("A change in rank is not a rank position.")
            if metric in {"raw_rank", "rate_rank"} and re.search(
                r"(?:ranked|rank|排名|名次).{0,10}(?:by|升了|降了)\s*$", before, re.I
            ):
                raise InvalidAction("Use rank movement for a change in position.")
            if (metric == "count" or metric.startswith("raw_")) and re.search(
                r"每(?:千|[\d,]+)[人户套]|\bper (?:capita|[\d,]+|thousand)\b|normalized|归一化",
                clause,
                re.I,
            ):
                raise InvalidAction("Use a rate or rate_rank, not a raw count or raw_rank.")
            if metric.startswith("rate") and re.search(
                r"原始(?:总量|数量|排名)|\braw (?:count|rank|total)", clause, re.I
            ):
                raise InvalidAction("Use count or raw_rank for an unnormalized claim.")
            if metric in SIGNED_CHANGES:
                values = [v for r in study.rows if (v := r.metrics.get(metric)) is not None]
                value = row.metrics.get(metric)
                if value is not None and (
                    re.search(r"最大(?:涨幅|增幅)|largest (?:rise|increase)", clause, re.I)
                    and (value <= 0 or value != max(values))
                    or re.search(r"最大(?:跌幅|降幅)|largest (?:fall|decline|drop)", clause, re.I)
                    and (value >= 0 or value != min(values))
                ):
                    raise InvalidAction("Compare signed changes within the same metric.")
            if metric.startswith("rate"):
                denominator = re.search(
                    r"每(?:千|[\d,]+)([人户套])|"
                    r"per (?:[\d,]+|thousand) (residents|people|housing units|occupied)",
                    clause,
                    re.I,
                )
                if denominator:
                    scale = re.search(r"[\d,]+", denominator[0])
                    if (scale[0].replace(",", "") if scale else "1000") != str(study.query.scale):
                        raise InvalidAction("Use the scale selected for the cited rate.")
                    expected = {
                        "人": "population",
                        "户": "occupied",
                        "套": "housing_units",
                        "residents": "population",
                        "people": "population",
                        "housing units": "housing_units",
                        "occupied": "occupied",
                    }
                    unit = (denominator[1] or denominator[2]).lower()
                    if unit == "套" and clause[denominator.end() :].startswith("已入住住房"):
                        unit = "occupied"
                    if study.query.denominator != expected[unit]:
                        raise InvalidAction("Use the denominator selected for the cited rate.")
        if isinstance(study, TransitResult):
            if study.query.operation in {"compare", "nearby"} or study.query.kind == "station":
                # Bind an explicitly named, unique stop or area to its own measurement.
                # A substring such as '116 St' is not a unique station identifier.
                names = {name for r in study.rows for name in r.label.split(" · ") if len(name) > 3}
                text = re.sub("[–—‑]", "-", clause.casefold())
                mentioned = {name for name in names if name.casefold() in text}
                longest = {
                    name
                    for name in mentioned
                    if not any(name != other and name in other for other in mentioned)
                }
                if len(longest) == 1:
                    name = next(iter(longest))
                    if name not in row.label and sum(name in r.label for r in study.rows) == 1:
                        raise InvalidAction(
                            "Bind the named location to its own T row, not the first row."
                        )
            if re.search(
                r"每百栋|每\s*100\s*栋|per 100 (?:active )?buildings", clause, re.I
            ) and not metric.endswith("_per_100"):
                raise InvalidAction(
                    "Use a district HPD per-100-building rate, not a request count."
                )
            routes = re.findall(
                r"(?<![a-zA-Z0-9])([a-zA-Z]?\d+[a-zA-Z]?)\s*(?:号线|train\b|bus\b)", clause, re.I
            )
            routes.extend(re.findall(r"\b(?:line|route)\s+([A-Za-z]?\d+[A-Za-z]?)\b", clause, re.I))
            if study.query.kind == "bus" or study.query.kind == "reliability" and row.mode == "bus":
                # Alphanumeric bus labels can appear without 'route' or 'bus'.
                routes.extend(
                    re.findall(
                        r"(?<![a-zA-Z0-9])(?:Bx|BM|QM|SIM|[BMQSX])\d{1,3}[A-Z]?(?![a-zA-Z0-9])",
                        clause,
                        re.I,
                    )
                )
            elif study.query.kind == "reliability":
                routes.extend(
                    re.findall(r"(?<![a-zA-Z])([A-Z])(?:号?线| (?:line|train)\b|\s*[:：])", clause)
                )
            if set(map(str.upper, routes)) - {line.upper() for line in row.routes}:
                raise InvalidAction("Use the route attached to this transit cell.")
            if metric in {"rides", "average", "prior"}:
                if re.match(
                    r"\s*(?:unique (?:riders|passengers)|occupied seats|名独立乘客)", after, re.I
                ):
                    raise InvalidAction("Ridership is not unique people or seat occupancy.")
                if metric == "rides" and re.search(
                    r"(?:daily average|日均)\s*[:：]?\s*$", before, re.I
                ):
                    raise InvalidAction("Use average for the daily average, not rides.")
            if study.query.kind == "yoy" and metric in {"prior", "rides"}:
                year = re.search(r"(20\d\d)年?\s*[:：]?\s*$", before)
                base = re.match(r"(20\d\d)-", row.label)
                if (
                    year
                    and base
                    and len(re.findall(r"20\d\d", before)) == 1
                    and int(year[1]) != int(base[1]) - int(metric == "prior")
                ):
                    raise InvalidAction("Use prior for the previous year and rides for this year.")
            if metric in {"arrival", "departure", "feed_time"} and not check_live_clock(
                clause, match.start(), match.end(), metric, row.direction, row.routes
            ):
                raise InvalidAction("Check the direction and timestamp role.")
            if re.match(r"\s*(?:分钟|min(?:ute)?s?\b)", after, re.I) and not (
                metric.endswith("_min") or metric in {"minutes", "min", "median", "max"}
            ):
                raise InvalidAction("This transit cell is not a duration.")
            if metric in {"minutes", "walk_min", "wait_min", "ride_min"} and (
                re.search(r"(?:步行|walk(?:ing)?)\s*(?:time|时间)?\s*[:：]?\s*$", before, re.I)
                and metric != "walk_min"
                or re.search(
                    r"(?:等待|候车|wait(?:ing)?)\s*(?:time|时间)?\s*[:：]?\s*$", before, re.I
                )
                and metric != "wait_min"
            ):
                raise InvalidAction("Distinguish walking and waiting from the total duration.")
            if (
                metric == "cjtp_pct"
                and re.search(r"终点准(?:点|时)率|terminal on.time", clause, re.I)
            ) or (
                metric == "otp_pct"
                and re.search(r"旅客准时率|customer journey|passenger on.time", clause, re.I)
            ):
                raise InvalidAction(
                    "Distinguish passenger journey performance from train terminal OTP."
                )
        if isinstance(study, HousingResult):
            if metric in {"pre_1960_pct", "acs_pct", "context_pct"}:
                key = study.query.associate or study.query.context_metric
                if (key == "age_pre1940" and "1960" in clause) or (
                    key == "older_share" and ("1940" in clause or "1939" in clause)
                ):
                    raise InvalidAction("Use the selected ACS construction-year threshold.")
            if metric in {"violations", "per_1000_units", "per_1000_renter", "per_1000_occupied"}:
                renter = re.search(
                    r"每(?:千|\s*1,?000\s*)[套户]?(?:租住|出租|租赁)"
                    r"|per (?:1,?000|thousand) renter",
                    clause,
                    re.I,
                )
                if renter and metric != "per_1000_renter":
                    raise InvalidAction("Use per_1000_renter for the renter-occupied base.")
                if (
                    metric == "per_1000_renter"
                    and not renter
                    and re.search(r"每千套住房|per (?:1,?000|thousand) housing units", clause, re.I)
                ):
                    raise InvalidAction("Use per_1000_units for the full housing stock.")
            if re.search(
                r"每千套|每\s*1,?000\s*套|per (?:1,?000|thousand) (?:units|homes|housing)",
                clause,
                re.I,
            ) and metric in {
                "violations",
                "requests",
                "per_100_buildings",
                "per_1000_people",
                "requests_per_1000_people",
            }:
                raise InvalidAction(
                    "Use the correct per_1000_units cell, not a count or other rate."
                )
            if re.search(r"每百栋|per 100 buildings", clause, re.I) and metric in {
                "violations",
                "buildings",
                "per_1000_units",
                "per_1000_renter",
                "per_1000_occupied",
                "affected_pct",
            }:
                raise InvalidAction("Use per_100_buildings for the matched violation rate.")
        if (
            metric == "rent"
            and re.search(r"挂牌|叫价|签约价|SAFMR|ZORI|asking rent", clause, re.I)
            and not re.search(r"并非|不是|不同|不等|\bnot\b", clause, re.I)
        ):
            raise InvalidAction("ACS rent is historical gross rent, not a market benchmark.")


def review_studies(
    d: Decision,
    x: Trace,
    studies: list[StudyResult],
    tables: list[Table],
    hide: bool,
    zh: bool,
    *,
    profiles: list[ProfileResult] | None = None,
    housing: list[HousingResult] | None = None,
    rentals: list[RentalResult] | None = None,
    transit: list[TransitResult] | None = None,
    places: list[PublicArea] | None = None,
    calculations: list[Result] | None = None,
    question: str = "",
) -> tuple[Reply, list[str]]:
    profiles = profiles or []
    housing = housing or []
    rentals = rentals or []
    transit = transit or []
    analyses = [*studies, *profiles, *housing]
    parts, refs, ordinary = [], [], []
    feedback = []
    x.answer_checks += 1
    # The planner chooses scope and can continue into any other study. For a pure
    # inventory, print the exact matrix instead of trusting a prose transcription.
    if (
        not profiles
        and not housing
        and not rentals
        and not transit
        and studies
        and all(s.query.operation == "coverage" and s.rows for s in studies)
        and all(t.reused for t in tables)
    ):
        if set(x.objectives) <= supported(studies) | {"discussion", "explanation"}:
            for study in studies:
                text, cells = inventory(study, zh)
                parts.append(text)
                refs.extend(cells)
            x.completed = x.objectives[:]
            x.unanswered = []
            x.delivered_by = {goal: [s.id for s in studies] for goal in x.completed}
            x.checked_metrics += len(refs)
            x.explanation_source = "renderer"
            x.validated = x.grounded = True
            return Reply(
                status="success",
                execution=x,
                answer="\n\n".join(parts),
                studies=studies,
                study_references=refs,
                hide_study_charts=hide,
            ), []
    draft = without_labels(
        canonical_refs(d.answer), {s.id for s in [*analyses, *transit, *rentals, *tables]}
    )
    # Bare 套 is a unit classifier, not a claim that vacant units are in scope.
    # Make the actual denominator visible rather than rejecting a correct rate.
    for profile in profiles:
        if profile.query.denominator == "occupied":
            draft = re.sub(
                rf"每(千|[\d,]+)套(?=\s*\[{re.escape(profile.id)}\.\d+\.rate\])",
                r"每\1套已入住住房",
                draft,
            )
    if (
        rentals
        and not (transit or analyses or tables)
        and all(r.query.metric == "split" for r in rentals)
    ):
        # compose() renders the supplied scenarios and exact differences locally.
        # Never treat a model transcription of the arithmetic as a database claim.
        draft = ""
    local_market = any(
        t.comparison is not None
        and (t.comparison.criteria.rent or t.comparison.criteria.budget is not None)
        for t in transit
    )
    brief = brief_measurement(question) or (
        bool(question and (studies or housing or profiles))
        and not re.search(
            r"精确|精准|原始|小数|精度|四舍五入|exact|decimal|precision|unrounded", question, re.I
        )
    )
    peers = cited_study_values(draft, [*analyses, *transit]) if brief else {}
    table_peers = cited_values(draft, tables) if brief else {}
    district = places[0].district if places and len(places) == 1 else None
    districts = district_codes(tables)
    districts.update(d for s in analyses for d in s.query.districts)
    districts.update(r.district for h in [*housing, *transit] for r in h.rows if r.district)
    if district:
        districts.add(district)
    rank_comparisons = [rank for h in housing if (rank := h.ranks())]
    check_ranking = (
        len(rank_comparisons) == 1
        and not any(h.query.denominator not in {None, "housing_units"} for h in housing)
        and not any(p.query.denominator for p in profiles)
        and not any(t.query and t.query.baseline for t in tables)
        and not re.search(
            r"每千人|每百栋|per capita|per .*buildings|per .*residents", question, re.I
        )
    )
    accepted: list[tuple[str, list[str], list[str]]] = []
    target_direction = live_direction(question)
    arrival_refs = Counter(sid for sid, _, key in SLOT.findall(draft) if key == "arrival")
    next_arrivals = {
        t.id: next_prediction(t, target_direction, zh)
        for t in transit
        if t.query.operation == "live"
        and target_direction
        and arrival_refs[t.id] == 1
        and re.search(r"\bnext\b|下一班|下班车", question, re.I)
    }
    corrected_journeys: set[str] = set()
    # Preserve boundaries when a model emits runs of cell slots like footnotes.
    # Apply before validation, never split a decimal, date or source identifier.
    draft = re.sub(r"(?<=\])(?=\[[ECAWHT]\d+\.)", " / ", draft)
    # Coefficients are dimensionless. A trailing scale belongs to the outcome.
    draft = re.sub(
        r"(\[[HA]\d+\.\d+\.(?:(?:raw|units)_)?(?:pearson|spearman)\])(?= per \d)",
        r"\1 for the rate",
        draft,
    )
    for sentence in sentences(draft):
        try:
            check_proxy_claim(sentence, places)
            if local_market:
                check_market_claim(sentence)
            sentence, saved = mask_inputs(sentence, transit, rentals, question)
            if (rentals or local_market) and re.search(r"\[R\d|\bR\d+\b", sentence):
                raise InvalidAction("R figures are rendered locally. Do not put R IDs in prose.")
            if housing and not re.search(
                r"无法|不能|不是|并非|不代表|\b(?:not|cannot|no)\b", sentence, re.I
            ):
                if check_ranking:
                    check_housing_order(sentence, rank_comparisons[0], question)
                if (
                    check_ranking
                    and rank_comparisons[0]["unchanged"]
                    # A 311 rank may move even when the HPD rank does not.
                    and not re.search(
                        r"311|投诉|请求|complaints?|requests?|没有|未曾|不曾|并未|didn't",
                        sentence,
                        re.I,
                    )
                    and re.search(
                        r"(?:排名|名次|排序)[^未不没，。]{0,5}(?:下降|上升|升高|升至|下滑|降低|改变了)|"
                        r"(?:升|退|落|降|跌)(?:到|至)第|"
                        r"\b(?:rose|fell|dropped|moved|climbed) (?:from|to) "
                        r"(?:#?\d|first|second|third)|"
                        r"\b(?:rankings?|order) (?:changed|shifted|reversed)\b",
                        sentence,
                        re.I,
                    )
                ):
                    raise InvalidAction(
                        "HPD ranking by count and per 1,000 housing units is unchanged. "
                        "Check the calculated rankings."
                    )
                if re.search(
                    r"(?:截至|截止|as of).{0,14}(?:20\d\d|月|\b(?:jan|feb|mar|apr|may|jun|jul|"
                    r"aug|sep|oct|nov|dec)).{0,24}(?:未结|未关|仍开|开放|未解决|open)|"
                    r"(?:open|未结|未关).{0,12}(?:as of|截至).{0,15}20\d\d",
                    sentence,
                    re.I,
                ):
                    raise InvalidAction(
                        "Only status observed at acquisition, no historical open stock."
                    )
                if re.search(
                    r"投诉查实率|投诉转化率|complaint (?:conversion|substantiation) rate",
                    sentence,
                    re.I,
                ):
                    raise InvalidAction("No individual links or complaint conversion rates.")
            if (
                profiles
                and not re.search(
                    r"不能|无法|未必|并非|不(?:能|代表|说明|意味着)|\b(?:not|cannot|can't|doesn't)\b",
                    sentence,
                    re.I,
                )
                and re.search(
                    r"(?:说明|意味着|表明|证明).{0,12}(?:房源|租房选择|租盘|租房供应)(?:很|更|较)?(?:充足|多|少|紧张)|"
                    r"(?:means?|shows?|indicates?) (?:there (?:is|are) )?(?:more|fewer|plenty of) "
                    r"(?:available )?(?:listings|rentals|rental options)",
                    sentence,
                    re.I,
                )
            ):
                raise InvalidAction("ACS does not measure the current supply of listings")
            table_cells = []
            if "[E" in sentence or "[C" in sentence:
                check_local_cells(sentence, [*analyses, *transit])
                # Mask the entire token, including an explicit percent suffix, so each
                # binder checks its own units and the result never gets a second '%'.
                slots = list(re.finditer(SLOT.pattern + r"[%％]?", sentence))
                masked = re.sub(SLOT.pattern + r"[%％]?", "\ufffc", sentence)
                if re.search(r"\[[AWHT]\d", masked):
                    raise InvalidAction("Unknown analytical reference")
                prose = bind(
                    masked,
                    tables,
                    calculations=calculations,
                    question=question,
                    places=places,
                    peers=table_peers,
                )
                if prose.rejected or prose.text.count("\ufffc") != len(slots):
                    raise InvalidAction(
                        "Check the 311 value and its scope: " + "; ".join(sorted(prose.issues))
                    )
                values = []
                text = prose.text
                for slot in slots:
                    printed, cells = study_text(
                        slot[0],
                        studies,
                        profiles,
                        housing=housing,
                        transit=transit,
                        brief=brief,
                        peers=peers,
                        currency_in_context=bool(CURRENCY.search(sentence)),
                    )
                    text = text.replace("\ufffc", printed, 1)
                    values.extend(cells)
                table_cells = prose.references
                # bind() trims a standalone fragment. Restore its paragraph or
                # word separator when joining separately verified mixed sentences.
                text = sentence[: len(sentence) - len(sentence.lstrip())] + text
            else:
                text, values = study_text(
                    correct_district(sentence, districts, district),
                    studies,
                    profiles,
                    housing=housing,
                    transit=transit,
                    brief=brief,
                    peers=peers,
                    districts=districts,
                    places=places,
                )
            # A source timestamp is not a predicted arrival. Even without an explicit
            # direction in the answer, 'next' must name the first confirmed matching row.
            for ref in values:
                source = ref.partition(".")[0]
                if source in next_arrivals and ref.endswith(".arrival"):
                    expected = next_arrivals[source]
                    if not expected or ref != expected[1]:
                        raise InvalidAction(
                            "Use the earliest confirmed arrival in the requested direction."
                        )
            if text.count("\ufff9") != len(saved):
                raise InvalidAction("Invalid constraint display")
            inputs = iter(saved)
            text = re.sub("\ufff9", lambda _, source=inputs: next(source), text)
            accepted.append((text, values, table_cells))
        except InvalidAction as exc:
            x.removed_claims += 1
            feedback.append(str(exc))
            if (
                isinstance(exc, journey_review.JourneyConflict)
                and exc.result.id not in corrected_journeys
            ):
                # Replace just the unsound rationale, once. Keep other findings and advice.
                text, cells = exc.correction(zh)
                if text:
                    accepted.append((f"\n\n{text}\n\n", cells, []))
                    corrected_journeys.add(exc.result.id)
    if corrected_journeys and len(accepted) == len(corrected_journeys):
        x.fallback = True
    if x.rounds:
        x.rounds[-1]["omitted"] = len(feedback)
    # A broken ranking comparison must not erase independent measurements or advice.
    broken_rank = any(issue.startswith("HPD ranking") for issue in feedback)
    for text, values, table_cells in accepted:
        if broken_rank and re.search(
            r"排名|名次|第[一二三四五\d]|rank|(?:first|second|third) place", text, re.I
        ):
            x.removed_claims += 1
            continue
        parts.append(text)
        refs.extend(values)
        ordinary.extend(table_cells)
    x.verification_issues = sorted(set(x.verification_issues + feedback))
    x.checked_metrics += len(refs) + len(ordinary)
    answer = "".join(parts).strip()
    contextual = [
        h
        for h in housing
        if h.query.context_metric and h.survey and any(ref.startswith(h.id + ".") for ref in refs)
    ]
    if answer and contextual and not re.search(r"CDTA|近似边界|边界不同", answer, re.I):
        note = (
            "辖区比较按每百栋 HPD 在册活跃楼栋计算违规率，ACS 2020–2024 年 CDTA 仅作近似背景。"
            if zh
            else "District rates use 100 active HPD buildings as the base. "
            "The 2020–2024 ACS district equivalents (CDTAs) provide approximate context."
        )
        answer += "\n\n" + note
    if transit and feedback and answer.endswith(("；", "，", ";", ",")):
        answer = answer[:-1] + ("。" if zh else ".")
    if d.clarify and d.clarify.slot == "area" and transit and not feedback and answer:
        # The planner can ask for a campus/stop after looking up alternatives. A
        # search card alone neither answers a journey request nor resolves the site.
        x.clarification_slot = "area"
        x.unanswered = x.objectives
        return Reply(
            status="clarify",
            execution=x,
            pending=d.clarify,
            answer=answer,
            transit=[t for t in transit if t.query.operation == "search"],
        ), []
    source_ids = {ref.partition(".")[0] for ref in ordinary} | set(d.sources)
    delivered = [
        t
        for t in tables
        if t.id in source_ids and (not t.reused or t.id in {r.partition(".")[0] for r in ordinary})
    ]
    available = supported(
        studies, profiles, housing, rentals, transit, question=question
    ) | capacity(delivered, x)
    if places and (delivered or analyses or rentals):
        available.add("geography")
    # A source name or a sample size alone is not a surviving quantitative
    # finding. Ask the planner to repair a dropped part, not the whole turn.
    if feedback:
        mixes = {
            t.id for t in tables if not t.reused and t.query and "category" in t.query.group_by
        }
        if mixes and not any(ref.partition(".")[0] in mixes for ref in ordinary):
            available.discard("mix")
        periods = {s.id for s in studies if s.query.operation == "summary" and s.rows}
        if periods and not any(
            ref.partition(".")[0] in periods
            and (
                ref.split(".")[-1] in {"mean", "min", "max", "daily_mean", "daily_sum_mm", "sum_mm"}
                or ref.split(".")[-1].startswith("month_")
            )
            for ref in refs
        ):
            available.discard("weather")
    missing = (set(x.objectives) - available) | (set(d.missing) & set(x.objectives))
    # A timetable or a station search alone isn't evidence of actual operations.
    if "transit" in x.objectives and transit:
        needs_performance = any(t.query.reliability for t in transit) or re.search(
            r"历史运营|交通可靠性|线路可靠性|historical (?:performance|reliability)", question, re.I
        )
        if needs_performance and not any(
            t.query.kind == "reliability"
            and any(
                v is not None for row in t.rows for k, v in row.metrics.items() if k != "population"
            )
            for t in transit
        ):
            missing.add("transit")
        if all(t.query.operation == "search" for t in transit) and re.search(
            r"通勤|行程时间|客流|commute|travel time|ridership", question, re.I
        ):
            missing.add("transit")
    if "transit" in x.objectives and any(
        t.query.operation == "live" and not t.rows for t in transit
    ):
        missing.add("transit")
    if (
        "transit" in x.objectives
        and any(t.query.operation in {"live", "search"} for t in transit)
        and re.search(
            r"下(?:一)?班|几点到|预计到|到站时间|next (?:\w+ ){0,2}(?:train|bus)|predicted arrival",
            question,
            re.I,
        )
        and not any(
            (r.arrival or r.departure) and (not target_direction or r.direction == target_direction)
            for t in transit
            if t.query.operation == "live"
            for r in t.rows
        )
    ):
        missing.add("transit")
    if (
        not profiles
        and not housing
        and not rentals
        and not transit
        and not delivered
        and not any(s.rows for s in studies)
    ):
        status = "unavailable"
        answer = answer or (
            "所选范围内没有可用气象数据。" if zh else "No usable weather data for this selection."
        )
        feedback = []
    else:
        # A practical comparison can cite a result without repeating a number from it.
        # Keep rejected measurements and missing quantitative goals on the repair path.
        cited = any(t.id in d.sources and t.total is not None for t in delivered) or any(
            v is not None
            for s in analyses
            if s.id in d.sources
            for row in s.rows
            for v in row.metrics.values()
        )
        # Structured itinerary cards are deterministic, even when an explicit request
        # cannot be routed. Do not require a made-up measurement for an empty result.
        cited |= any(t.id in d.sources for t in transit)
        if not rentals and (not answer or (not refs and not ordinary and (not cited or feedback))):
            feedback.append(
                "Cite results in sources or use non-null [T1.1.metric], [A1.1.metric], "
                "[H1.1.metric] or [W1.1.metric] from current rows."
            )
        if "association" in missing and studies and delivered:
            feedback.append(
                "For a statistical association use a linked study with operation association, "
                "the same variable, dates, geography and 311 filters. A monthly summary alone "
                "is descriptive."
            )
        if missing - set(d.missing):
            feedback.append(
                "Use tools or explain missing objectives: " + ", ".join(sorted(missing))
            )
        status = "partial" if feedback or missing else "success"
        if (
            refs
            and answer
            and not missing
            and feedback
            and not rentals
            and not broken_rank
            and not any("strongest lag" in issue for issue in feedback)
        ):
            feedback.clear()  # retain valid claims after an isolated omission
        if (
            local_market
            and (
                answer
                or all(t.id in d.sources for t in transit)
                and any(issue.startswith("Only the local screen") for issue in feedback)
            )
            and not missing
            and not hide
            and not (tables or rentals or analyses)
            and all(t.comparison is not None and t.checked for t in transit)
            and feedback
            and all(
                issue.startswith(
                    (
                        "Only the local screen",
                        "Use a verified monetary cell",
                        "Use [Tn.row.metric]",
                        "Cite results in sources",
                    )
                )
                for issue in feedback
            )
        ):
            # The planner cannot replace a redacted price/fit statement with another figure.
            # The panel, not a second price guess, carries the comparison. Remain partial.
            if not answer:
                answer = (
                    "请在本机比较表核对预算、通勤上限和缺失数据，再决定实地查看哪些地点。"
                    if zh
                    else "Check the budget, travel limits and missing data in the local comparison "
                    "before choosing where to visit."
                )
                x.fallback = True
            feedback.clear()
    x.completed = sorted(set(x.objectives) - missing)
    x.unanswered = sorted(missing)
    x.delivered_by = {
        goal: [s.id for s in studies if goal in supported([s])]
        + [p.id for p in profiles if goal in supported([], [p])]
        + [h.id for h in housing if goal in supported([], [], [h])]
        + [r.id for r in rentals if goal in supported([], rentals=[r])]
        + [t.id for t in transit if goal in supported([], transit=[t], question=question)]
        + [t.id for t in delivered if goal in capacity([t], x)]
        for goal in x.completed
    }
    for goal in x.completed:
        if not x.delivered_by[goal] and goal in {"geography", "comparison"}:
            x.delivered_by[goal] = [
                s.id for s in [*analyses, *rentals, *transit, *delivered] if s.rows
            ]
    x.validated = bool(answer)
    observed = any(t.rows or (t.comparison is not None and t.checked) for t in transit)
    x.grounded = bool((refs or ordinary or observed) and answer)
    relevant = [s for s in studies if s.query.operation != "coverage"]
    notes = dict.fromkeys(note for s in relevant if (note := data_note(s, zh)))
    x.explanation_source = "renderer" if x.fallback else "validated_model" if x.validated else None
    reply = Reply(
        status=status,
        execution=x,
        answer=answer,
        details="\n\n".join(notes),
        studies=studies,
        profiles=profiles,
        housing=housing,
        rentals=rentals,
        transit=transit,
        study_references=refs,
        hide_study_charts=hide,
        evidence=delivered,
        views=[] if hide else views(d, delivered),
        references=ordinary,
    )
    # A surviving component can clear feedback without restoring the omitted comparison.
    partial_transit = (
        status == "partial"
        and x.removed_claims
        and any(
            t.query.operation == "journey" and len(t.rows) > 1 or t.query.kind == "reliability"
            for t in transit
        )
    )
    if (
        (feedback or partial_transit)
        and not missing
        and transit
        and not (tables or analyses or rentals)
        and all(t.id in d.sources for t in transit)
        and not d.clarify
    ):
        # A deterministic replacement for a rejected measurement needs no second
        # transcription. Leave multi-source gaps and unresolved questions for repair.
        restore_transit_findings(reply, zh, question)
        if all(any(ref.startswith(t.id + ".") for ref in reply.study_references) for t in transit):
            feedback.clear()
            x.validated = True
            if not answer:
                x.explanation_source = "renderer"
                x.fallback = True
    return reply, list(dict.fromkeys(feedback))
