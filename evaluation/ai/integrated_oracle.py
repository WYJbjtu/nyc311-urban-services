"""Independent period populations via the reviewer's SQL; never used for application answers."""

from collections import defaultdict

from sqlalchemy import Connection

from backend.app.ai.semantic import Query, Table
from evaluation.ai.product_oracle import DISTRICTS, expected


def matrix(c: Connection, q: Query) -> dict:
    records = expected(c, q)
    assert len(records) <= 4096 and "2025-01-01" <= q.start <= q.end_inclusive <= "2025-10-31"
    result = defaultdict(dict)
    for *key, n in records:
        if "district" in q.group_by:
            j = q.group_by.index("district")
            if key[j] not in DISTRICTS:
                continue
            key[j] = DISTRICTS[key[j]]
        result[tuple(key[:-1])][key[-1]] = n
    return result


def paired(c: Connection, t: Table) -> int:
    q = t.query
    assert t.coverage == "complete" and q and q.baseline
    before = matrix(c, q.model_copy(update=q.baseline.model_dump()))
    after = matrix(c, q)
    for groups, total in [(after, t.total), (before, t.before_total)]:
        assert total == sum(
            n
            for group in groups.values()
            for label, n in group.items()
            if not q.all_categories_base or label in q.categories
        )
    cut = truncated = False
    seen = 0
    for prefix in sorted(set(before).union(after)):
        left, right = before[prefix], after[prefix]
        a, b = sum(left.values()), sum(right.values())
        truth = {}
        for label in set(left).union(right):
            if q.all_categories_base and label not in q.categories:
                continue
            x, y = left.get(label, 0), right.get(label, 0)
            d = y - x
            old = 1 + sum(n > x for n in left.values()) if x else None
            new = 1 + sum(n > y for n in right.values()) if y else None
            if q.leaders and min(n for n in (old, new) if n is not None) > q.leaders:
                truncated = True
                continue
            movement = old - new if old and new else None
            shift = round(100 * (y / b - x / a), 2) if a and b else None
            order = {
                "increase": d,
                "decline": -d,
                "count": y,
                "rank_shift": abs(movement) if movement is not None else -1,
                "share_shift": abs(shift) if shift is not None else -1,
            }.get(q.order, abs(d))
            truth[label] = (
                -order,
                -y,
                label,
                dict(
                    before=x,
                    count=y,
                    before_rank=old,
                    rank=new,
                    rank_delta=movement,
                    before_base=a,
                    base=b,
                    share_delta=shift,
                    net=b - a,
                    delta=d,
                    before_share=round(100 * x / a, 2) if a else None,
                    share=round(100 * y / b, 2) if b else None,
                    change=round(100 * d / x, 2) if x else None,
                    ratio=round(y / x, 3) if x else None,
                    contribution=round(100 * d / (b - a), 2) if a != b else None,
                ),
            )
        ordered = sorted(truth.values())
        if q.top and q.top < len(ordered):
            truncated = True
            cut |= ordered[q.top - 1][0] == ordered[q.top][0]
        for _, _, label, fields in ordered[: q.top]:
            r = t.rows[seen]
            seen += 1
            assert r.labels == [*prefix, label]
            assert r.model_dump(include=set(fields)) == fields
    assert (len(t.rows), t.truncated, t.ties_cut) == (seen, truncated, cut)
    return seen
