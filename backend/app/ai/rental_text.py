"""Compose the price-sensitive part of advice here. Never send it back for synthesis."""

import re
from decimal import ROUND_HALF_UP, Decimal

from backend.app.ai.area_context import title
from backend.app.ai.decisions import Reply
from backend.app.ai.presentation import sentences
from backend.app.ai.rentals import RentalResult, RentalRow
from backend.app.schemas.geography import BOROUGHS

LABEL = {
    "asking": ("挂牌月租中位数", "median monthly asking rent"),
    "inventory": ("当月曾挂牌的出租房源", "rental listings during the month"),
    "zori": ("ZORI 典型月租指数", "ZORI typical monthly rent index"),
    "safmr": ("HUD 小区域公平月租基准", "HUD Small Area Fair Market Rent"),
}


def money(value: float | Decimal, cents: bool = False) -> str:
    amount = Decimal(str(value)).quantize(Decimal("0.01" if cents else "1"), rounding=ROUND_HALF_UP)
    return f"${amount:,.2f}" if amount % 1 else f"${amount:,.0f}"


def unit(row: RentalRow, zh: bool) -> str:
    b = row.bedrooms
    if b is None:
        return ""
    if b == 0:
        return "开间" if zh else "studio"
    return f"{b}居" if zh else f"{b}BR"


def name(row: RentalRow, zh: bool) -> str:
    if row.label == "NYC":
        return "纽约全市" if zh else "NYC"
    if row.label in BOROUGHS:
        return title(row.label, None, zh)
    return row.label


def gap_text(gap: float, zh: bool) -> str:
    if gap == 0:
        return "刚好用完预算" if zh else "right at budget"
    diff = money(abs(gap), True)
    if zh:
        return ("超预算 " if gap > 0 else "比预算低 ") + diff
    return diff + (" over budget" if gap > 0 else " under budget")


