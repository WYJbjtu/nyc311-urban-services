"""Bind factual itinerary comparisons to a single schedule, not to a route label alone."""

import re
from typing import TYPE_CHECKING

from backend.app.ai.semantic import InvalidAction

if TYPE_CHECKING:
    from backend.app.ai.transit_tools import TransitResult


# Grouping rather than sorting row numbers preserves ties and the original card order.
METRICS = {
    "minutes": ("Fastest", "总用时最短"),
    "walk_min": ("Least walking", "步行最少"),
    "wait_min": ("Shortest wait", "等车最短"),
    "transfers": ("Fewest transfers", "换乘最少"),
    "ride_min": ("Shortest ride", "乘车时间最短"),
}


def low_to_high(t: "TransitResult") -> dict[str, list[list[int]]]:
    order = {}
    for key in METRICS:
        grouped: dict[float, list[int]] = {}
        for n, row in enumerate(t.rows, 1):
            value = row.metrics.get(key)
            if value is None:
                break  # incomplete measurements don't establish a winner
            grouped.setdefault(value, []).append(n)
        else:
            if grouped:
                order[key] = [grouped[v] for v in sorted(grouped)]
    return order


class JourneyConflict(InvalidAction):
    def __init__(self, result: "TransitResult") -> None:
        super().__init__(
            "Check journey option, metric and direction against low_to_high. Tied rows are equal."
        )
        self.result = result

    def correction(self, zh: bool) -> tuple[str, list[str]]:
        return conditional_choices(self.result, zh)


def itinerary(t: "TransitResult", zh: bool, *, compare: bool = True) -> tuple[str, list[str]]:
    """Summarize one checked itinerary and at most one distinct tradeoff.

    The scanner already ranks rows by the selected preference. Keep its ordering,
    bind all figures to that row, and use a final walk only if it is a real leg.
    """
    keys = ("minutes", "transfers", "walk_min")
    eligible = [
        (i, r)
        for i, r in enumerate(t.rows, 1)
        if r.legs and all(r.metrics.get(key) is not None for key in keys)
    ]
    if not eligible:
        return "", []
    n, first = eligible[0]
    references = [f"{t.id}.{n}.{k}" for k in keys]
    legs = first.legs
    path = " → ".join(first.routes) or ("步行" if zh else "Walk")
    origin, destination = legs[0].from_name, legs[-1].to_name
    duration, count, walk = (first.metrics[k] for k in keys)
    transfer = "transfer" if count == 1 else "transfers"
    if zh:
        text = (
            f"按班表，{t.query.time} 从 {origin} 出发，{path} 到 {destination} "
            f"约 {duration:.0f} 分钟，换乘 {count:g} 次，合计步行约 {walk:.0f} 分钟。"
        )
    else:
        text = (
            f"Leaving {origin} at {t.query.time}, {path} to {destination} takes about "
            f"{duration:.0f} minutes on the timetable, with {count:g} {transfer} and "
            f"about {walk:.0f} minutes of walking."
        )
    last = legs[-1]
    if len(legs) > 1 and last.mode == "walk" and last.minutes >= 1:
        text += (
            f"最后从 {last.from_name} 步行约 {last.minutes:.0f} 分钟。"
            if zh
            else f" The last walk from {last.from_name} takes about {last.minutes:.0f} minutes."
        )
    if compare:
        for i, row in eligible[1:]:
            other = row.metrics
            if not row.routes or row.routes == first.routes:
                continue
            if other["transfers"] < count:
                priority = "想少换乘" if zh else "For fewer transfers"
            elif round(other["walk_min"]) < round(walk):
                priority = "想少走路" if zh else "For less walking"
            else:
                continue
            path = " → ".join(row.routes)
            duration, count, walk = (other[k] for k in keys)
            transfer = "transfer" if count == 1 else "transfers"
            text += (
                f"{priority}可选 {path}，约 {duration:.0f} 分钟，"
                f"换乘 {count:g} 次，步行约 {walk:.0f} 分钟。"
                if zh
                else f" {priority}, {path} takes about {duration:.0f} minutes "
                f"with {count:g} {transfer} and about {walk:.0f} minutes of walking."
            )
            references.extend(f"{t.id}.{i}.{k}" for k in keys)
            break
    return text, references


def conditional_choices(t: "TransitResult", zh: bool) -> tuple[str, list[str]]:
    """Replace a broken rationale with conditional choices, never a reversed preference."""
    if t.rows and t.rows[0].legs:
        return itinerary(t, zh)
    # Historical aggregate receipts can lack per-leg identities. In that case
    # only numbered metric rankings are reproducible.
    labels = []
    for n, row in enumerate(t.rows, 1):
        labels.append(f"#{n} {' → '.join(row.routes)}".rstrip())
    lines, refs = [], []
    for key, groups in low_to_high(t).items():
        unit = (" 次" if zh else "") if key == "transfers" else (" 分钟" if zh else " min")
        values = []
        for group in groups:
            ids = " / ".join(f"#{n}" for n in group)
            value = t.rows[group[0] - 1].metrics[key]
            values.append(f"{ids} ({value:g}{unit})")
            refs.extend(f"{t.id}.{n}.{key}" for n in group)
        lines.append(f"{METRICS[key][zh]}: {' < '.join(values)}")
    if not lines:
        return "", []
    guide = (
        "按你的优先项，选该行最左侧的方案："
        if zh
        else "Choose the leftmost option for your priority:"
    )
    scheduled = "计划行程" if zh else "Scheduled"
    heading = " · ".join([scheduled, t.query.time, *labels])
    return "\n".join([heading, guide, *lines]), refs


