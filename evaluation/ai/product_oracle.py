"""Independent read-only arithmetic check. Never used in prompts or product code."""

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import Connection

from backend.app.ai.semantic import Query, Table
from evaluation.ai.oracle import VERSION

DIMENSIONS = {
    "borough": "r.administrative_area",
    "category": "k.category_label",
    "agency": "r.agency_code",
    "weekday": "(ARRAY['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'])"
    "[1+extract(dow FROM r.created_at)::int]",
    "day": "r.created_at::date::text",
    "month": "to_char(r.created_at,'YYYY-MM-01')",
    "quarter": "date_trunc('quarter',r.created_at)::date::text",
    "week": "(r.created_at::date - (extract(isodow FROM r.created_at)::int - 1))::text",
    "district": "r.community_board",
}
DISTRICTS = {
    f"{n:02} {b}": str(i * 100 + n)
    for i, (b, size) in enumerate(
        zip(
            ["MANHATTAN", "BRONX", "BROOKLYN", "QUEENS", "STATEN ISLAND"],
            [12, 12, 18, 14, 3],
            strict=True,
        ),
        1,
    )
    for n in range(1, size + 1)
}


def expected(c: Connection, q: Query) -> list[tuple]:
    """Label join, direct source-date predicate, untruncated groups and independent median."""
    params = {"a": q.start, "b": q.end_inclusive}
    filters = ["r.created_at::date BETWEEN %(a)s::date AND %(b)s::date"]
    for field, key, values in [
        ("r.administrative_area", "areas", q.boroughs),
        ("r.agency_code", "codes", q.agencies),
        ("k.category_label", "labels", [] if q.all_categories_base else q.categories),
        ("k.category_label", "excluded", q.exclude),
        (
            "r.community_board",
            "boards",
            [label for label, code in DISTRICTS.items() if int(code) in q.districts],
        ),
    ]:
        if values:
            params[key] = values
            filters.append(f"{field} {'<> ALL' if key == 'excluded' else '= ANY'}(%({key})s)")
    cols = [DIMENSIONS[k] for k in q.group_by]
    group = ",".join(str(i + 1) for i in range(len(cols)))
    keys = ",".join(cols) + "," if cols else ""
    where = " AND ".join(filters)
    source = " FROM service_requests r JOIN categories k USING (category_id) WHERE " + where
    metrics = "count(*)"
    if q.closure:
        # Independent order statistic, rather than the engine's percentile_cont.
        metrics += ", count(CASE WHEN status='Closed' THEN 1 END), "
        metrics += (
            "array_agg(extract(epoch FROM closed_at-created_at) ORDER BY closed_at-created_at) "
            "FILTER (WHERE status='Closed' AND closed_at>=created_at)"
        )
    sql = f"SELECT {keys}{metrics}{source}" + (f" GROUP BY {group}" if group else "")
    # Keep all durations in PostgreSQL; no per-request values leave the DB.
    if q.closure:
        names = [f"d{i}" for i in range(len(cols))]
        quartiles = []
        for p in (1, 3):
            pos = f"((cardinality(sec)-1)*{p}/4.0)"
            quartiles.append(
                f"(sec[1+floor({pos})::int]*(1-mod({pos},1))"
                f"+sec[1+ceil({pos})::int]*mod({pos},1))/3600.0"
            )
        output = ",".join(
            [
                *names,
                "n",
                "closed",
                "coalesce(cardinality(sec),0)",
                "(sec[(cardinality(sec)+1)/2]+sec[(cardinality(sec)+2)/2])/7200.0",
                *quartiles,
            ]
        )
        schema = ",".join([*names, "n", "closed", "sec"])
        sql = f"WITH truth({schema}) AS ({sql}) SELECT {output} FROM truth"
    return [tuple(r) for r in c.exec_driver_sql(sql + " LIMIT 4097", params)]


