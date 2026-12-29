"""Independent keyed, decimal reconstruction of the seven monthly source files.

No production parsers or accepted prices as expected answers. Results stay local.
"""

import csv
import io
import json
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

NY_COUNTIES = {
    "Bronx County": ("005", "BRONX"),
    "Kings County": ("047", "BROOKLYN"),
    "New York County": ("061", "MANHATTAN"),
    "Queens County": ("081", "QUEENS"),
    "Richmond County": ("085", "STATEN ISLAND"),
}


def crosscheck(folder: Path) -> dict:
    records = json.loads((folder / "market.json").read_bytes(), parse_float=Decimal)
    slots = {(r["region_id"], r["metric"], r["bedrooms"]): r for r in records}
    if len(slots) != len(records):
        raise ValueError("Duplicate output series")
    tally = Counter()
    current = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m")

    def compare(
        raw: dict, rid: str, key: str, beds: int | None, level: str, label: str, borough: str | None
    ) -> None:
        result = slots.pop((rid, key, beds))
        if (result["level"], result["label"], result["borough"]) != (level, label, borough):
            raise ValueError("Wrong published geography")
        source = {m[:7]: v for m, v in raw.items() if m[:4].isdigit() and m >= "2025-01"}
        if source.keys() != result["values"].keys() or max(source) > current:
            raise ValueError("Wrong or future monthly axis")
        for month, number in source.items():
            got = result["values"][month]
            if number == "":
                if got is not None:
                    raise ValueError("Missing value was filled")
                tally["missing"] += 1
            else:
                expected = Decimal(number) * (100 if key == "discount_pct" else 1)
                if got is None or abs(got - expected) > Decimal("1e-10"):
                    raise ValueError("Raw value mismatch")
                tally["present"] += 1

    for segment, beds in [("All", None), ("Studio", 0), ("OneBd", 1), ("TwoBd", 2)]:
        with ZipFile(folder / f"rentals-{segment}.zip") as outer:
            for field, metric in [
                ("medianAskingRent", "asking"),
                ("rentalInventory", "inventory"),
                ("discountShare", "discount_pct"),
            ]:
                name = f"{field}_{segment}"
                with ZipFile(io.BytesIO(outer.read(name + ".zip"))) as inner:
                    stream = io.StringIO(inner.read(name + ".csv").decode("utf-8-sig"))
                for row in csv.DictReader(stream, strict=True):
                    group, parent, label = row["areaType"], row["Borough"], row["areaName"]
                    compare(
                        row,
                        f"streeteasy:{group}:{parent}:{label}",
                        metric,
                        beds,
                        group,
                        label.upper() if group == "borough" else label,
                        parent.upper() or None,
                    )
    for group in ("City", "County", "Zip"):
        with (folder / f"{group}_zori_uc_sfrcondomfr_sm_month.csv").open(
            encoding="utf-8-sig", newline=""
        ) as fp:
            for row in csv.DictReader(fp, strict=True):
                if row["State"] != "NY":
                    continue
                code, label = row["RegionID"], row["RegionName"]
                if group == "City" and code == "6181":
                    compare(row, "zillow:" + code, "zori", None, "city", "NYC", None)
                elif group == "County" and label in NY_COUNTIES:
                    fips, borough = NY_COUNTIES[label]
                    if row["StateCodeFIPS"] + row["MunicipalCodeFIPS"] != "36" + fips:
                        raise ValueError("Invalid county FIPS")
                    compare(row, "zillow:" + code, "zori", None, "borough", borough, borough)
                elif group == "Zip" and row["City"] == "New York":
                    compare(
                        row,
                        "zillow:" + code,
                        "zori",
                        None,
                        "zip",
                        label,
                        NY_COUNTIES[row["CountyName"]][1],
                    )
    if slots:
        raise ValueError("Unmatched local series")
    return dict(tally)
