"""Bind explicit selectors to a proposed rental action, independent of 311's clock."""

import re

from backend.app.ai.meaning import Objective, dates
from backend.app.ai.rentals import Rental
from backend.app.ai.semantic import InvalidAction

ZIP = re.compile(r"(?<![a-z_])(?:zip(?: ?code)?s?|邮编)\s*[:：]?\s*(1[01]\d{3})(?!\d)", re.I)
ALL_AREAS = re.compile(
    r"(?:五|5)(?:个)?(?:行政)?区|各(?:行政)?区|哪些(?:地方|地?区|区域)|"
    r"\b(?:boroughs|which areas|cheapest areas|less expensive areas)\b",
    re.I,
)
ROOMMATE = re.compile(
    r"合租|室友|\broommates?\b|shar(?:e|ing) (?:an? |the )?(?:apartment|rent)", re.I
)
SOLO = re.compile(r"不(?:想|考虑|要)?合租|独居|一个人住|独自住|live alone|no roommates?", re.I)
ALL_SIZES = re.compile(r"所有户型|不限户型|全户型|不分户型|all (?:homes|sizes|unit types)", re.I)
YEAR = re.compile(r"(?:过去|最近|近)(?:的)?(?:一|1)年|\b(?:past|last|previous) year\b", re.I)
TWO_YEARS = re.compile(
    r"(?:过去|最近|近)的?(?:两|二|2)年|\b(?:past|last|previous) (?:two|2) years\b", re.I
)
BENEFIT = re.compile(r"优势|比.{1,10}便宜|贵不贵|划算|advantage|cheaper than|cost savings?", re.I)
NOISE = re.compile(r"噪[音声]|吵|\bnois(?:e|y)\b", re.I)


def zip_codes(message: str) -> list[str]:
    # Never extract five digits from an arbitrary reference, date, rent or personal number.
    codes = []
    for match in ZIP.finditer(message):
        codes.append(match[1])
        rest = message[match.end() :]
        while more := re.match(r"\s*(?:[,，、和与]|and|vs\.?)\s*(1[01]\d{3})(?!\d)", rest, re.I):
            codes.append(more[1])
            rest = rest[more.end() :]
    return list(dict.fromkeys(codes))


def explicit_window(message: str) -> dict:
    # Relative dates in service-record memory are never rent observation dates.
    # Only constrain the market when the user actually supplied a calendar year.
    if re.search(r"(?<!\d)20\d\d(?!\d|\s*(?:美元|美金|dollars?|USD))", message, re.I):
        span, comp = dates(message)
        if comp:
            bounds = [comp.before, comp.after]
            return {
                "start": min(d.start for d in bounds)[:7],
                "end": max(d.end_inclusive for d in bounds)[:7],
                "months": None,
            }
        if span:
            return {"start": span.start[:7], "end": span.end_inclusive[:7], "months": None}
    if TWO_YEARS.search(message):
        # A rolling monthly request ends at the selected provider's last publication,
        # not the incident clock or an inherited service-record end month.
        return {"months": 24, "start": None, "end": None}
    if YEAR.search(message):
        return {"months": 13, "start": None, "end": None}
    return {}


