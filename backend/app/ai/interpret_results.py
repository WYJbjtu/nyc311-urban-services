"""Turn-local interpretation of verified measurements. No output goes into model context."""

import re
from collections import Counter

from backend.app.ai.area_comparison import Candidate, Comparison
from backend.app.ai.area_context import title
from backend.app.ai.decisions import Reply, investigate_further
from backend.app.ai.meaning import ALIASES, Objective, window
from backend.app.ai.semantic import TIME, Table, unrounded
from backend.app.schemas.geography import BOROUGHS

SERIES = {
    "daily": ("日均请求量", "Requests per day", "件/天", "requests/day"),
    "closed_percent": ("结案率", "Closed share", "个百分点", "pp"),
    "hours": ("结案时长中位数", "Median time to close", "小时", "hours"),
}


def trend(table: Table, metric: str, zh: bool) -> str:
    q = table.query
    if (
        not q
        or len(q.group_by) != 1
        or q.group_by[0] not in TIME
        or q.baseline
        or table.coverage != "complete"
        or len(table.rows) < 2
        or table.truncated
    ):
        return ""
    values = [unrounded(r, metric) for r in table.rows]
    changes = [getattr(r, metric + "_delta") for r in table.rows[1:]]
    if None in values or None in changes:
        return ""
    name = SERIES[metric][0 if zh else 1]
    unit = SERIES[metric][2 if zh else 3]
    suffix = "%" if metric == "closed_percent" else ""
    places = [title(b, None, zh) for b in q.boroughs]
    scope = " / ".join(places) or ("全市" if zh else "NYC")
    if q.boroughs and len(q.boroughs) == 5:
        scope = "五个行政区合计" if zh else "Five named boroughs"
    if q.districts:
        scope = "CD " + " / ".join(map(str, q.districts))

    if q.categories:
        categories = list(dict.fromkeys(c.casefold() for c in q.categories))
        if len(categories) == 1:
            category = q.categories[0]
            if zh:
                category = next(
                    (
                        s
                        for s, v in ALIASES.items()
                        if v.casefold() == categories[0] and not s.isascii()
                    ),
                    category,
                )
            scope += " · " + category
        else:
            scope += " · " + ("所选类别" if zh else "Selected categories")

    def stamp(i: int) -> str:
        label = table.rows[i].labels[0]
        return label[:7] if q.group_by == ["month"] else label

    def level(i: int) -> str:
        return f"{stamp(i)} {values[i]:,.2f}{suffix}"

    first, last = values[0], values[-1]
    dif = last - first
    head = f"{scope} · {name} · {level(0)} → {level(-1)}（{dif:+.2f} {unit}）"
    if not zh:
        head = head.replace("（", " (").replace("）", ")")
    if len(values) == 2:
        return head
    if len(values) > 6:
        largest = max(range(1, len(values)), key=lambda i: abs(changes[i - 1]))
        prefix = "最大相邻变化" if zh else "Largest adjacent change"
        return (
            f"{head}\n\n{prefix} · {stamp(largest - 1)} → {stamp(largest)} "
            f"{changes[largest - 1]:+.3f} {unit}"
        )
    parts = []
    for i, d in enumerate(changes, 1):
        direction = (
            ("上升" if d > 0 else "下降" if d < 0 else "持平")
            if zh
            else ("up" if d > 0 else "down" if d < 0 else "unchanged")
        )
        step = f"{stamp(i)} {direction}"
        if d:
            step += f" {abs(d):.3f} {unit}"
        parts.append(step)
    return head + "\n\n" + ("，".join(parts) + "。" if zh else ", ".join(parts) + ".")


