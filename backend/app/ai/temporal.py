"""NYC calendar semantics for planning. No observation values or manifest text leave here."""

import calendar
import re
from datetime import date, datetime, timedelta
from functools import cache
from zoneinfo import ZoneInfo

from backend.app.ai.catalog import METADATA
from backend.app.ai.contracts import Dates
from backend.app.db.edition import research

EVENTS = {"311", "weather", "hpd"}
SOURCES = EVENTS | {"acs1", "acs5", "streeteasy", "zori", "hud"}
YEAR = re.compile(
    r"(?<![\d$＄])(?<!FY)(?<!预算)(?<!租金)20\d\d(?!\d|\s*(?:美元|美金|元|dollars?|USD|财年))"
    r"|今年|本年|去年|上年|\b(?:this|current|previous|last) (?:calendar )?year\b",
    re.I,
)
YTD = re.compile(
    r"年初至今|今年以来|年内至今|截至目前|\b(?:ytd|year.to.date|so far this year)\b", re.I
)
YOY = re.compile(r"同比|去年同期|上年同期|\b(?:yoy|year.over.year|same period last year)\b", re.I)


def today() -> date:
    return datetime.now(ZoneInfo("America/New_York")).date()


def iso_day(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return None


@cache
def source_windows() -> dict[str, dict[str, str | None]]:
    """Pin to this server's accepted editions; a refresh is picked up on restart."""
    from backend.app.services.research_status import datasets

    return {
        item["id"]: {
            key: iso_day(item.get(key))
            for key in ("first", "last", "complete_through", "scoped_from")
        }
        for item in datasets()
        if item.get("id") in SOURCES
    }


def evidence_windows() -> dict[str, Dates]:
    if not research():
        return {}
    return {
        k: Dates(start=v.get("scoped_from") or v["first"], end_inclusive=v["last"])
        for k, v in source_windows().items()
        if k in EVENTS and v["first"] and v["last"]
    }


def years(text: str) -> list[int]:
    if not research():
        return [int(y) for y in re.findall(r"(?<!\d)(20\d\d)(?!\d)", text)]
    now = today().year
    return [
        int(y)
        if y.isdigit()
        else now - int(y.lower().startswith(("去年", "上年", "last", "previous")))
        for y in YEAR.findall(text)
    ]


def event_sources(text: str) -> set[str]:
    """Named event families, not evidence that any of them was measured."""
    # A complete reviewed request category is a selector even when its name
    # includes a weather variable. Only count independently mentioned sources.
    for category in METADATA["categories"]:
        if " " in category and category.casefold() in text.casefold():
            text = re.sub(re.escape(category), " 311 ", text, flags=re.I)
    return {
        source
        for source, terms in {
            "hpd": r"(?<![a-z])HPD(?![a-z])|违规(?!停车)|\bviolations?\b",
            "weather": (
                r"气温|气象|降水|雨量|天气|降雨|降雪|"
                r"\b(?:weather|rain(?:fall|y)?|snow(?:fall|y)?|temperatures?|precipitation)\b"
            ),
            "311": r"311|请求|投诉|城市问题|requests?|complaints?",
        }.items()
        if re.search(terms, text, re.I)
    }


def reconciled_end(text: str) -> date | None:
    """Last whole month shared by the named event series, never the rent/ACS clock."""
    selected = event_sources(text) or {"311"}
    limits = []
    for key in selected:
        raw = source_windows().get(key, {}).get("complete_through")
        if not raw:
            return None
        end = date.fromisoformat(raw)
        if end.day < calendar.monthrange(end.year, end.month)[1]:
            end = end.replace(day=1) - timedelta(days=1)
        limits.append(end)
    return min(limits)


def event_span(requested: Dates, *sources: str) -> dict[str, str]:
    """Verified overlap for linked reads. Report narrowing via calendar_notice."""
    if not research():
        return requested.model_dump()
    first, last = requested.start, requested.end_inclusive
    for source in sources:
        info = source_windows().get(source, {})
        stop = info.get("complete_through" if source == "311" else "last")
        if not info.get("first") or not stop:
            raise ValueError("Missing verified event coverage")
        if source == "311" and first <= METADATA["complete"][1] and last > stop:
            # Prefer common whole months for an open-ended series. A specific
            # December daily window can still use reconciled December days.
            stop = min(stop, METADATA["complete"][1])
        first, last = max(first, info.get("scoped_from") or info["first"]), min(last, stop)
    return Dates(start=first, end_inclusive=last).model_dump()


@cache
def transit_windows() -> dict[str, list[str]]:
    """Only allowlisted calendar metadata, never a manifest, raw feed or operator text."""
    from backend.app.services import transit_history as mta
    from scripts.refresh_transit_history import status

    kinds = {
        mta.BUS: "bus",
        mta.SUBWAY: "station",
        mta.MONTHLY: "monthly/yoy",
        mta.DAILY: "daily",
        mta.JOURNEYS["subway"]: "subway_cjtp",
        mta.JOURNEYS["bus"]: "bus_cjtp",
    }
    try:
        sources = status()["sources"]
        return {
            kinds[row["id"]]: [first, last]
            for row in sources
            if row["id"] in kinds
            and (first := iso_day(row["first"]))
            and (last := iso_day(row["last"]))
        }
    except (KeyError, ValueError, RuntimeError, OSError, TypeError):
        # The measurement tool, not a catalogue hint, establishes availability.
        return {}


def planner_clock() -> dict:
    if not research():
        return {}
    return {
        "NYC_today": today().isoformat(),
        "observations": source_windows(),
        "311_default": METADATA["complete"],
        "MTA": transit_windows(),
    }
