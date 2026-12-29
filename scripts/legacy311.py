"""One-time READ ONLY projection of the attested academic baseline for comparison only."""

import hashlib
import os
from datetime import date, timedelta

from backend.app.ai.semantic import verify
from backend.app.db.reader import Reader, create_pool
from backend.app.services.coverage import dataset
from etl.fetch_nyc311 import atomic, canonical
from scripts.capture311 import ROOT, capacity

PROJECTION = """COPY (
 SELECT r.external_request_id, r.created_at, r.closed_at, r.resolution_action_updated_at,
        r.agency_code, r.reported_agency_name, c.category_label, r.category_detail, r.status,
        r.administrative_area, r.community_board, r.postal_code, r.submission_channel,
        ST_X(r.position::geometry) AS lon, ST_Y(r.position::geometry) AS lat,
        r.source_row_updated_at, r.source_observed_at, r.ingested_at
 FROM public.service_requests r LEFT JOIN public.categories c USING(category_id)
 WHERE created_at >= %s AND created_at < %s
) TO STDOUT WITH CSV HEADER"""


def export() -> None:
    os.umask(0o077)
    root = ROOT / "legacy"
    if os.getenv("CITYQUERY_RESEARCH") or (root / "accepted.json").exists():
        raise RuntimeError("Requires the original verified read profile and a new destination")
    root.mkdir(exist_ok=True)
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as conn:
            verify(conn)
            meta = dataset(conn)
            if (
                meta["accepted_count"] != 3_022_059
                or meta["coverage"]["version"] != "9767c5876521e37918c8ccc4ec73224f"
            ):
                raise RuntimeError("Unexpected academic edition")
            files = {}
            for m in ["2024-12-01", *meta["coverage"]["complete_months"]]:
                capacity(meta["accepted_count"])
                first = date.fromisoformat(m)
                end = (first + timedelta(days=32)).replace(day=1)
                file = root / f"{m[:7]}.csv"
                staging = file.with_suffix(".part")
                with conn.connection.driver_connection.cursor() as cur, staging.open("wb") as f:
                    with cur.copy(PROJECTION, (first, end)) as stream:
                        for block in stream:
                            f.write(block)
                staging.replace(file)
                with file.open("rb") as f:
                    files[file.name] = hashlib.file_digest(f, "sha256").hexdigest()
                print(m, file.stat().st_size, flush=True)
            atomic(
                root / "accepted.json",
                canonical(dict(files=files, **meta["coverage"], count=meta["accepted_count"])),
            )
    finally:
        pool.dispose()


if __name__ == "__main__":
    export()