def describe(result: RentalResult, message: str, zh: bool) -> tuple[str, list[str]]:
    q = result.query
    rows = result.rows
    if q.metric == "split":
        m = rows[0].metrics
        value, annual = money(m["split"], True), money(m["annual_share"], True)
        gap = ("，" if zh else ", ") + gap_text(m["share_gap"], zh) if q.budget else ""
        refs = [f"{result.id}.1.split", f"{result.id}.1.annual_share"]
        if q.budget:
            refs.append(f"{result.id}.1.share_gap")
        if q.people == 1:
            return (
                f"独住：每月 {value}{gap}，全年 {annual}，未计额外费用。"
                if zh
                else f"Living alone: {value} per month{gap}, {annual} a year before extras.",
                refs,
            )
        return (
            f"每人每月约 {value}{gap}。按月租 {money(q.rent, True)}、{q.people} 人平分，"
            f"每人全年约 {annual}，未计额外费用。"
            if zh
            else f"About {value} per person per month{gap}. Splitting {money(q.rent, True)} "
            f"equally {q.people} ways means {annual} each annually, before extras.",
            refs,
        )
    label = LABEL[q.metric][not zh]
    if not rows:
        scope = q.as_of or ", ".join(f"FY{y}" for y in q.years)
        return (
            f"{scope} {label}未取得可核验数据，不沿用其他时期的数值。"
            if zh
            else f"No verified {label} for {scope or 'this selection'}. No carry-forward."
        ), []
    hud = q.metric == "safmr"
    inventory = q.metric == "inventory"
    sep = "；" if zh else "; "
    stop = "。" if zh else "."
    periods = list(dict.fromkeys(r.period for r in rows))
    trend = not hud and len(periods) > 1
    final = [(i, r) for i, r in enumerate(rows, 1) if hud or r.period == periods[-1]]
    refs, parts = [], []
    groups = {}
    for i, r in final:
        groups.setdefault(r.place, []).append((i, r))
    # Each named site gets space in a comparison. Never collapse two proxy areas into a mean.
    heading = periods[-1] if not hud or len(periods) == 1 else ""
    if trend:
        heading = f"{periods[0]} → {heading}"
    suffix = []
    intro = ""
    if q.budget:
        intro = (
            f"按每月 {money(q.budget, True)} 预算，"
            if zh
            else f"At {money(q.budget, True)}/month, "
        )
        if q.people and q.people > 1:
            intro += (
                f"若 {q.people} 人平分，整套租金上限 {money(q.budget * q.people, True)}，杂费另计。"
                if zh
                else f"a {q.people}-way split caps rent at "
                f"{money(q.budget * q.people, True)} before extras. "
            )
        else:
            intro += "先按整套月租比较。" if zh else "compare whole-unit costs first. "
    if len(groups) == 1 and len(final) > 5 and not hud and not q.order and not q.bedrooms:
        # A long unsorted list is a comparison, not a ranking. Show the observed range.
        present = [pair for pair in final if pair[1].metrics[q.metric] is not None]
        if len(present) > 2:
            present.sort(key=lambda pair: pair[1].metrics[q.metric])
            groups[next(iter(groups))] = [present[0], present[-1]]
            heading += " 有值地区两端" if zh else " observed extremes"
    for place, group in groups.items():
        items = []
        # A multi-bedroom result should not spend every visible row on one area.
        # Preserve provider order and retain the full matrix in the evidence panel.
        n = 6 if len(groups) == 1 else 3
        if not hud and len(group) > n and not q.order and len(q.bedrooms) > 1:
            by_region = {}
            for entry in group:
                by_region.setdefault(entry[1].region_id, []).append(entry)
            if len(by_region) > 1:
                group = [v for same in zip(*by_region.values(), strict=True) for v in same]
        for i, r in group[:n]:
            m, v = r.metrics, r.metrics[q.metric]
            prefix = f"{result.id}.{i}."
            text = (
                " ".join(
                    filter(
                        None,
                        [r.period if hud and len(periods) > 1 else "", name(r, zh), unit(r, zh)],
                    )
                )
                + " "
            )
            if v is None:
                items.append(text + ("缺报" if zh else "not reported"))
                continue
            refs.append(prefix + q.metric)
            text += (f"{v:,.0f}" + ("套" if zh else " listings")) if inventory else money(v)
            if not hud and (
                (trend and len(periods) == 13)
                or re.search(r"同比|环比|year.over.year|YoY|MoM|month.over.month", message, re.I)
            ):
                key = "mom" if re.search(r"环比|MoM|month.over.month", message, re.I) else "yoy"
                delta = m[key + "_pct"]
                what = (
                    ("环比" if key == "mom" else "同比")
                    if zh
                    else ("MoM" if key == "mom" else "YoY")
                )
                if delta is not None:
                    text += f" ({what} {delta:+.1f}%)"
                    refs.append(prefix + key + "_pct")
                else:
                    text += f" ({what} " + ("缺可比值)" if zh else "unavailable)")
            if trend and m.get("vs_first") is not None:
                text += ("，期内净变动 " if zh else ", net ") + f"{m['vs_first']:+,.0f}"
                refs.append(prefix + "vs_first")
            if q.people and q.people > 1 and r.bedrooms not in (0, 1):
                share = money(m["share"], True)
                text += (
                    f"，假设 {q.people} 人平分约 {share}/人"
                    if zh
                    else f", hypothetically {share} each split {q.people} ways"
                )
                refs.append(prefix + "share")
                if q.budget:
                    text += ("，" if zh else ", ") + gap_text(m["share_gap"], zh)
                    refs.append(prefix + "share_gap")
            elif q.budget:
                text += ("，" if zh else ", ") + gap_text(m["gap"], zh)
                refs.append(prefix + "gap")
            if (
                q.metric == "asking"
                and m.get("inventory") is not None
                and (m["inventory"] < 10 or re.search(r"库存|房源量|inventory", message, re.I))
            ):
                text += f" ({int(m['inventory'])}" + ("套挂牌)" if zh else " listings)")
                refs.append(prefix + "inventory")
            if (
                q.metric == "asking"
                and m.get("discount_pct") is not None
                and re.search(r"降价|rent cut|discount", message, re.I)
            ):
                text += f" ({m['discount_pct']:.1f}%" + (" 降价)" if zh else " with rent cuts)")
                refs.append(prefix + "discount_pct")
            if not inventory and re.search(
                r"全年|每年|一年[得要花共]|年开销|annual|per year", message, re.I
            ):
                key = "annual_share" if q.people and r.bedrooms not in (0, 1) else "annual"
                text += ("，按不变月租全年 " if zh else ", at a flat rent per year ") + money(
                    m[key], True
                )
                refs.append(prefix + key)
            items.append(text)
        if items:
            if len(group) > n:
                items.append("其余见明细" if zh else "more in details")
            parts.append(
                (place + " → " if place and place != group[0][1].label else "") + sep.join(items)
            )
    if hud:
        windows = list(dict.fromkeys(f"{r.effective} – {r.end}" for r in rows))
        suffix.append(
            ", ".join(windows)
            + (
                " 生效；不是挂牌价、个人补贴或实付标准"
                if zh
                else " effective; not asking rent, entitlement or a payment standard"
            )
        )
        if any("ZCTA overlap only" in s for s in result.notes):
            suffix.append(
                "部分邮区仅按 ZCTA 交叠筛入，市内投递范围未核实"
                if zh
                else "ZCTA-only matches included; city postal coverage not verified"
            )
        missing = [f"FY{y}" for y in q.years if f"FY{y}" not in periods]
        if missing:
            suffix.append(
                ", ".join(missing) + (" 未核验，不补值" if zh else " not verified; no imputation")
            )
    elif q.people and q.people > 1:
        suffix.append(
            "平分只是估算，不是单间报价" if zh else "Equal shares are illustrative, not room quotes"
        )
        if q.budget and q.metric == "asking":
            gaps = [r.metrics.get("share_gap" if r.bedrooms == 2 else "gap") for _, r in final]
            if gaps and all(v is not None and v > 0 for v in gaps):
                suffix.append(
                    "所列中位数方案均超支，先找低于中位数的房源或扩大通勤范围"
                    if zh
                    else "All shown medians exceed budget; look below the median or farther out"
                )
    elif inventory:
        suffix.append("不是今天的可租套数" if zh else "Not current availability")
    elif any(r.place for r in rows):
        suffix.append(
            "按区域作参考，非地标周边实时报价"
            if zh
            else "Area benchmarks, not live quotes at the site"
        )
    if len(final) == 2 and not trend and not hud:
        a, b = (pair[1] for pair in final)
        diff = b.metrics.get("vs_first") if a.bedrooms == b.bedrooms else None
        if diff is not None:
            refs.append(f"{result.id}.{final[1][0]}.vs_first")
        elif (
            a.region_id == b.region_id
            and a.metrics[q.metric] is not None
            and b.metrics[q.metric] is not None
            and not q.people
        ):
            diff = b.metrics[q.metric] - a.metrics[q.metric]
        if diff is not None:
            amount = f"{abs(diff):,.0f}" if inventory else money(abs(diff))
            suffix.insert(0, ("相差 " if zh else "Gap: ") + amount)
    if any("no verified local" in s or "no matching" in s for s in result.notes):
        suffix.append(
            "部分地点无匹配数据，见明细" if zh else "Some areas have no match; see details"
        )
    if trend and any(r.metrics[q.metric] is None for r in rows):
        suffix.append(
            "缺报月份留空，不插值" if zh else "Missing months left blank, not interpolated"
        )
    if any("clipped" in s for s in result.notes):
        suffix.append(
            "所选时段仅有部分覆盖" if zh else "Only part of the requested period is covered"
        )
    text = intro + heading + " " + label + ("：" if zh else ": ") + sep.join(parts) + stop
    if suffix:
        text += ("" if zh else " ") + sep.join(suffix) + stop
    return text.strip(), refs


