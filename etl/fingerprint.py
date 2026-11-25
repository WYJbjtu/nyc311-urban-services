"""Bounded named-cursor fact checksums; preserve pilot byte order and empty-set semantics."""

import hashlib
from typing import Literal

from sqlalchemy import Connection


def ordered_digest(
    c: Connection, table: Literal["public.service_requests", "pg_temp.cohort"]
) -> str | None:
    if table == "public.service_requests":
        order = "request_id"
        digest = hashlib.md5(usedforsecurity=False)  # Compatibility with the 5k replay artifact.
    elif table == "pg_temp.cohort":
        order = "external_request_id"
        digest = hashlib.sha256()
    else:
        raise ValueError("unrecognized fingerprint relation")
    seen = False
    with c.exec_driver_sql(
        f"SELECT md5(row_to_json(r)::text) FROM {table} r ORDER BY {order}",
        execution_options={"yield_per": 1024},
    ) as cursor:
        for value in cursor.scalars():
            seen = True
            digest.update(value.encode("ascii"))
    return digest.hexdigest() if seen or table == "pg_temp.cohort" else None
