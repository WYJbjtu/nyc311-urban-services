"""Local read-only checks of atlas refinements against independent SQL on the accepted edition."""

from collections import Counter
from datetime import timedelta

import httpx

from backend.app.db.reader import Reader, create_pool


def main() -> None:
    if not __debug__:
        raise RuntimeError("assertions required")
    e = create_pool()
    try:
        with (
            Reader(e).snapshot() as c,
            httpx.Client(
                base_url="http://127.0.0.1:8000/api/v1/", trust_env=False, timeout=12
            ) as api,
        ):
            metadata = api.get("dataset").raise_for_status().json()
            assert (
                metadata["coverage"]["status"] == "verified"
                and metadata["accepted_count"] == 3022059
            )
            for p in [
                dict(start="2025-10-01", end="2025-11-01"),
                dict(
                    start="2025-10-01",
                    end="2025-11-01",
                    borough="BRONX",
                    district=201,
                    category_label="HEAT/HOT WATER",
                ),
                dict(start="2024-12-31", end="2025-01-08"),
            ]:
                params = dict(p)
                terms = "created_at>=%(start)s AND created_at<%(end)s"
                if "district" in p:
                    terms += (
                        " AND administrative_area='BRONX' AND community_board='01 BRONX' "
                        "AND category_label=%(category_label)s"
                    )
                base = (
                    " FROM service_requests LEFT JOIN categories USING(category_id) WHERE " + terms
                )
                days = c.exec_driver_sql(
                    "SELECT created_at::date,count(*)" + base + " GROUP BY 1", params
                )
                daily = {}
                weekly: Counter[str] = Counter()
                for day, n in days:
                    daily[day.isoformat()] = n
                    weekly[(day - timedelta(days=day.weekday())).isoformat()] += n
                for interval, expected in [("daily", daily), ("weekly", weekly)]:
                    rows = (
                        api.get("atlas/groups/" + interval, params=p)
                        .raise_for_status()
                        .json()["items"]
                    )
                    assert [(r["label"], r["count"]) for r in rows] == sorted(expected.items())
                    assert all(
                        set(r) == {"label", "count", "secondary", "district"}
                        and r["secondary"] is r["district"] is None
                        for r in rows
                    )
                cells = c.exec_driver_sql(
                    "SELECT administrative_area,category_label,count(*)" + base + " GROUP BY 1,2",
                    params,
                )
                rows = (
                    api.get("atlas/groups/borough-cross", params=p)
                    .raise_for_status()
                    .json()["items"]
                )
                assert {(r["label"], r["secondary"]): r["count"] for r in rows} == {
                    (b, k): n for b, k, n in cells
                }
                assert sum(r["count"] for r in rows) == sum(daily.values())
                print(
                    "Parity passed:",
                    p["start"],
                    p.get("district", "city"),
                    sum(daily.values()),
                    "requests",
                )
    finally:
        e.dispose()


if __name__ == "__main__":
    main()