def relative_prices(reply: Reply, zh: bool) -> str:
    """Use like-for-like published comparators, never the mean of the displayed rows."""
    local, parents = [], {}
    for result in reply.rentals:
        if result.query.metric != "asking" or len({r.period for r in result.rows}) != 1:
            continue
        for i, row in enumerate(result.rows, 1):
            if row.metrics["asking"] is None:
                continue
            key = row.borough, row.bedrooms, row.period
            cell = f"{result.id}.{i}.asking"
            if row.label == row.borough:
                parents[key] = (row, cell)
            elif row.place:
                local.append((key, row, cell))
    pairs = []
    for key, row, cell in local:
        if key not in parents or (row.metrics.get("inventory") or 0) < 10:
            continue
        parent, other = parents[key]
        diff = row.metrics["asking"] - parent.metrics["asking"]
        if not diff:
            continue
        site = (name(row, zh) + " " + unit(row, zh)).strip()
        delta = money(abs(diff))
        if zh:
            pairs.append(f"{site} 比{name(parent, zh)}同口径{'低' if diff < 0 else '高'} {delta}")
        else:
            pairs.append(
                f"{site}: {delta} {'below' if diff < 0 else 'above'} "
                f"the {name(parent, zh)} benchmark"
            )
        for ref in (cell, other):
            if ref not in reply.study_references:
                reply.study_references.append(ref)
        if len(pairs) == 3:
            break
    return (("；" if zh else "; ").join(pairs) + ("。" if zh else ".")) if pairs else ""


