"""Read-only research check: independent SoQL totals × published ACS1 denominators."""

import csv
import json
import math
import os
from decimal import Decimal

from backend.app.ai import acs_store, profiles, semantic
from backend.app.db import edition, research


def check() -> dict:
    if not edition.research():
        raise ValueError("This validation requires the isolated CITYQUERY_RESEARCH=1 profile")
    path, source = edition.accepted()
    census, manifest = acs_store.annual_snapshot()
    stop = source["last_complete_month_end"]
    if not stop.startswith("2026-"):
        raise ValueError("Expected comparable full months in 2025 and 2026")
    # Match published Census geography names independently of the application's FIPS map.
    names = {
        "New York city": "NYC",
        "Bronx County": "BRONX",
        "Kings County": "BROOKLYN",
        "New York County": "MANHATTAN",
        "Queens County": "QUEENS",
        "Richmond County": "STATEN ISLAND",
    }
    with (census.parent / "raw" / acs_store.ANNUAL_GEOS).open() as file:
        areas = {
            row["GEO_ID"]: names[row["NAME"].removesuffix(", New York")]
            for row in csv.DictReader(file, delimiter="|")
        }
    expected = {}
    for key, table in [("population", "b01003"), ("housing_units", "b25001")]:
        with (census.parent / "raw" / f"acsdt1y2025-{table}.dat").open() as file:
            expected[key] = {
                areas[row["GEO_ID"]]: int(row[f"{table.upper()}_E001"])
                for row in csv.DictReader(file, delimiter="|")
            }
    matched = []
    engine = research.pool()
    try:
        for year in (2025, 2026):
            until = f"{year}{stop[4:]}"
            for kind in ("area", "heat"):
                control = path.parent / f"control-{kind}-{year}.json"
                rows = [
                    r for r in json.loads(control.read_bytes())["rows"] if r["period"][:10] <= until
                ]
                for city in (True, False):
                    for key, values in expected.items():
                        query = profiles.Profile(
                            start=f"{year}-01-01",
                            end_inclusive=until,
                            citywide=city,
                            categories=["HEAT/HOT WATER"] if kind == "heat" else [],
                            denominator=key,
                        )
                        with research.snapshot(engine) as conn:
                            semantic.verify(conn)
                            totals = profiles.counts(conn, query)
                        result = profiles.analyze(query, "A1", totals)
                        if (
                            result.vintage != "acs1_2025"
                            or [r.label for r in result.rows] != query.areas
                        ):
                            raise ValueError("Wrong ACS baseline or join cardinality")
                        for row in result.rows:
                            n = sum(
                                int(r["n"]) for r in rows if city or r.get("borough") == row.label
                            )
                            base = values[row.label]
                            ratio = Decimal(n * 1000) / base
                            if (
                                row.metrics["count"] != n
                                or row.metrics[key] != base
                                or not math.isclose(
                                    row.metrics["rate"], float(ratio), rel_tol=1e-12
                                )
                            ):
                                raise ValueError("311 × ACS rate differs from independent controls")
                            matched.append(
                                dict(
                                    until=until,
                                    source=kind,
                                    area=row.label,
                                    denominator=key,
                                    expected_rate=str(ratio),
                                    **row.metrics,
                                )
                            )
    finally:
        engine.dispose()
    if len(matched) != 48:
        raise ValueError("Incomplete comparisons")
    return dict(
        acs_source=manifest["source_fingerprint"],
        request_source=source["release"],
        matched=len(matched),
        results=matched,
    )


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(check(), indent=2))