def regional(table: Table, zh: bool) -> tuple[str, list[str]]:
    """Identify offsets using complete prefix bases, never sums of displayed leaders."""
    q = table.query
    if (
        not q
        or not q.baseline
        or q.group_by != ["borough", "category"]
        or q.categories
        or q.exclude
        or q.agencies
        or q.districts
    ):
        return "", []
    groups = {}
    for i, r in enumerate(table.rows, 1):
        if r.labels[0] != "Unspecified" and r.net is not None:
            groups.setdefault(r.labels[0], []).append((i, r))
    lines = []
    exceptions = []
    refs = []
    for b, items in sorted(groups.items(), key=lambda item: item[1][0][1].net):
        i, first = items[0]
        refs.append(f"{table.id}.{i}.net")
        label = title(b, None, zh)
        line = f"{label} {first.net:+,}"
        offsets = [(j, r) for j, r in items if r.delta * first.net < 0]
        if offsets:
            j, r = max(offsets, key=lambda item: abs(item[1].delta))
            refs.append(f"{table.id}.{j}.delta")
            name = r.labels[-1]
            if zh:
                name = next((s for s, v in ALIASES.items() if v == name and not s.isascii()), name)
            line += f" ({name} {r.delta:+,.0f})"
            if first.net < 0:
                exceptions.append(label)
        lines.append(line)
    if not lines:
        return "", []
    span = f"{q.baseline.start} – {q.baseline.end_inclusive} → {q.start} – {q.end_inclusive}"
    note = (
        "311 请求量净变化，括号内是所列类别中最大的反向变化。"
        if zh
        else "Net 311 requests (largest opposing change among displayed categories)."
    )
    if exceptions:
        note = (
            "、".join(exceptions) + "的总量下降，但部分类型增加。"
            if zh
            else ", ".join(exceptions) + " saw fewer requests overall despite category increases. "
        ) + note
    return f"{note}\n{span}\n" + "\n".join(lines), refs


def concentration(tables: list[Table], zh: bool) -> tuple[str, list[str]]:
    """Recover a test of concentration when a model's attribution was rejected."""
    if len(tables) != 2 or any(
        not t.query
        or t.query.group_by != ["month"]
        or t.query.baseline
        or t.query.closure
        or t.truncated
        or t.coverage != "complete"
        or not t.total
        or not t.rows
        or t.query.agencies
        or t.query.exclude
        or t.query.districts
        or len(t.query.categories) != 1
        or len(t.query.boroughs) > 1
        for t in tables
    ):
        return "", []
    a, b = sorted(tables, key=lambda t: t.query.start)
    x, y = a.query, b.query
    if (
        a.edition != b.edition
        or a.dataset != b.dataset
        or x.end_inclusive >= y.start
        or x.start[:4] != x.end_inclusive[:4]
        or y.start[:4] != y.end_inclusive[:4]
        or x.start[4:] != y.start[4:]
        or x.end_inclusive[4:] != y.end_inclusive[4:]
        or x.boroughs != y.boroughs
        or x.categories != y.categories
        or a.total != sum(r.count for r in a.rows)
        or b.total != sum(r.count for r in b.rows)
    ):
        return "", []
    i, high = max(enumerate(b.rows, 1), key=lambda pair: pair[1].count)
    month = high.labels[0][:7]
    scope = title(y.boroughs[0], None, zh) if y.boroughs else ("全市" if zh else "NYC")
    head = (
        f"{scope} · {y.categories[0]}\n{x.start} – {x.end_inclusive}  {a.total:,} → "
        f"{y.start} – {y.end_inclusive}  {b.total:,} ({b.total - a.total:+,})"
    )
    refs = [a.id + ".total", b.id + ".total", f"{b.id}.{i}.count"]
    share = f"{100 * high.count / b.total:.1f}%"
    detail = (
        f"{month} 有 {high.count:,} 件，占后一期的 {share}。"
        if zh
        else f"{month} accounted for {high.count:,} requests ({share} of the later period). "
    )
    for j, row in enumerate(a.rows, 1):
        if row.labels[0][5:7] == month[5:] and len(b.rows) > 1:
            refs.append(f"{a.id}.{j}.count")
            other = (b.total - high.count) - (a.total - row.count)
            detail += (
                f"两年都扣除这个月后，其余月份合计变化 {other:+,} 件。"
                if zh
                else f"Excluding that month in both years leaves a change of {other:+,}. "
            )
            break
    detail += (
        "这种分布本身无法区分实际事件和上报行为的变化。"
        if zh
        else "This pattern cannot separate changes in events from changes in reporting."
    )
    return head + "\n\n" + detail, refs