def borough_tradeoff(reply: Reply, zh: bool) -> str:
    """Show the price-first options with separate historical maintenance context."""
    if len(reply.rentals) != 1 or len(reply.housing) != 1:
        return ""
    result, h = reply.rentals[0], reply.housing[0]
    rows = result.rows
    if (
        result.query.metric != "asking"
        or result.query.order == "high"
        or len(rows) < 2
        or len({(r.period, r.bedrooms) for r in rows}) != 1
        or any(r.label != r.borough or r.place or r.metrics["asking"] is None for r in rows)
        or h.query.group_by != ["borough"]
        or h.query.districts
        or h.query.associate
    ):
        return ""
    rates = {r.borough: (i, r.metrics.get("per_1000_units")) for i, r in enumerate(h.rows, 1)}
    if any(r.borough not in rates or rates[r.borough][1] is None for r in rows):
        return ""
    ordered = sorted(enumerate(rows, 1), key=lambda pair: pair[1].metrics["asking"])
    # Do not claim a unique shortlist across a tie, or recommend an unstable thin market.
    if len(ordered) > 2 and ordered[1][1].metrics["asking"] == ordered[2][1].metrics["asking"]:
        return ""
    options = []
    for index, r in ordered[:2]:
        position, rate = rates[r.borough]
        inventory = r.metrics.get("inventory")
        if inventory is None or inventory < 10:
            return ""
        reply.study_references.extend(
            [f"{result.id}.{index}.inventory", f"{h.id}.{position}.per_1000_units"]
        )
        options.append(f"{name(r, zh)} {inventory:,.0f} / {rate:,.2f}")
    window = f"{h.query.start} – {h.query.end_inclusive}"
    if zh:
        return (
            f"若以租金为先，可先核对这两区的通勤。月内挂牌量 / {window} "
            f"所选 HPD 违规（每千套住房）：{'；'.join(options)}。历史违规不能代表在租房源状况。"
        )
    return (
        f"If rent comes first, check commutes in these two boroughs. Listings / selected "
        f"HPD violations per 1,000 homes ({window}): {'; '.join(options)}. "
        "Historical notices do not describe the listed units."
    )