# A small vocabulary for explicit comparisons only. A subjective choice needs no proof.
OPTION = re.compile(
    r"\b(?:option|itinerary|trip)\s*#?([1-9])\b(?!\s*(?:min|transfer))"
    r"|\b(first|second|third) (?:option|route|trip|itinerary)\b"
    r"|第([一二三1-9])(?:个|条|种|套|方案)|方案\s*([一二三1-9])(?!\d)",
    re.I,
)
CHAIN = re.compile(r"(?<![a-z0-9])[a-z0-9]+(?:\s*(?:→|->|转)\s*[a-z0-9]+)+", re.I)
SLOT = re.compile(r"\[(T\d{1,8})\.([1-9]\d{0,7})\.(\w+)\]")
NOUN = {
    "walk_min": r"walk(?:ing)?|步行|走路",
    "wait_min": r"wait(?:ing)?|等车|等待|候车",
    "transfers": r"transfers?|changes?|换乘",
    "ride_min": r"ride|乘车",
    "minutes": r"total time|duration|总耗时|总用时",
}
METRIC = "(?:" + "|".join(NOUN.values()) + r")(?:\s*time|时间|次数)?"
LOW = r"less|least|few(?:er|est)|short(?:er|est)|fast(?:er|est)|[最更较]?[少短快]"
HIGH = r"more|most|long(?:er|est)|slow(?:er|est)|[最更较]?[多长慢久]"
DIRECTION = f"(?:{LOW}|{HIGH}|same|equal|相同|一样|持平)"
CLAIM = re.compile(
    rf"({DIRECTION})\s+({METRIC})|({METRIC})\s*(?:is |are |the |is the |都|比)?({DIRECTION})"
    r"|\b(fastest|slowest|faster|slower)\b|([更最较][快慢])",
    re.I,
)


def metric(noun: str) -> str:
    return next((k for k, p in NOUN.items() if re.match(p, noun, re.I)), "minutes")


def check(sentence: str, t: "TransitResult") -> None:
    """Only compare alternatives from the same query. Slots always use original row IDs."""
    if len(t.rows) < 2:
        return
    order = low_to_high(t)
    subject = None
    for part in re.split(r"[,，;；]|\b(?:but|while|whereas)\b|但|而", sentence):
        mentions = []
        ambiguous = False
        for m in OPTION.finditer(part):
            label = next(g.lower() for g in m.groups() if g)
            ordinal = {"first": 1, "second": 2, "third": 3, "一": 1, "二": 2, "三": 3}
            n = int(label) if label.isdigit() else ordinal[label]
            if n > len(t.rows):
                raise JourneyConflict(t)
            mentions.append((m.start(), n))
        ordinals = mentions[:]
        for m in CHAIN.finditer(part):
            chain = re.split(r"\s*(?:→|->|转)\s*", m[0].upper())
            matches = [i for i, r in enumerate(t.rows, 1) if r.routes == chain]
            if len(matches) == 1:
                for start, n in ordinals:
                    option = OPTION.match(part, start)
                    gap = (
                        part[option.end() : m.start()]
                        if start < m.start()
                        else part[m.end() : start]
                    )
                    # Adjacent labels identify one candidate, not a pair to compare.
                    if not re.search(r"\w", gap) and n != matches[0]:
                        raise JourneyConflict(t)
                mentions.append((m.start(), matches[0]))
            elif len(matches) > 1:
                ambiguous = True
        named = list(dict.fromkeys(n for _, n in sorted(mentions)))
        slots = []
        for slot in SLOT.finditer(part):
            if slot[1] != t.id:
                continue
            slots.append(int(slot[2]))
            role = re.search(rf"({METRIC})\s*(?:is|为|约|[:：])?\s*$", part[: slot.start()], re.I)
            role = role or re.match(
                rf"\s*(?:min(?:utes?)? (?:of )?|分钟|次)?({METRIC})", part[slot.end() :], re.I
            )
            if role and metric(role[1]) != slot[3]:
                raise JourneyConflict(t)
        targets = named or list(dict.fromkeys(slots))
        if not named and CLAIM.search(part):
            # Slots become bare numbers on display; they cannot anchor a pronoun
            # when the preceding sentence is dropped or replaced during review.
            if (ambiguous and not slots) or (
                subject is None and re.match(r"\s*(?:it\b|this option|它|这条|该方案)", part, re.I)
            ):
                raise JourneyConflict(t)
        if targets:
            subject = targets[0]
        if subject is None:
            continue
        if len(named) == 1 and len(set(slots)) == 1 and slots[0] != subject:
            raise JourneyConflict(t)
        words = SLOT.sub(
            lambda m: (
                m[3].removesuffix("_min").replace("minutes", "duration") if m[1] == t.id else ""
            ),
            CHAIN.sub("", OPTION.sub("", part)),
        )
        for match in CLAIM.finditer(words):
            noun = match[2] or match[3] or ""
            key = metric(noun)
            direction = (match[1] or match[4] or match[5] or match[6]).lower()
            sign = -1 if re.fullmatch(LOW, direction) else 1 if re.fullmatch(HIGH, direction) else 0
            ranks = {n: i for i, group in enumerate(order.get(key, [])) for n in group}
            if subject not in ranks:
                raise JourneyConflict(t)
            extreme = direction.endswith("est") or direction.startswith("最") or direction == "most"
            if len(targets) == 2 and not extreme and targets[1] in ranks:
                diff = ranks[subject] - ranks[targets[1]]
                valid = diff * sign > 0 if sign else diff == 0
            elif sign:
                # Unqualified comparisons allow co-leaders, not a strict win in an all-tie.
                best = order[key][0 if sign < 0 else -1]
                valid = subject in best and (extreme or len(order[key]) > 1)
            else:
                valid = len(order[key]) == 1
            if not valid:
                raise JourneyConflict(t)