def matched_groups(tables: list[Table], zh: bool) -> tuple[str, list[str]]:
    """Contrast comparable public components. A missing top-N row has unknown count."""
    if len(tables) != 2 or any(not t.query or t.reused or t.coverage != "complete" for t in tables):
        return "", []
    a, b = sorted(tables, key=lambda t: t.query.start)
    x, y = a.query, b.query
    if (
        a.edition != b.edition
        or a.dataset != b.dataset
        or x.baseline
        or x.closure
        or x.group_by not in (["category"], ["borough"], ["agency"], ["borough", "category"])
        or x.end_inclusive >= y.start
        or x.start[4:] != y.start[4:]
        or x.end_inclusive[4:] != y.end_inclusive[4:]
        or x.start[:4] != x.end_inclusive[:4]
        or y.start[:4] != y.end_inclusive[:4]
        or x.model_copy(update={"start": y.start, "end_inclusive": y.end_inclusive}).key()
        != y.key()
    ):
        return "", []
    prior = {tuple(r.labels): (i, r.count) for i, r in enumerate(a.rows, 1)}
    aligned = []
    for j, r in enumerate(b.rows, 1):
        i, old = prior.get(tuple(r.labels), (None, None))
        if old is not None and r.count is not None and "Unspecified" not in r.labels:
            aligned.append((r.count - old, i, j, old, r))
    if not aligned:
        return "", []
    low = min(aligned, key=lambda pair: pair[0])
    high = max(aligned, key=lambda pair: pair[0])
    chosen = [high, low] if low[0] < 0 < high[0] else [max(aligned, key=lambda p: abs(p[0]))]
    parts = [f"{x.start} – {x.end_inclusive} → {y.start} – {y.end_inclusive}"]
    parts.append(
        "两期均列出的分组中，311 请求量变化最明显的是"
        if zh
        else "Largest 311 count changes among groups listed in both periods"
    )
    refs = []
    for change, i, j, old, row in chosen:
        refs.extend([f"{a.id}.{i}.count", f"{b.id}.{j}.count"])
        names = []
        for dim, label in zip(y.group_by, row.labels, strict=True):
            if dim == "borough":
                label = title(label, None, zh)
            elif zh and dim == "category":
                label = next(
                    (s for s, v in ALIASES.items() if v == label and not s.isascii()), label
                )
            names.append(label)
        parts.append(f"{' · '.join(names)}  {old:,} → {row.count:,} ({change:+,})")
    if a.truncated or b.truncated:
        parts.append(
            "排名截断，未列项不能当作零，不能据此断言所有分组的变化。"
            if zh
            else (
                "Rankings are truncated. Unlisted groups are unknown, "
                "so this need not hold for all groups."
            )
        )
    return "\n".join(parts), refs