def verify(c: Connection, table: Table) -> int:
    q = table.query
    assert q and table.edition == VERSION and table.dataset == "nyc-open-data:erm2-nwe9"
    coverage = (
        "complete"
        if "2025-01-01" <= q.start <= q.end_inclusive <= "2025-10-31"
        else "unavailable"
        if q.end_inclusive < "2024-12-31" or q.start > "2025-10-31"
        else "partial"
    )
    assert table.coverage == coverage
    if q.baseline:
        from evaluation.ai.integrated_oracle import paired

        return paired(c, table)
    records = expected(c, q)
    assert len(records) <= 4096
    length = len(q.group_by)
    groups = defaultdict(list)
    for row in records:
        labels = list(row[:length])
        if "district" in q.group_by:
            i = q.group_by.index("district")
            if labels[i] not in DISTRICTS:
                continue
            labels[i] = DISTRICTS[labels[i]]
        groups[tuple(labels[:-1])].append((labels, row[length:]))
    if coverage != "complete" and not any(r[length] for r in records):
        assert table.total is None and not table.rows
        return 0
    total = i = 0
    truncated = cut = False
    for prefix in sorted(groups):
        all_rows = groups[prefix]
        base = sum(s[0] for _, s in all_rows)
        chosen = [
            (key, s) for key, s in all_rows if not q.all_categories_base or key[-1] in q.categories
        ]
        total += sum(s[0] for _, s in chosen)
        grain = q.group_by[-1] if length else None
        temporal = grain in {"month", "day", "quarter", "week"}
        chosen.sort(key=lambda item: (0 if temporal else -item[1][0], item[0]))
        if grain == "weekday" and not q.top:
            import calendar

            chosen.sort(key=lambda item: list(calendar.day_name).index(item[0][-1]))
        if q.top and len(chosen) > q.top:
            truncated = True
            cut |= chosen[q.top - 1][1][0] == chosen[q.top][1][0]
        previous = None
        for key, values in chosen[: q.top]:
            r = table.rows[i]
            i += 1
            assert r.labels == key and values[0] == r.count
            if length:
                assert r.base == base and r.rank == 1 + sum(s[0] > values[0] for _, s in all_rows)
                assert r.share == round(100 * values[0] / base, 2)
            if q.closure:
                assert values[1:3] == (r.closed, r.eligible)
                assert r.hours == (round(float(values[3]), 2) if values[3] is not None else None)
                assert r.closed_percent == (round(100 * r.closed / r.count, 2) if r.count else None)
                if "p25" in r.model_fields_set:
                    for actual, truth in zip((r.p25, r.p75), values[4:], strict=True):
                        if truth is None:
                            assert actual is None
                        else:
                            assert abs(actual - float(truth)) <= 0.005001
            if (
                temporal
                and "daily" in r.model_fields_set
                and coverage == "complete"
                and "weekday" not in q.group_by
            ):
                start, end = date.fromisoformat(q.start), date.fromisoformat(q.end_inclusive)
                bucket = date.fromisoformat(key[-1])
                days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
                units = {
                    "day": lambda d: d,
                    "week": lambda d: d.isocalendar()[:2],
                    "month": lambda d: d.month,
                    "quarter": lambda d: (d.month - 1) // 3,
                }
                unit = units[grain]
                n = sum(unit(day) == unit(bucket) for day in days)
                assert r.days == n and r.daily == round(r.count / n, 2)
            if temporal and previous and coverage == "complete":
                days = (date.fromisoformat(key[-1]) - date.fromisoformat(previous[0])).days
                adjacent = {
                    "month": 28 <= days <= 31,
                    "quarter": 90 <= days <= 92,
                    "day": days == 1,
                    "week": days == 7,
                }[grain]
                if adjacent:
                    assert r.delta == r.count - previous[1]
                    assert r.change == round(100 * r.delta / previous[1], 2)
                    assert r.ratio == round(r.count / previous[1], 3)
                else:
                    assert r.delta is None
            previous = (key[-1] if length else "", r.count)
    assert (i, total, truncated, cut) == (
        len(table.rows),
        table.total,
        table.truncated,
        table.ties_cut,
    )
    return i


def verify_contrast(table: Table, index: dict[str, Table]) -> None:
    op = table.contrast
    before, after = [
        getattr(index[v.split(".")[0]].rows[int(v.split(".")[1]) - 1], op.metric)
        for v in (op.before, op.after)
    ]
    (r,) = table.rows
    assert (r.before, r.after, r.delta) == (before, after, round(after - before, 4))
    assert r.ratio == (round(after / before, 3) if before else None)
    assert r.change == (round(100 * (after - before) / before, 2) if before else None)
