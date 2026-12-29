"""Align complete period populations BEFORE ranking or presentation cuts."""

from collections import defaultdict

from backend.app.ai.catalog import CATEGORIES, HPD_CONCEPTS
from backend.app.ai.semantic import MAX_ROWS, InvalidAction, Query, Row, Table, difference
from backend.app.db.edition import research


def ranks(counts: dict[str, int]) -> dict[int, int]:
    # Competition rank. A group absent from a complete cohort has no rank.
    result = {}
    for position, n in enumerate(sorted(counts.values(), reverse=True), 1):
        result.setdefault(n, position)
    return result


def score(r: Row, order: str | None) -> float:
    if order == "count":
        return r.count
    if order == "increase":
        return r.delta
    if order == "decline":
        return -r.delta
    if order in {"rank_shift", "share_shift"}:
        shift = r.rank_delta if order == "rank_shift" else r.share_delta
        return abs(shift) if shift is not None else -1
    return abs(r.delta)


def canonical_labels(q: Query) -> dict[str, str]:
    if not research() or "category" not in q.group_by:
        return {}
    groups = defaultdict(set)
    for label in CATEGORIES:
        if label.casefold() in HPD_CONCEPTS:
            groups[label.casefold()].add(label)
    aliases = {}
    for variants in groups.values():
        if len(variants) < 2 or any(
            variants.intersection(v) and not variants.issubset(v) for v in (q.categories, q.exclude)
        ):
            continue
        name = min(variants)
        aliases.update({v: name for v in variants if v != name})
    return aliases


def folds_case(q: Query) -> bool:
    return bool(canonical_labels(q))


def recoded(q: Query, rows: list[Row]) -> list[Row]:
    """Combine case-only recoding before ranks and cuts, never across other dimensions."""
    if not folds_case(q):
        return rows
    axis = q.group_by.index("category")
    labels = canonical_labels(q)
    totals = defaultdict(int)
    seen = set()
    for row in rows:
        key = tuple(row.labels)
        if key in seen:
            raise InvalidAction("Duplicate raw component in a paired query")
        seen.add(key)
        canonical = labels.get(key[axis], key[axis])
        totals[(*key[:axis], canonical, *key[axis + 1 :])] += row.count
    return [Row(labels=list(key), count=n) for key, n in totals.items()]


def decompose(table: Table, earlier: list[Row], later: list[Row]) -> None:
    """Signed component contributions can offset, exceed 100%, or be undefined."""
    q = table.query
    earlier, later = recoded(q, earlier), recoded(q, later)
    groups = defaultdict(lambda: ({}, {}))
    for side, rows in enumerate([earlier, later]):
        for r in rows:
            bucket = groups[tuple(r.labels[:-1])][side]
            category = r.labels[-1]
            if category in bucket:
                raise InvalidAction("Ambiguous group labels; choose different dimensions")
            bucket[category] = r.count

    # A category projection must not shrink the ranking population or either base.
    def selected(label: str) -> bool:
        return not q.all_categories_base or label in q.categories

    table.before_total = sum(r.count for r in earlier if selected(r.labels[-1]))
    table.total = sum(r.count for r in later if selected(r.labels[-1]))
    for prefix, (a, b) in sorted(groups.items()):
        left, right = sum(a.values()), sum(b.values())
        net = right - left
        old, new = ranks(a), ranks(b)
        aligned = []
        for label in a.keys() | b.keys():
            if not selected(label):
                continue
            x, y = a.get(label, 0), b.get(label, 0)
            r = Row(
                labels=[*prefix, label],
                before=x,
                count=y,
                before_base=left,
                base=right,
                before_rank=old.get(x),
                rank=new.get(y),
                net=net,
            )
            # First restrict to leaders in EITHER period, retaining entrants,
            # exits and ties. Movement magnitude alone favors obscure groups.
            if q.leaders and not any(k and k <= q.leaders for k in (r.rank, r.before_rank)):
                table.truncated = True
                continue
            difference(r, x, y)
            if net:
                r.contribution = round(100 * (y - x) / net, 2)
            if left:
                r.before_share = round(100 * x / left, 2)
            if right:
                r.share = round(100 * y / right, 2)
            if left and right:
                r.share_delta = round(100 * (y / right - x / left), 2)
            if r.before_rank and r.rank:
                r.rank_delta = r.before_rank - r.rank
            aligned.append(r)
        aligned.sort(key=lambda r: (-score(r, q.order), -r.count, r.labels))
        if q.top and len(aligned) > q.top:
            table.truncated = True
            table.ties_cut |= score(aligned[q.top - 1], q.order) == score(aligned[q.top], q.order)
        table.rows.extend(aligned[: q.top])
        if len(table.rows) > MAX_ROWS:
            raise InvalidAction(
                "Over 120 aligned rows. Apply top, narrow filters or group more coarsely."
            )