def monthly_leads(
    rows: list[tuple[str, str, int]], areas: set[str], start: str, end: str, zh: bool
) -> str:
    """Summarize a complete panel, without filling absent cells or breaking ties."""
    panel: dict[str, dict[str, int]] = {}
    if len(areas) < 2 or not areas <= set(BOROUGHS):
        return ""
    for month, place, value in rows:
        bucket = panel.setdefault(month[:7], {})
        if place in bucket or value < 0:
            return ""
        bucket[place] = value
    n = (int(end[:4]) - int(start[:4])) * 12 + int(end[5:7]) - int(start[5:7]) + 1
    if (
        n < 2
        or n != len(panel)
        or any(set(b) != areas or not start[:7] <= m <= end[:7] for m, b in panel.items())
    ):
        return ""
    wins: Counter[str] = Counter()
    leaders = []
    for month, b in sorted(panel.items()):
        best = max(b.values())
        top = [key for key, value in b.items() if value == best]
        if len(top) == 1:
            wins[top[0]] += 1
        names = " / ".join(title(place, None, zh) for place in top)
        leaders.append(f"{month} · {names} {best:,}")
    scores = ("，" if zh else ", ").join(
        f"{title(place, None, zh)} {k}/{n}" for place, k in wins.most_common()
    )
    caption = (
        "各区按月件数单独居首的次数（不计并列）"
        if zh
        else ("Months with the highest count among selected boroughs (excluding ties)")
    )
    if not wins:
        caption = "每月都有并列第一" if zh else "Every month has a tie for first"
    heading = f"{start} – {end} · {caption}" + (f" · {scores}" if scores else "")
    return heading + "\n\n" + "\n".join(leaders)


def panel_leaders(reply: Reply, tables: list[Table], zh: bool, *, partial: bool) -> None:
    if (
        len(tables) + len(reply.housing) != 1
        or reply.profiles
        or reply.studies
        or reply.transit
        or reply.rentals
    ):
        return
    rows: list[tuple[str, str, int]] = []
    if tables:
        t = tables[0]
        q = t.query
        if (
            not q
            or q.districts
            or t.truncated
            or t.coverage != "complete"
            or q.baseline
            or sorted(q.group_by) != ["borough", "month"]
        ):
            return
        i = q.group_by.index("month")
        for r in t.rows:
            if r.count is None or len(r.labels) != 2:
                return
            rows.append((r.labels[i], r.labels[1 - i], r.count))
        source, metric, size = "311", "count", len(t.rows)
        if q.categories and len({name.casefold() for name in q.categories}) == 1:
            source += " · " + q.categories[0]
        selector = q
    else:
        h = reply.housing[0]
        if h.query.districts or h.query.group_by != ["borough", "month"]:
            return
        for cell in h.rows:
            value = cell.metrics.get("violations")
            if not cell.group or not cell.borough or not isinstance(value, int):
                return
            rows.append((cell.group, cell.borough, value))
        source, metric, size = "HPD", "violations", len(h.rows)
        if h.query.classes:
            classes = "/".join(h.query.classes)
            source += f" · {classes} 类" if zh else f" · Class {classes}"
        selector = h.query
    summary = monthly_leads(
        rows, set(selector.boroughs or BOROUGHS), selector.start, selector.end_inclusive, zh
    )
    if summary:
        refs = reply.references if tables else reply.study_references
        sid = tables[0].id if tables else reply.housing[0].id
        if not partial:
            refs.clear()
        refs.extend(f"{sid}.{j}.{metric}" for j in range(1, size + 1))
        if partial:
            summary = summary.split("\n\n")[0] + "\n\n" + reply.answer
        reply.answer = f"{source} · {summary}"
        reply.execution.explanation_source = "renderer"


