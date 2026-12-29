"""Independent SoQL checks, not derived from keyset pages or their count plan."""

import json
from pathlib import Path

import duckdb
import httpx

from etl.fetch_nyc311 import BASE, atomic, canonical
from scripts.capture311 import ROOT, get, now, source


def controls(folder: Path) -> dict:
    scope = json.loads((folder / "scope.json").read_bytes())
    with httpx.Client(timeout=100) as client:
        results = {}
        for year in (2025, 2026):
            a = f"{year}-01-01T00:00:00"
            b = min(scope["end"], f"{year + 1}-01-01T00:00:00")
            if a >= b:
                continue
            where = f"created_date >= '{a}' AND created_date < '{b}'"
            for kind, group, condition in (
                ("area", "date_trunc_ymd(created_date),borough", ""),
                ("keys", "date_trunc_ym(created_date)", ""),
                (
                    "heat",
                    "date_trunc_ym(created_date),borough",
                    " AND complaint_type='HEAT/HOT WATER'",
                ),
            ):
                name = f"{kind}-{year}"
                target = folder / f"control-{name}.json"
                if not target.exists():
                    projection = (
                        group.replace("),", ") as period,")
                        if "," in group
                        else group + " as period"
                    )
                    projection += ",count(*) as n"
                    if kind == "keys":
                        projection += ",count(distinct unique_key) as identities"
                    params = {
                        "$select": projection,
                        "$where": where + condition,
                        "$group": group,
                        "$limit": "10000",
                    }
                    data = json.loads(get(client, BASE.replace(".csv", ".json"), params))
                    if (
                        not 0 < len(data) < 10000
                        or source(client)["rowsUpdatedAt"] != scope["release"]
                    ):
                        raise ValueError("control truncated or source drift")
                    atomic(target, canonical(dict(rows=data, at=now(), params=params)))
                results[name] = json.loads(target.read_bytes())["rows"]
                print(name, len(results[name]), sum(int(r["n"]) for r in results[name]), flush=True)
    return results


def compare(db: duckdb.DuckDBPyConnection, results: dict) -> dict:
    summary = {}
    for key, rows in results.items():
        kind, year = key.split("-")
        grain = "day" if kind == "area" else "month"
        borough = "NULL" if kind == "keys" else "administrative_area"
        extra = ""
        if kind == "heat":
            extra = (
                " AND category_id=(SELECT category_id FROM categories "
                "WHERE category_label='HEAT/HOT WATER')"
            )
        sql = f"""SELECT strftime(date_trunc('{grain}',created_at),'%Y-%m-%d'),{borough},count(*)
        FROM service_requests WHERE year(created_at)=? {extra} GROUP BY 1,2"""
        counts = {(p, area): n for p, area, n in db.execute(sql, [int(year)]).fetchall()}
        expected = {(r["period"][:10], r.get("borough")): int(r["n"]) for r in rows}
        if (
            len(expected) != len(rows)
            or counts != expected
            or any(r["identities"] != r["n"] for r in rows if kind == "keys")
        ):
            raise ValueError(f"Independent check failed: {key}")
        summary[key] = dict(cells=len(rows), count=sum(counts.values()))
    return summary


if __name__ == "__main__":
    with httpx.Client(timeout=60) as client:
        controls(ROOT / str(source(client)["rowsUpdatedAt"]))