def local_conditions(reply: Reply, zh: bool) -> str:
    """Restore uncited district context after a partial synthesis, without mixing bases."""
    for h in sorted(reply.housing, key=lambda s: not s.query.compare_311):
        q = h.query
        if q.split or not q.districts or not h.rows or not all(r.district for r in h.rows):
            continue
        noise = set(q.compare_311) == {"Noise - Residential", "Noise - Street/Sidewalk"}
        cited = {r.split(".")[-1] for r in reply.study_references if r.startswith(h.id + ".")}
        if cited & {"violations", "per_100_buildings"} and (not noise or "requests" in cited):
            continue
        measure = {
            "heat": ("供暖", "heat"),
            "heat_hot_water": ("供暖及热水", "heat/hot water"),
            "leaks": ("漏水", "leaks"),
            "mold": ("霉菌", "mold"),
            "pests": ("虫鼠", "pests"),
        }
        issue = measure.get(q.conditions[0]) if len(q.conditions) == 1 else None
        label = issue[not zh] if issue else ("所选" if zh else "selected")
        caption = (
            f"HPD 每百栋名录楼栋的{label}违规"
            if zh
            else f"HPD {label} violations per 100 covered buildings"
        )
        if noise:
            caption += (
                " / 311 住宅及街道噪音请求总数（全天）"
                if zh
                else " / 311 residential + street noise requests (all hours)"
            )
        # Only at rendering time: when affordability narrowed a commute search, don't
        # attach unrelated district observations from the head of the citywide table.
        selected = {
            row.district
            for t in reply.transit
            for i, row in enumerate(t.rows, 1)
            if row.district and f"{t.id}.{i}.median" in reply.study_references
        }
        lines = []
        for i, row in enumerate(h.rows, 1):
            if selected and row.district not in selected:
                continue
            rate = row.metrics.get("per_100_buildings")
            if rate is None:
                continue
            line = f"{title(row.borough, row.district, zh)} {rate:,.1f}"
            reply.study_references.append(f"{h.id}.{i}.per_100_buildings")
            if noise:
                line += f" / {row.metrics['requests']:,.0f}"
                reply.study_references.append(f"{h.id}.{i}.requests")
            lines.append(line)
            if len(lines) == 5:
                break
        if lines:
            return (
                f"{q.start} – {q.end_inclusive} · {caption}："
                + ("；" if zh else "; ").join(lines)
                + (
                    "。辖区记录不等于楼内现状。"
                    if zh
                    else ". District records, not current building conditions."
                )
            )
    return ""


def advisory_text(reply: Reply) -> str:
    # The planner has no commercial observations, so never let it decide their
    # prices, rankings, coverage or calendar. Preserve independent advice and H/E findings.
    unsupported = re.compile(
        r"(?:租金|租房|挂牌|房租|一居|开间|单间).{0,20}(?:便宜|昂贵|吃紧|较低|更低|更高|更贵|卡线|超支|吸引力|划算|实惠)|"
        r"(?:图表?|走势|同比|增长率|房源量).{0,18}(?:已画|显示|算不|无法|没有|不能)|"
        r"(?:rent|price|studio|apartment)s?\b.{0,24}(?:cheaper|higher|lower|expensive|affordable)|"
        r"(?:available series|year.over.year|growth|chart).{0,24}"
        r"(?:end|can't|cannot|show|unavailable)|"
        r"挂牌.{0,10}新签|(?:ACS|租客).{0,18}是已入住租户的合同租金",
        re.I,
    )
    clean = []
    for sentence in sentences(reply.answer):
        if unsupported.search(sentence):
            reply.execution.removed_claims += 1
        else:
            clean.append(sentence)
    return "".join(clean).strip()