def local_recommendation(screen: Comparison, zh: bool) -> str:
    """Explain a concrete tradeoff only after all external inference has finished."""
    c = screen.criteria
    fits = [
        r
        for r in screen.rows
        if r.within and r.median is not None and any(o.status == "within" for o in r.offers)
    ]
    if not fits or c.soft_budget or c.soft_commute or c.budget is None:
        return ""
    fastest = min(fits, key=lambda r: r.median)
    note = (
        f"先看 {fastest.area}。在班表和挂牌中位数都符合上限的候选中，"
        f"这里三次出发的通勤中位数最短，约 {fastest.median:.0f} 分钟。"
        if zh
        else f"Start with {fastest.area}. Among the options meeting the commute limit and "
        f"asking-rent benchmark, it has the shortest median trip across three departures "
        f"({fastest.median:.0f} min)."
    )

    def value(row: Candidate, key: str) -> float | None:
        if key == "noise":
            if row.noise is None or not row.requests:
                return None
            return row.noise / row.requests
        return getattr(row, key)

    for key, cn, en in (
        ("noise", "住宅噪音投诉占比", "residential noise share of requests"),
        ("heat", "每百栋供暖热水违规数", "heat and hot-water violations per 100 buildings"),
        ("maintenance", "每百栋违规数", "violations per 100 buildings"),
    ):
        if not getattr(c, key) or value(fastest, key) is None:
            continue
        candidates = [r for r in fits if value(r, key) is not None and r.area != fastest.area]
        if not candidates:
            continue
        other = min(candidates, key=lambda r: value(r, key))
        if value(other, key) < value(fastest, key):
            note += (
                f"也可看 {other.area}，其辖区{cn}更低，通勤约 {other.median:.0f} 分钟。"
                if zh
                else f" Also consider {other.area} for a lower district measure of {en} "
                f"and a median trip of about {other.median:.0f} min."
            )
            break
    return note + (
        "地区数据只能帮你初筛，签约前请核实实际租金和楼内情况。"
        if zh
        else " Check the actual rent and building conditions before signing."
    )


