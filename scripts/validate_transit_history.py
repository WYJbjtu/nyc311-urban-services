"""Check service answers against publisher CSVs and GTFS ZIPs, not a second SQL projection.

Read-only and offline. All observations and receipts remain in .local/. Re-run after
an intentional historical refresh; never treat unacquired months as zero.
"""

import csv
import gzip
import json
import math
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, date, datetime
from io import TextIOWrapper
from pathlib import Path
from time import perf_counter
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from backend.app.services import transit_history, transit_store
from scripts import refresh_transit_history


def require(ok: bool, label: str) -> None:
    if not ok:
        raise AssertionError(label)


def records(raw: Path, key: str) -> Iterator[dict]:
    with gzip.open(raw / (key + ".csv.gz"), "rt", newline="") as stream:
        yield from csv.DictReader(stream)


class Oracle:
    def __init__(self, raw: Path, edition: str) -> None:
        self.raw = raw
        self.edition = edition
        self.timings: list[dict] = []
        self.checked: dict[str, int] = {}

    def query(self, kind: str, **kwargs: object) -> dict:
        response = transit_history.analyze(kind=kind, **kwargs)
        require(response["edition"] == self.edition, "Edition changed; repeat validation")
        self.timings.append(dict(kind=kind, **kwargs, ms=response["elapsed_ms"]))
        return response

    def system(self) -> dict:
        daily = {
            r["date"][:10]: int(r["count"])
            for r in records(self.raw, "sayj-mze2-rows")
            if r["mode"] == "Subway"
        }
        seen = []
        for offset in range(0, len(daily), 181):
            page = self.query("daily", limit=181, offset=offset)
            require(page["total"] == len(daily), "Daily series length")
            seen.extend((row["date"], row["value"]) for row in page["rows"])
        require(seen == sorted(daily.items(), reverse=True), "Daily subway order/values")
        self.checked["daily_subway"] = len(seen)
        monthly: dict[str, dict[str, float]] = defaultdict(dict)
        for row in records(self.raw, "xfre-bxip-rows"):
            if row["ridership"]:
                monthly[row["agency"]][row["month"][:10]] = float(row["ridership"])
        month = monthly["Subway"]
        result = self.query("monthly")["rows"]
        require({r["date"]: r["value"] for r in result} == month, "Monthly subway values")
        self.checked["monthly_subway"] = len(result)
        buses = self.query("monthly", mode="bus")["rows"]
        for row in buses:
            a = monthly["NYCT Bus"][row["date"]]
            b = monthly["MTA Bus"][row["date"]]
            require(math.isclose(row["value"], a + b), "Bus agencies")
        self.checked["monthly_bus"] = len(buses)
        now = datetime.now(ZoneInfo("America/New_York")).date().replace(day=1)
        pairs = {}
        for period, value in month.items():
            prev = str(int(period[:4]) - 1) + period[4:]
            if prev in month and date.fromisoformat(period) < now:
                pairs[period] = (value, month[prev])
        series = self.query("yoy")
        require(
            {r["date"]: (r["value"], r["prior"]) for r in series["rows"]} == pairs,
            "Matched monthly periods only",
        )
        self.checked["yoy_pairs"] = len(pairs)
        current, previous = (sum(p[i] for p in pairs.values()) for i in (0, 1))
        require(
            math.isclose((current / previous - 1) * 100, series["summary"]["change_pct"]),
            "Matched period percentage",
        )
        return series["summary"]

    def reliability(self) -> dict:
        lines = {
            (r["month"][:10], r["line"]): r
            for r in records(self.raw, "r7qk-6tcy-rows")
            if r["line"] in ("7", "F") and r["period"] == "peak"
        }
        evidence = {}
        for metric in ("cjtp", "wait", "travel", "journey"):
            rows = self.query("reliability", route="7X,F", metric=metric)["rows"]
            require(len(rows) == len(lines), "Express and line series length")
            self.checked[metric] = len(rows)
            for item in rows:
                src = lines[item["date"], item["route"]]
                n = float(src["num_passengers"])
                a = float(src["total_apt"])
                b = float(src["total_att"])
                oracle = dict(
                    cjtp=(1 - float(src["over_five_mins"]) / n) * 100,
                    wait=a / n,
                    travel=b / n,
                    journey=(a + b) / n,
                )
                require(math.isclose(oracle[metric], item["value"], abs_tol=1e-7), metric)
            evidence[metric] = rows[:2]
        for day, code in (("weekday", "1"), ("weekend", "2")):
            otp = {
                r["month"][:10]: 100 * int(r["num_on_time_trips"]) / int(r["num_sched_trips"])
                for r in records(self.raw, "f6rf-2a3t-rows")
                if r["line"] == "7" and r["day_type"] == code
            }
            actual = self.query("reliability", metric="otp", route="7", day=day)["rows"]
            require(
                len(actual) == len(otp)
                and all(math.isclose(r["value"], otp[r["date"]]) for r in actual),
                "Terminal OTP",
            )
            self.checked[f"otp_{day}"] = len(actual)
            for metric, source, field, count in (
                ("incidents", "g937-7k7c", "reporting_category", "incidents"),
                ("major", "ereg-mcvp", "category", "count"),
            ):
                expected = Counter(
                    (r["month"][:10], r[field] or None, int(r[count]))
                    for r in records(self.raw, source + "-rows")
                    if r["day_type"] == code and r["line"] == "7"
                )
                rows = self.query("reliability", route="7", metric=metric, day=day, limit=500)[
                    "rows"
                ]
                require(
                    Counter((r["date"], r["category"], r["value"]) for r in rows) == expected,
                    metric,
                )
                self.checked[f"{metric}_{day}"] = len(rows)
        for mode, source, name in (
            ("lirr", "6kq9-5ikh", "Babylon"),
            ("mnr", "83hw-i6xw", "Hudson"),
        ):
            expected = {
                r["month"][:10]: float(r["otp"]) * 100
                for r in records(self.raw, source + "-rows")
                if r["branch_line"] == name
            }
            label = name + " Branch" if mode == "lirr" else name
            rows = self.query("reliability", mode=mode, route=label, metric="otp")["rows"]
            require({r["date"]: r["value"] for r in rows} == expected, mode)
            self.checked[mode] = len(rows)
        bus = {
            r["month"][:10]: r
            for r in records(self.raw, "8mkn-d32t-rows")
            if r["route_id"] == "M15+" and r["period"] == "Off-Peak"
        }
        for metric, field in (
            ("wait", "additional_bus_stop_time"),
            ("travel", "additional_travel_time"),
        ):
            rows = self.query(
                "reliability", mode="bus", route="M15-SBS", period="offpeak", metric=metric
            )["rows"]
            require(
                len(bus) == len(rows)
                and all(math.isclose(r["value"], float(bus[r["date"]][field])) for r in rows),
                "SBS passenger population",
            )
            self.checked["bus_" + metric] = len(rows)
        return evidence

    def demand(self, source: str, last: str) -> dict:
        subway = source == "5wq4-mkjj"
        kind = "station" if subway else "bus"
        field = "station_complex_id" if subway else "bus_route"
        # Separate fare-level publisher responses, not grouped hourly CSVs.
        expected = defaultdict(lambda: [0, 0])
        for row in records(self.raw, source + "-sample"):
            if subway and row["transit_mode"] != "subway":
                continue
            expected[row[field]][0] += int(float(row["ridership"]))
            expected[row[field]][1] += int(float(row["transfers"]))
        rows = self.query(kind, start=last, end=last, hour=8, limit=500)["rows"]
        key = "complex_id" if subway else "route"
        require(
            len(rows) == len(expected)
            and {r[key]: [r["value"], r["transfers"]] for r in rows} == expected,
            "Fare-class entries and transfer subset",
        )
        self.checked[kind + "_fare_groups"] = len(rows)
        # Check every hour/day group for a named service against a direct Python
        # pass over one acquired partition, independent of date/weekday SQL.
        parts = sorted(self.raw.glob(f"{source}-20??-??.csv.gz"))
        part = parts[-2] if len(parts) > 1 else parts[-1]
        selection = dict(station="subway:117") if subway else dict(route="M15-SBS", mode="bus")
        code = "307" if subway else "M15+"
        groups = defaultdict(lambda: [0, 0, set()])
        dates = set()
        with gzip.open(part, "rt", newline="") as stream:
            for row in csv.DictReader(stream):
                if row[field] != code:
                    continue
                stamp = datetime.fromisoformat(row["transit_timestamp"])
                dates.add(stamp.date().isoformat())
                day = "weekend" if stamp.weekday() >= 5 else "weekday"
                group = groups[day, stamp.hour]
                group[0] += int(float(row["ridership"]))
                group[1] += int(float(row["transfers"]))
                group[2].add(stamp.date())
        actual = self.query("profile", start=min(dates), end=max(dates), **selection)["rows"]
        require(len(actual) == len(groups), "Profile hour count")
        for r in actual:
            n, transfers, days = groups[r["day"], r["hour"]]
            require(
                (r["value"], r["transfers"], r["days"], r["average"])
                == (n, transfers, len(days), n / len(days)),
                "Weekday/hour profile",
            )
        self.checked[kind + "_hour_bins"] = len(actual)
        return dict(
            start=min(dates),
            end=max(dates),
            key=code,
            weekdays=[r for r in actual if r["day"] == "weekday" and r["hour"] in (8, 17)],
        )

    def crosswalk(self, gtfs: Path) -> dict:
        with (gtfs / "raw/stations.csv").open(encoding="utf-8-sig") as stream:
            ids = {r["gtfs_stop_id"]: r["complex_id"] for r in csv.DictReader(stream)}
        with ZipFile(gtfs / "raw/subway.zip") as file:
            with TextIOWrapper(file.open("stops.txt"), encoding="utf-8-sig") as stream:
                stops = {r["stop_id"]: r for r in csv.DictReader(stream)}
        with (gtfs / "raw/entrances.csv").open(encoding="utf-8-sig") as stream:
            conflicts = Counter(
                (r["gtfs_stop_id"], r["complex_id"])
                for r in csv.DictReader(stream)
                if any(ids.get(s.strip()) != r["complex_id"] for s in r["gtfs_stop_id"].split(";"))
            )
        require(all(stops[s]["location_type"] == "1" for s in ids), "Parent identity")
        self.checked["parents"] = len(ids)
        all_rows = self.query("station", limit=500)["rows"]
        matched = [r for r in all_rows if r["matched"]]
        for row in matched:
            members = {"subway:" + s for s, code in ids.items() if code == row["complex_id"]}
            require(set(row["stations"]) == members, "Complex parent membership")
            stop = stops[row["station"].split(":")[1]]
            require(
                abs(float(stop["stop_lat"]) - row["lat"]) < 0.01
                and abs(float(stop["stop_lon"]) - row["lon"]) < 0.01,
                "Complex location",
            )
        self.checked["subway_refs"] = len(matched)
        body = next(r for r in all_rows if r["complex_id"] == "611")
        combined = self.query("station", station=",".join(body["stations"]))
        require(
            combined["total"] == 1 and combined["rows"][0]["value"] == body["value"],
            "Times Square appears exactly once",
        )
        return {
            "entrance_conflicts": [
                dict(gtfs_id=k[0], complex_id=k[1], count=n) for k, n in sorted(conflicts.items())
            ],
            "times_square_parents": body["stations"],
            "times_square_total": body["value"],
        }


