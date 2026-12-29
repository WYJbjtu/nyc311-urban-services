"""Calendar anchors, not clock-relative guesses. All boundaries are inclusive."""

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from backend.app.ai.contracts import Dates
from backend.app.ai.geography import NUMBERS

MONTHS = {
    s.lower(): n
    for names in (calendar.month_name, calendar.month_abbr)
    for n, s in enumerate(names)
    if n
}
MONTHS["sept"] = 9
MONTH = r"\b(" + "|".join(MONTHS) + r")\b"
YEAR = re.compile(r"(?<!\d)(\d{4})(?!\d)")
ISO = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
ISO_MONTH = re.compile(r"(?<!\d)(\d{4})-(\d{2})(?!\d|-\d)")
ZH = re.compile(r"([一二三四五六七八九十\d]{1,2})月(?:\s*(\d{1,2})[日号]?)?")
EN = re.compile(MONTH + r"\.?(?:\s+(\d{1,2})(?:st|nd|rd|th)?\b)?")
RANGE = re.compile(r"\b(?:to|until|through)\b|[–—至到~]|(?<!\d)-|-(?!\d)")
RELATIVE = re.compile(
    r"\b(previous|prior|last|next) (?:calendar )?(month|week|day)\b|"
    r"([上下前后])(?:一?个)?(月|周)|([前后])一天"
)


@dataclass(frozen=True)
class Period:
    source: Literal["explicit", "relative", "inherited", "missing", "unanchored", "invalid"]
    dates: Dates | None = None


def interval(first: date, last: date) -> Dates:
    return Dates(start=first.isoformat(), end_inclusive=last.isoformat())


def relative(match: re.Match, anchor: Dates | None) -> Period:
    if not anchor:
        return Period("unanchored")
    start, end = date.fromisoformat(anchor.start), date.fromisoformat(anchor.end_inclusive)
    direction = 1 if (match[1] or match[3] or match[5]) in {"next", "下", "后"} else -1
    unit = match[2] or match[4]
    if unit in {"month", "月"}:
        if (start.year, start.month) != (end.year, end.month):
            return Period("unanchored")
        y, m = divmod(start.year * 12 + start.month - 1 + direction, 12)
        first, last = date(y, m + 1, 1), date(y, m + 1, calendar.monthrange(y, m + 1)[1])
    elif unit in {"week", "周"}:
        if start.isocalendar()[:2] != end.isocalendar()[:2]:
            return Period("unanchored")
        first = start + timedelta(days=direction * 7 - start.weekday())
        last = first + timedelta(days=6)
    else:
        first = last = (start if direction < 0 else end) + timedelta(days=direction)
    return Period("relative", interval(first, last))


def parse(text: str, anchor: Dates | None) -> Period:
    text = text.lower()
    if re.search(
        r"\b(?:since|before|after|up to|as of|year to date|so far|this (?:month|week)|"
        r"first half|second half|weekends?|weekdays?)\b|"
        r"以来|之前|之后|上旬|中旬|下旬|上半月|下半月|周末",
        text,
    ):
        return Period("unanchored")
    # Normalize day-first English dates without inventing a year.
    text = re.sub(
        r"(^|\b(?:from|on|to|between|and|through|for)\s+)(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?"
        + MONTH,
        r"\1\3 \2",
        text,
    )
    if re.search(r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?" + MONTH, text):
        return Period("invalid")
    text = ISO_MONTH.sub(lambda m: f"{m[1]}年{m[2]}月", text)
    iso = ISO.findall(text)
    years = [int(y) for y in YEAR.findall(text)]
    en, zh = list(EN.finditer(text)), list(ZH.finditer(text))
    rel = list(RELATIVE.finditer(text))
    between = "between" in text and " and " in text
    if rel:
        if len(rel) != 1 or years or en or zh:
            return Period("invalid")
        return relative(rel[0], anchor)
    if iso:
        if en or zh or len(iso) != len(years) or len(iso) > 2:
            return Period("invalid")
        if len(iso) == 2 and not (
            between or RANGE.search(text.split(iso[0], 1)[1].split(iso[1], 1)[0])
        ):
            return Period("invalid")
        if len(iso) == 1 and re.search(
            r"(?:through|until|\bto\b|\band\b|[至到–—-])\s*\d", ISO.sub("", text)
        ):
            return Period("invalid")
        return Period("explicit", interval(date.fromisoformat(iso[0]), date.fromisoformat(iso[-1])))
    if not (en or zh):
        if years or re.search(
            r"\b(?:today|yesterday|tomorrow|past|last|next|previous|this year|quarter|q[1-4]|"
            r"\d{1,2}(?:st|nd|rd|th))\b|今天|昨天|去年|本月|本周|上年|季度|最近|\d+/\d+|\d+日",
            text,
        ):
            return Period("unanchored")
        return Period("inherited", anchor) if anchor else Period("missing")
    if not years and not anchor:
        return Period("unanchored")
    if not years and anchor.start[:4] != anchor.end_inclusive[:4]:
        return Period("unanchored")
    matches = en or zh
    if (en and zh) or len(matches) > 2 or len(years) > len(matches):
        return Period("invalid")
    # A parenthetical range can qualify a named month, but only the same month.
    if (
        len(matches) == 2
        and en
        and MONTHS[en[0][1]] == MONTHS[en[1][1]]
        and not en[0][2]
        and en[1][2]
        and "(" in text[en[0].end() : en[1].start()]
    ):
        matches = [en[1]]
    if len(matches) == 2 and not (
        between or RANGE.search(text[matches[0].end() : matches[1].start()])
    ):
        return Period("invalid")
    if not years:
        years = [int(anchor.start[:4])]
    months = [MONTHS[m[1]] if en else NUMBERS.get(m[1], m[1]) for m in matches]
    first, last = int(months[0]), int(months[-1])
    day = int(matches[0][2] or 1)
    end = int(matches[-1][2] or calendar.monthrange(years[-1], last)[1])
    if len(matches) == 1 and matches[0][2]:
        short = re.match(
            r"\s*(?:-|–|—|至|到|to|through|and)\s*(\d{1,2})(?!\d)", text[matches[0].end() :]
        )
        if short:
            if "and" in short[0] and not between:
                return Period("invalid")
            end = int(short[1])
    if (
        len(matches) == 1
        and not matches[0][2]
        and re.search(
            r"\b(?:first|last|second|third|fourth|final) (?:\d+ )?(?:days?|weeks?)\b|"
            r"第.{1,3}周|前\d+天",
            text,
        )
    ):
        return Period("invalid")
    return Period("explicit", interval(date(years[0], first, day), date(years[-1], last, end)))


def period(text: str, anchor: Dates | None) -> Period:
    try:
        return parse(text, anchor)
    except (ValueError, OverflowError):
        return Period("invalid")