def recover_measures(reply: Reply, tables: list[Table], o: Objective, zh: bool) -> None:
    """Keep a verified result when sentence-level checks removed its description."""
    x = reply.execution
    if (
        reply.status != "partial"
        or not (x.removed_claims or (x.fallback and o.metric == "daily" and not reply.profiles))
        or reply.studies
        or reply.rentals
        or reply.housing
        or reply.transit
    ):
        return
    pooled = [t for t in tables if t.query.group_by == ["weekday"]]
    if (
        pooled
        and not reply.profiles
        and o.metric == "daily"
        and not reply.references
        and all(t.weekend_daily is not None and t.weekday_daily is not None for t in pooled)
    ):
        lines = []
        for t in pooled:
            query = t.query
            if (
                query.agencies
                or query.exclude
                or query.districts
                or len(query.boroughs) > 1
                or query.closure
            ):
                return
            place = title(query.boroughs[0], None, zh) if query.boroughs else "NYC"
            label = " / ".join(query.categories) or "311"
            week, end = t.weekday_daily, t.weekend_daily
            key = f"{place} · {label} ({query.start} – {query.end_inclusive})"
            lines.append(
                f"{key}，周一至周五日均 {week:,.1f} 件，周末日均 {end:,.1f} 件。"
                if zh
                else f"{key} averaged {week:,.1f} per weekday and {end:,.1f} per weekend day."
            )
        if x.fallback:
            # The local comparison replaces the generic inventory of every source row.
            reply.answer = "\n".join(lines)
            directions = {
                t.weekend_daily > t.weekday_daily
                for t in pooled
                if t.weekend_daily != t.weekday_daily
            }
            if (
                len(directions) == 2
                and len(pooled) == 2
                and all(
                    getattr(pooled[0].query, key) == getattr(pooled[1].query, key)
                    for key in ("start", "end_inclusive", "boroughs")
                )
            ):
                reply.answer = (
                    (
                        "两类请求的周末变化方向相反。"
                        if zh
                        else "The two categories show opposite weekend patterns."
                    )
                    + "\n"
                    + reply.answer
                )
            x.explanation_source = "renderer"
        else:
            reply.answer = "\n".join(lines) + "\n\n" + reply.answer
        reply.references = [f"{t.id}.{k}_daily" for t in pooled for k in ("weekday", "weekend")]
        x.checked_metrics += len(reply.references)
    elif len(reply.profiles) == 1 and len(reply.profiles[0].rows) == 1:
        profile = reply.profiles[0]
        q = profile.query
        row = profile.rows[0]
        m = row.metrics
        if (
            q.denominator != "population"
            or q.exposure
            or q.categories
            or q.agencies
            or q.exclude
            or not row.borough
            or q.districts
            or not m.get("population")
            or m.get("rate") is None
            or m.get("count") is None
            or f"{profile.id}.1.rate" in reply.study_references
        ):
            return
        name = title(row.borough, None, zh)
        scale = f"{q.scale:,}"
        dates = f"{q.start} – {q.end_inclusive}"
        year = profile.vintage.rsplit("_", 1)[-1]
        note = (
            f"{dates}，{name}共 {m['count']:,} 件 311 请求。"
            f"按 ACS {year} 估算人口折合每 {scale} 人 {m['rate']:.2f} 件。"
            if zh
            else f"{name} had {m['count']:,} requests ({dates}), or {m['rate']:.2f} per {scale} "
            f"residents using the ACS {year} population estimate."
        )
        reply.answer = note + " " + reply.answer
        reply.study_references.extend(
            f"{profile.id}.1.{key}" for key in ("count", "population", "rate")
        )
        x.checked_metrics += 3
    elif (
        not reply.profiles
        and len(tables) == 2
        and o.comparison
        and not o.comparison.overlap
        and o.metric in {None, "count", "change"}
    ):
        a, b = sorted(tables, key=lambda t: t.query.start)
        if (
            any(
                t.query.group_by
                or t.query.baseline
                or t.total is None
                or t.coverage != "complete"
                or t.query.closure
                for t in (a, b)
            )
            or a.edition != b.edition
            or window(a.query) != o.comparison.before
            or window(b.query) != o.comparison.after
            or a.query.model_dump(exclude={"start", "end_inclusive"})
            != b.query.model_dump(exclude={"start", "end_inclusive"})
            or a.query.exclude
            or a.query.districts
            or a.query.agencies
            or len(a.query.boroughs) > 1
            or all(t.id + ".total" in reply.references for t in (a, b))
        ):
            return
        place = (
            title(a.query.boroughs[0], None, zh)
            if a.query.boroughs
            else ("纽约全市" if zh else "NYC")
        )
        label = " / ".join(a.query.categories)
        level = " → ".join(
            f"{t.query.start} – {t.query.end_inclusive} ({t.total:,})" for t in (a, b)
        )
        delta = b.total - a.total
        pct = f" ({100 * delta / a.total:+.1f}%)" if a.total else ""
        reply.answer = (
            f"{place} {label} 311 请求量从前一期到后一期的变化为 {delta:+,} 件{pct}。{level}。"
            if zh
            else f"{place} {label} 311 requests changed by {delta:+,}{pct}. {level}."
        )
        reply.references = [f"{t.id}.total" for t in (a, b)]
        x.checked_metrics += 2
    else:
        return
    x.grounded = x.validated = True
    x.record("verified_measures_restored")


