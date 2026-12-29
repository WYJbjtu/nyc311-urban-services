"""Always display verified geography, even if a generated sentence fails fact checking."""

import re

from backend.app.ai.decisions import Reply
from backend.app.ai.geography import ALIASES, PublicArea
from backend.app.ai.places import find_places
from backend.app.ai.semantic import Table


def title(borough: str, district: int | None, zh: bool) -> str:
    label = next(s for s in ALIASES[borough] if not s.isascii()) if zh else borough.title()
    if district:
        n = district % 100
        digit = " 一二三四五六七八九"
        ordinal = (("十" if n >= 10 else "") + digit[n % 10]).strip()
        label += f"第{ordinal}社区区" if zh else f" Community District {n}"
    return label


def selected_shares(tables: list[Table], zh: bool) -> str:
    """Compare combined label sets, not sums of rounded category percentages."""
    groups = {}
    for t in tables:
        q = t.query
        if (
            not q
            or q.baseline
            or t.coverage != "complete"
            or not q.all_categories_base
            or q.group_by != ["category"]
            or len(q.boroughs) != 1
            or len(q.districts) > 1
            or not t.rows
            or t.total is None
            or not (base := t.rows[0].base)
        ):
            continue
        key = (
            q.start,
            q.end_inclusive,
            tuple(sorted(q.categories)),
            tuple(sorted(q.exclude)),
            tuple(sorted(q.agencies)),
        )
        label = title(q.boroughs[0], q.districts[0] if q.districts else None, zh)
        groups.setdefault(key, {})[label] = (
            f"{label}: {t.total:,}/{base:,} ({100 * t.total / base:.2f}%)"
        )
    for (start, end, categories, _, _), items in groups.items():
        if len(items) > 1:
            name = (
                " + ".join(categories)
                if len(categories) < 3
                else (
                    f"所选 {len(categories)} 类合计"
                    if zh
                    else f"{len(categories)} selected categories"
                )
            )
            return (
                f"{start} – {end} · {name}"
                + (" / 各地同口径全部类别：" if zh else " / all categories in each area: ")
                + "; ".join(items.values())
                + "\n\n"
            )
    return ""


def explain(reply: Reply, places: list[PublicArea], zh: bool) -> None:
    if not places or not (
        reply.evidence or reply.studies or reply.profiles or reply.housing or reply.rentals
    ):
        return
    labels = [f"{p.name} → {title(p.borough, p.district, zh)}" for p in places]
    # Only direct associations get a site name in comparison headings. The
    # district stays visible; never label a neighboring board as the site.
    for table in reply.evidence:
        if table.query and len(table.query.districts) == 1:
            matches = [p.name for p in places if table.query.districts == [p.district]]
            if len(matches) == 1:
                reply.place_names[table.id] = matches[0]
    # Correct an ordinal only when it is the verified composite code. Never
    # rewrite a count, an actual district number or an explicit code annotation.
    for p in places:
        if code := p.district:
            reply.answer = re.sub(
                rf"第\s*{code}\s*(?:社区|报告|上报|辖)?区", f"第{code % 100}社区区", reply.answer
            )
            reply.answer = re.sub(
                rf"\b(?:Community District|District|CD)\s*#?{code}\b",
                f"Community District {code % 100}",
                reply.answer,
                flags=re.I,
            )
    note = (
        "按上报辖区汇总，范围大于地标周边，不是半径统计。"
        if zh
        else "Reported areas are broader than the immediate surroundings, not a radius."
    )
    if not reply.evidence and not any(s.query.linked for s in reply.studies):
        note = ""  # A weather-only study does not select reported requests.
    if any(not p.district for p in places):
        note = (
            "特殊区域或跨区地标不强行归入常规社区区。邻区或行政区只作背景，非地标半径。"
            if zh
            else "No regular district assigned to a special or multi-area point. "
            "Nearby districts or boroughs give context, not a radius."
        )
    if reply.rentals:
        note += (
            " 租金按供应商的区名或 ZIP 区域分别比较；参考点、统计街区、ZCTA 与邮政 ZIP 边界不等同。"
            if zh
            else " Market comparisons use separate provider areas. Public anchors, "
            "statistical neighborhoods, ZCTAs and postal ZIPs are not interchangeable."
        )
    if reply.housing:
        note += (
            " HPD 使用楼栋名录中的社区区，非地标半径或 311 上报范围。"
            if zh
            else " HPD uses inventory boards, not a landmark radius or 311 reporting areas."
        )
    if any(p.query.districts for p in reply.profiles):
        note += (
            " 住房等背景采用近似统计区（CDTA）；中位数仅对应行政区。"
            if zh
            else " ACS uses approximate CDTAs; medians refer only to boroughs."
        )
    # The first screen is the recommendation. Keep a compact identity if the
    # model omitted the place, and put all technical scope and bases in details.
    if (
        reply.execution.fallback
        and reply.evidence
        and not (reply.studies or reply.profiles or reply.housing or reply.rentals)
    ):
        reply.details = reply.answer
        reply.answer = (
            "这次只查到了区域汇总，还没完成解读。可以展开数据，或选一个最在意的问题继续比较。"
            if zh
            else "I retrieved area totals but couldn't finish the comparison. "
            "Open the data or ask about your top priority."
        )
    if len(places) == 1:
        place = places[0]
        if place.name.casefold() not in reply.answer.casefold() and not any(
            p.name == place.name for p in find_places(reply.answer)
        ):
            reply.answer += "\n\n" + ("地点：" if zh else "Place: ") + place.name
    scopes = []
    for p, label in zip(places, labels, strict=True):
        if p.district:
            label += f" ({p.district})"
        if p.nearby:
            label += (" · 可分别参照：" if zh else " · Separate contexts: ") + ", ".join(
                title(p.borough, d, zh) for d in p.nearby
            )
        scopes.append(label)
        if p.kind != "point" or "DCP" in p.note:
            scopes.append(p.note)
    reply.details = "\n\n".join(
        s.strip()
        for s in ["\n".join(scopes), note, selected_shares(reply.evidence, zh), reply.details]
        if s.strip()
    )