def commute_options(reply: Reply, result: RentalResult, zh: bool) -> tuple[str, list[str]] | None:
    """Join and rank ONLY in the local response, after model verification is complete."""
    q = result.query
    if q.metric != "asking" or not q.budget or len({r.period for r in result.rows}) != 1:
        return None
    commutes = [t for t in reply.transit if t.query.operation == "compare"]
    if len(commutes) != 1:
        return None
    t = commutes[0]
    by_place = {r.label: (i, r) for i, r in enumerate(t.rows, 1) if r.within}
    options = []
    fewer = t.query.preference == "fewer_transfers"
    for j, market in enumerate(result.rows, 1):
        if market.place not in by_place:
            continue
        i, row = by_place[market.place]
        split = q.people and q.people > 1 and market.bedrooms == 2
        key = "share" if split else "asking"
        cost = market.metrics.get(key)
        if cost is not None and row.metrics.get("median") is not None:
            changes = row.metrics.get("transfers") if fewer else 0
            options.append(
                (
                    max(0, cost - q.budget),
                    changes if changes is not None else float("inf"),
                    row.metrics["median"],
                    cost,
                    j,
                    i,
                    key,
                )
            )
    if not options:
        return None
    affordable = any(not option[0] for option in options)
    parts, refs, used, origins = [], [], set(), set()
    for over, _, minutes, cost, j, i, key in sorted(options):
        r = result.rows[j - 1]
        if (affordable and over) or r.region_id in used or i in origins:
            continue
        used.add(r.region_id)
        origins.add(i)
        refs.extend([f"{result.id}.{j}.{key}", f"{t.id}.{i}.median"])
        label = unit(r, zh) or ("全部户型" if zh else "all homes")
        if key == "share":
            label += f"假设{q.people}人均摊" if zh else f" hypothetical {q.people}-way split"
        option = t.rows[i - 1]
        stop = option.label.rsplit(" · ", 1)[-1]
        travel = " / ".join(option.routes)
        transfers = option.metrics.get("transfers")
        if transfers is not None:
            refs.append(f"{t.id}.{i}.transfers")
            travel += f"，最多换乘 {transfers:g} 次" if zh else f", max transfers: {transfers:g}"
        parts.append(
            f"{r.label}（{label} {money(cost, True)}/月，"
            f"从 {stop} 出发中位数 {minutes:g} 分钟；{travel}）"
            if zh
            else f"{r.label} ({label} {money(cost, True)}/mo; "
            f"median {minutes:g} min from {stop}; {travel})"
        )
        if len(parts) == 3:
            break
    # Only the local renderer sees which markets fit the budget. Match the selected
    # lines to published line metrics after the final model response, never before.
    performance = []
    for history in reply.transit:
        if history.query.operation != "history" or history.query.kind != "reliability":
            continue
        if history.query.metric != "cjtp" or history.query.period != "peak":
            continue
        cited: set[tuple[str, str | None]] = set()
        for n, row in enumerate(history.rows, 1):
            value = row.metrics.get("cjtp_pct")
            if value is None or len(row.routes) != 1:
                continue
            route = row.routes[0]
            if (route, row.category) in cited or not any(
                route in t.rows[i - 1].routes for i in origins
            ):
                continue
            cited.add((route, row.category))
            refs.append(f"{history.id}.{n}.cjtp_pct")
            service = f" · {row.category}" if row.category else ""
            performance.append(f"{route}{service} ({row.label[:7]}): {value:.1f}%")
    extra = ""
    if performance:
        intro = (
            "相关线路高峰期旅程时间达标率（历史背景，不预测单次行程）："
            if zh
            else "Line-level peak journey time performance (historical, not a prediction): "
        )
        extra = "\n\n" + intro + "; ".join(dict.fromkeys(performance))
    if zh:
        lead = (
            "先看预算内通勤较短的候选" if affordable else "没有同时达标的已匹配基准；最接近预算的是"
        )
        if affordable and fewer:
            lead = "预算内先看换乘较少的候选，再比较通勤时间"
        return (
            f"月预算 {money(q.budget, True)}，{lead}："
            + "、".join(parts)
            + f"。按 {r.period} 挂牌中位数与三个班表出发样本筛查，市场范围和站点所在街区未必相同。"
            "这不是房源或单间报价。" + extra,
            refs,
        )
    lead = (
        "Start with these shorter commutes within budget"
        if affordable
        else ("No matched benchmark met both limits; closest on price")
    )
    if affordable and fewer:
        lead = "within budget, prioritize fewer transfers, then shorter commutes"
    return (
        f"At {money(q.budget, True)}/month, {lead.lower()}: "
        + "; ".join(parts)
        + f". Based on {r.period} median asking rents and three scheduled departures, "
        "not listings or room quotes. Market and station-area boundaries may differ." + extra,
        refs,
    )


def split_difference(first: RentalResult, second: RentalResult, zh: bool) -> str:
    """Contrast two user scenarios, rounding only the final display amounts."""
    a, b = first.query, second.query
    gap = Decimal(str(a.rent)) / a.people - Decimal(str(b.rent)) / b.people
    if not gap:
        return (
            "两种方案的个人月租和年租相同。"
            if zh
            else ("Both plans cost the same per person per month and per year.")
        )
    monthly, annual = money(abs(gap), True), money(abs(gap) * 12, True)
    option = 1 if gap < 0 else 2
    if zh:
        return f"按租金不变算，方案 {option} 每人每月少付 {monthly}，全年少付 {annual}。"
    return (
        f"At unchanged rents, option {option} saves {monthly} per person each month "
        f"or {annual} a year."
    )