def linked_findings(reply: Reply, zh: bool) -> None:
    """Anchor a qualitative lag analysis with its observed zero-lag and peak cells."""
    if reply.housing or reply.rentals or reply.transit or reply.profiles or reply.study_references:
        return
    panels = [s for s in reply.studies if s.query.operation == "association"]
    if not panels or len(panels) > 2 or not reply.answer:
        return
    lines, refs = [], []
    for study in panels:
        q = study.query
        if (
            q.grain != "day"
            or len(study.series) != 1
            or len(q.categories) != 1
            or q.districts
            or q.exclude
            or q.agencies
            or len(q.boroughs) > 1
            or q.by_borough
            or min(q.lags) < 0
        ):
            return
        values = {
            r.lag: (i, r.metrics["pearson"])
            for i, r in enumerate(study.rows, 1)
            if r.lag is not None and r.metrics.get("pearson") is not None and r.metrics.get("n")
        }
        if 0 not in values or len(values) < 2:
            return
        same, level = values[0]
        lag = max((k for k in values if k > 0), key=lambda k: abs(values[k][1]))
        later, delayed = values[lag]
        label = title(q.boroughs[0], None, zh) if q.boroughs else "NYC"
        variables = {
            "SNOW": "降雪量",
            "SNWD": "积雪深度",
            "TAVG": "日均温",
            "TMAX": "最高温",
            "TMIN": "最低温",
            "PRCP": "降水量",
        }
        variable = variables[q.variable] if zh else q.variable
        scope = f"{label} · {q.start} – {q.end_inclusive} · {variable} × {q.categories[0]}"
        lines.append(
            f"{scope}，当天 Pearson r 为 {level:.2f}，{lag} 天后为 {delayed:.2f}。"
            if zh
            else f"{scope} had Pearson r = {level:.2f} on the same day and "
            f"{delayed:.2f} at a lag of {lag} day{'s' if lag > 1 else ''}."
        )
        refs.extend([f"{study.id}.{same}.pearson", f"{study.id}.{later}.pearson"])
    reply.answer += "\n\n" + "\n".join(lines)
    reply.study_references.extend(refs)
    reply.execution.checked_metrics += len(refs)
    reply.execution.grounded = True
    reply.execution.record("verified_measures_restored", kind="lag_comparison")