def align(q: Rental, o: Objective, message: str, prior: list[Rental], retarget: bool) -> Rental:
    if q.metric == "split":
        return q
    params = q.model_dump()
    # An explicit single source request cannot silently turn into another metric.
    named = {
        key
        for key, pattern in {
            "zori": r"ZORI|Zillow Observed Rent Index",
            "safmr": r"SAFMR|Small Area Fair Market Rent|小区域公平",
            "asking": r"StreetEasy|挂牌(?:价|租金|月租)|asking rent",
            "inventory": r"(?:挂牌|房源)量|rental inventory|库存",
        }.items()
        if re.search(pattern, message, re.I)
    }
    if (
        len(named) == 1
        and q.metric not in named
        and not (
            named == {"asking"}
            and q.metric == "inventory"
            and re.search(r"listings|套数", message, re.I)
        )
    ):
        raise InvalidAction(
            "Use the requested rental measure. Do not substitute another provider or metric."
        )
    if re.search(r"(?<![a-z])FMRs?\b", message, re.I) and not named:
        raise InvalidAction("Metro FMR is not ZIP SAFMR. Explain the gap; no substitution.")
    prior_matches = [a for a in prior if a.metric == q.metric]
    if retarget and o.places:
        params.update(zips=[], districts=[], boroughs=[])
        old = next((a for a in prior_matches if a.level == q.level), None)
        if not old and len(prior_matches) == 1:
            old = prior_matches[0]
        if old:
            for key in ("budget", "people", "bedrooms", "months", "years", "as_of", "start", "end"):
                if key not in q.model_fields_set or getattr(q, key) in (None, []):
                    params[key] = getattr(old, key)
    codes = zip_codes(message)
    if codes and q.metric in ("safmr", "zori"):
        params.update(zips=codes, level="zip", boroughs=[], districts=[])
    elif codes and not o.places and not o.boroughs and not o.districts:
        raise InvalidAction(
            "StreetEasy is not a ZIP measure. Explain or offer ZIP ZORI or SAFMR separately."
        )
    elif params["zips"]:
        if not all(any(z in p.zips for p in prior_matches) for z in params["zips"]):
            raise InvalidAction("Do not guess a ZIP; omit zips for a verified place.")
    elif o.places:
        params.update(districts=[], boroughs=[])
    elif (
        q.level in {"auto", "city", "borough"}
        and q.metric != "safmr"
        and not (o.boroughs or o.districts or o.city_only)
        and re.search(
            r"(?:五|5)(?:个)?(?:行政)?区|各(?:行政)?区|\ball (?:five |5 )?boroughs\b", message, re.I
        )
    ):
        params.update(level="borough", boroughs=[], districts=[])
    elif q.level != "city":
        if o.districts and q.level != "borough":
            params.update(districts=o.districts, boroughs=[])
        elif o.boroughs and (not q.boroughs or not set(o.boroughs) & set(q.boroughs)):
            params.update(boroughs=o.boroughs)
        elif not o.boroughs and not o.city_only and ALL_AREAS.search(message) and q.level == "auto":
            params.update(level="borough", boroughs=[], districts=[])
    if q.metric == "safmr":
        years = re.findall(r"(?:FY\s*|财年\s*)(202[5-7])|(202[5-7])\s*财年", message, re.I)
        if years and not q.as_of:
            params["years"] = list(dict.fromkeys(int(a or b) for a, b in years))
    else:
        # In a mixed question the 311/HPD window may qualify only the other source.
        if not re.search(r"311|HPD|ACS|投诉|违规", message, re.I):
            params.update(explicit_window(message))
        if ALL_SIZES.search(message) or (
            (
                re.search(r"ACS", message, re.I)
                or params["level"] == "borough"
                and not o.places
                and ALL_AREAS.search(message)
            )
            and not re.search(
                r"开间|户型|[一二两三四0-4](?:居|室|卧)|studio|bedroom|\dbr", message, re.I
            )
            and not ROOMMATE.search(message)
        ):
            params["bedrooms"] = []
    if q.metric == "asking":
        budget = re.search(
            r"(?:预算|budget)\s*(?:is|of|为)?\s*(?:每月|monthly)?\s*\$?([1-9]\d{2,4})(?![\d,.])",
            message,
            re.I,
        )
        if budget and not re.search(r"年预算|annual budget|per year|每年", message, re.I):
            params["budget"] = float(budget[1])
        if SOLO.search(message) or params["people"] == 1:
            params["people"] = None
        if ROOMMATE.search(message) and not SOLO.search(message):
            if not params["people"]:
                params["people"] = 2  # illustrative two-way split; not actual headcount
            if not params["bedrooms"]:
                params["bedrooms"] = [0, 2]
        if params["people"] and not any(b >= 2 for b in params["bedrooms"]) and params["bedrooms"]:
            params["people"] = None
    try:
        return Rental.model_validate(params)
    except ValueError:
        raise InvalidAction("Check rental dates, level and area selectors.") from None