def compose(reply: Reply, message: str, zh: bool) -> None:
    if reply.status not in {"success", "partial"}:
        return
    if (
        re.search(r"ACS", message, re.I)
        and re.search(r"租|rent", message, re.I)
        and not (
            reply.rentals or reply.profiles or reply.evidence or reply.housing or reply.studies
        )
        and re.search(r"挂牌|要价|asking|advertised", message, re.I)
        and re.search(r"新签|不含水电|当月签|signed lease|excludes utilities", reply.answer, re.I)
    ):
        # Repair a definition, not an unverified numeric comparison. No DB is needed.
        reply.answer = (
            "ACS 的月总租金中位数针对已入住、付现金租金的住房，"
            "含合同租金和租客另付的适用水电、燃料费，按相应调查版本的美元口径计。"
            "当月挂牌中位数是招租要价，不是签约价；包含哪些费用要逐套确认。"
            "两者的对象、时间和户型组合都不同，差额不能当作原租客涨幅。"
            if zh
            else "ACS median gross rent covers occupied cash-rent units: contract rent plus "
            "applicable tenant-paid utilities and fuels in survey-year dollars. Asking rent "
            "is advertised, not signed; inclusions vary. The periods and unit mix differ, so the "
            "gap does not measure a tenant's rent increase."
        )
        reply.execution.explanation_source = "renderer"
    if not reply.rentals:
        return
    if (
        (reply.evidence or reply.studies or reply.housing)
        and reply.answer
        and not re.search(
            r"租|住房成本|住房负担|房价|负担能力|rent|cost of housing|"
            r"affordab|ZORI|SAFMR|StreetEasy",
            message,
            re.I,
        )
        and not any(r.query.metric == "split" for r in reply.rentals)
    ):
        # A supplementary market read stays in local evidence. No unsolicited
        # prices ahead of the answer or classifications in the public plan.
        return
    parts = []
    hypothetical = all(r.query.metric == "split" for r in reply.rentals)
    paired = hypothetical and len(reply.rentals) == 2
    if paired:
        parts.append(split_difference(*reply.rentals, zh))
    for index, result in enumerate(reply.rentals, 1):
        shortlist = commute_options(reply, result, zh)
        text, refs = shortlist or describe(result, message, zh)
        if paired:
            text = (f"方案 {index} · " if zh else f"Option {index} · ") + text
        reply.study_references.extend(refs)
        reply.execution.checked_metrics += len(refs)
        # A request to discover options isn't a request to price every anchor. A
        # missing named comparison or requested period, however, remains partial.
        discovery = shortlist and any(
            t.query.operation == "compare" and not (t.query.origin or t.query.origins)
            for t in reply.transit
        )
        unmatched = any("no verified local" in s or "no matching" in s for s in result.notes)
        if discovery and unmatched:
            text += " 未匹配的市场不参与筛选。" if zh else " Markets without a match were excluded."
        if (
            not result.available
            or unmatched
            and not discovery
            or any("no accepted" in s or "clipped" in s for s in result.notes)
        ):
            reply.status = "partial"
        parts.append(text)
    before = len(reply.study_references)
    for finding in (
        relative_prices(reply, zh),
        borough_tradeoff(reply, zh),
        local_conditions(reply, zh),
    ):
        if finding:
            parts.append(finding)
    if hypothetical and not (
        reply.housing or reply.evidence or reply.transit or reply.profiles or reply.studies
    ):
        reply.execution.explanation_source = "renderer"
    elif reply.answer:
        advice = advisory_text(reply)
        if advice:
            parts.append(advice)
    reply.execution.checked_metrics += len(reply.study_references) - before
    reply.study_references = list(dict.fromkeys(reply.study_references))
    reply.answer = "\n\n".join(parts)
    reply.execution.validated = True
    reply.execution.grounded = bool(reply.study_references or reply.references)