def main() -> None:
    start = perf_counter()
    folder, manifest = refresh_transit_history.resolve(refresh_transit_history.accepted())
    gtfs = transit_store.active()
    oracle = Oracle(folder / "raw", folder.name)
    report = dict(
        edition=folder.name,
        static_edition=gtfs.name,
        checked_at=datetime.now(UTC).isoformat(),
        subway_yoy=oracle.system(),
        line_metrics=oracle.reliability(),
    )
    for source in manifest["status"]["sources"]:
        if source["id"] in ("5wq4-mkjj", "gxb3-akrn"):
            report[source["id"]] = oracle.demand(source["id"], source["last"])
            if source["id"] == "5wq4-mkjj":
                report["identity"] = oracle.crosswalk(gtfs)
    status = transit_history.status()
    require(status["edition"] == folder.name, "Edition changed")
    ms = [r["ms"] for r in oracle.timings]
    report.update(
        checked=oracle.checked,
        timings=oracle.timings,
        matching=status["matching"],
        median_ms=statistics.median(ms),
        p95_ms=sorted(ms)[math.ceil(0.95 * len(ms)) - 1],
        elapsed_s=round(perf_counter() - start, 3),
    )
    destination = Path(__file__).resolve().parents[1] / ".local/phase3b-analytics"
    destination.mkdir(exist_ok=True, mode=0o700)
    file = destination / (datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ") + ".json")
    file.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(
        file,
        oracle.checked,
        len(ms),
        "queries; median",
        report["median_ms"],
        "ms; p95",
        report["p95_ms"],
        "ms",
    )


if __name__ == "__main__":
    main()