def interpret(reply: Reply, o: Objective, message: str, zh: bool) -> None:
    if reply.status not in {"partial", "success"}:
        return
    # A comparison's commercial outcome cannot be summarized by the planner.
    # Only the local card has the authorized data to make this recommendation.
    local = [
        t
        for t in reply.transit
        if t.comparison and t.comparison.criteria.rent and t.comparison.rows
    ]
    if local and not (
        reply.evidence
        or reply.housing
        or reply.studies
        or reply.profiles
        or reply.rentals
        or any(t.query.operation != "compare" for t in reply.transit)
    ):
        reply.answer = (
            "已按班表和本地挂牌月租筛选。先看符合硬性条件的地点，再核对三次出发中最长的一程。区域租金中位数不能保证有房可租。"
            if zh
            else (
                "I compared scheduled trips and local asking rents. Start "
                "with the matches below and check the slowest of the three "
                "departures. Area medians do not guarantee availability."
            )
        )
        if len(local) == 1 and (note := local_recommendation(local[0].comparison, zh)):
            reply.answer = note
        reply.hide_study_charts = False
        reply.follow_up = None
    tables = [t for t in reply.evidence if t.query]
    recover_measures(reply, tables, o, zh)
    linked_findings(reply, zh)
    if (
        len(reply.housing) == 1
        and reply.housing[0].query.context_metric
        and reply.execution.removed_claims
        and not reply.rentals
        and not reply.transit
    ):
        result = reply.housing[0]
        for i, row in enumerate(result.rows, 1):
            rid = f"{result.id}.{i}"
            if (
                row.district is None
                and row.metrics.get("pearson") is not None
                and row.metrics.get("n")
                and rid + ".pearson" not in reply.study_references
                and any(r.endswith(".residual") for r in reply.study_references)
            ):
                r = row.metrics["pearson"]
                n = int(row.metrics["n"])
                note = (
                    f"按 {n} 个近似配对地区计算，ACS 比例与每百栋违规率的相关系数为 {r:.2f}。"
                    if zh
                    else f"Across {n} approximate district matches, the ACS share and "
                    f"violations per 100 active HPD buildings have Pearson r = {r:.2f}."
                )
                reply.answer = note + " " + reply.answer
                reply.study_references.extend([rid + ".n", rid + ".pearson"])
                reply.execution.checked_metrics += 2
                break
    if (
        len(tables) == 1
        and o.metric in SERIES
        and not (
            reply.studies
            or reply.profiles
            or reply.housing
            or reply.transit
            or reply.rentals
            or reply.calculations
            or reply.execution.unanswered
            or investigate_further(message)
            or re.search(
                r"为什么|原因|研究|why|hypothesis|research|relative|相对|涨幅|百分比变化",
                message,
                re.I,
            )
        )
    ):
        t = tables[0]
        if (summary := trend(t, o.metric, zh)) and any(
            v.source == t.id and v.metric == o.metric for v in reply.views
        ):
            reply.answer = summary
            reply.references = [f"{t.id}.{i}.{o.metric}" for i in range(1, len(t.rows) + 1)] + [
                f"{t.id}.{i}.{o.metric}_delta" for i in range(2, len(t.rows) + 1)
            ]
    if len(tables) == 1 and not (
        reply.studies
        or reply.profiles
        or reply.housing
        or reply.rentals
        or reply.transit
        or reply.calculations
        or reply.execution.unanswered
    ):
        t = tables[0]
        summary, refs = regional(t, zh)
        if summary and not re.search(
            r"占比|份额|贡献|排名|为什么|原因|share|rank|contribut|why|explain", message, re.I
        ):
            reply.answer = summary
            reply.references = refs
            if not reply.hide_study_charts and reply.visuals is None:
                reply.visuals = [t.id]
    if (
        reply.status == "partial"
        and reply.execution.removed_claims
        and investigate_further(message)
        and o.metric in {None, "count"}
        and not (reply.housing or reply.transit or reply.rentals or reply.profiles)
    ):
        summary, refs = concentration(tables, zh)
        if summary:
            reply.answer, reply.references = summary, refs
            if reply.studies:
                reply.answer += (
                    " 气象观测另列在证据中，天气的作用仍待验证。"
                    if zh
                    else " Weather observations are available below. Their role remains unresolved."
                )
    if (
        reply.execution.fallback
        and o.metric in {None, "count"}
        and not (reply.studies or reply.housing or reply.transit or reply.rentals or reply.profiles)
    ):
        summary, refs = matched_groups(tables, zh)
        if summary:
            reply.answer, reply.references = summary, refs
            reply.execution.explanation_source = "renderer"
            reply.execution.grounded = True
            reply.execution.validated = True
            reply.execution.checked_metrics += len(refs)
            if not reply.hide_study_charts and not re.search(
                "仅文字|只要文字|text only", message, re.I
            ):
                reply.visuals = [t.id for t in tables]
    if reply.execution.fallback and reply.status == "partial" and o.metric in {None, "count"}:
        panel_leaders(reply, tables, zh, partial=True)
    elif (
        reply.status == "success"
        and o.metric in {None, "rank", "count"}
        and not reply.calculations
        and not reply.execution.unanswered
        and re.search(
            r"排名第[一1]|居首|领先|最多|highest|led\b|leads?\b|which .{0,18}higher", message, re.I
        )
        and not re.search(
            r"原因|为什么|检验|关联|每千|占比|率|增幅|涨幅|增量|差距|最低|最少|建议|解释|调查|"
            r"\b(?:why|explain|cause|rate|per|share|increase|growth|gap|lowest|fewest|test|investigate)\b",
            message,
            re.I,
        )
    ):
        panel_leaders(reply, tables, zh, partial=False)
    signatures = {}
    for study in reply.studies:
        for series in study.series:
            key = (
                study.query.variable,
                tuple(study.query.districts),
                tuple(study.query.boroughs),
                series.label.split(" · ")[0] if len(study.series) > 1 else None,
            )
            signature = (
                series.method,
                tuple(sorted(m.id for m in series.members)),
                any(p.derived for p in series.points),
            )
            if signatures.setdefault(key, signature) != signature:
                warning = (
                    "两期气象站或估算方法不同，差异可能来自采样变化，不能直接解释为天气变化。"
                    if zh
                    else (
                        "Stations or estimation methods differ. Sampling changes "
                        "may affect the apparent weather difference."
                    )
                )
                reply.answer = warning + "\n\n" + reply.answer
                return
