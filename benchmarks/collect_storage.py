"""Collect comparable PostgreSQL table and index sizes for a benchmark report."""

import argparse
import json
from pathlib import Path
from typing import Any

from sqlalchemy import Connection

from backend.app.db.migration_target import project_connection


def relation_sizes(
    conn: Connection, table_names: list[str], *, temporary: bool = False
) -> dict[str, Any]:
    sql = """
        SELECT c.relname AS relation_name,
               pg_table_size(c.oid) AS table_bytes,
               pg_indexes_size(c.oid) AS index_bytes,
               pg_total_relation_size(c.oid) AS total_bytes,
               pg_relation_size(c.oid) AS heap_main_bytes,
               CASE WHEN c.reltoastrelid = 0 THEN 0 ELSE pg_total_relation_size(c.reltoastrelid)
               END AS toast_total_bytes
        FROM pg_class AS c
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE CASE WHEN %(temporary)s THEN n.oid = pg_my_temp_schema()
                   ELSE n.nspname = 'public' END
          AND c.relkind IN ('r', 'p')
          AND c.relname::text = ANY(%(names)s::text[])
        ORDER BY c.relname
    """
    rows = conn.exec_driver_sql(sql, {"names": table_names, "temporary": temporary}).all()
    missing = set(table_names) - {row[0] for row in rows}
    if missing:
        raise ValueError(f"Relations not found: {', '.join(sorted(missing))}")
    sequence_bytes = conn.exec_driver_sql(
        """
        SELECT COALESCE(sum(pg_relation_size(seq.oid)), 0)::bigint
        FROM pg_class AS seq
        JOIN pg_depend AS d ON d.objid = seq.oid AND d.deptype IN ('a', 'i')
                            AND d.classid = 'pg_class'::regclass
                            AND d.refclassid = 'pg_class'::regclass
        JOIN pg_class AS owner ON owner.oid = d.refobjid
        JOIN pg_namespace AS n ON n.oid = owner.relnamespace
        WHERE seq.relkind = 'S' AND owner.relname::text = ANY(%(names)s::text[])
          AND CASE WHEN %(temporary)s THEN n.oid = pg_my_temp_schema()
                   ELSE n.nspname = 'public' END
        """,
        {"names": table_names, "temporary": temporary},
    ).scalar_one()
    return {
        "relations": [
            {
                "relation_name": row[0],
                "table_bytes": row[1],
                "index_bytes": row[2],
                "total_bytes": row[3],
                "heap_main_bytes": row[4],
                "toast_total_bytes": row[5],
            }
            for row in rows
        ],
        "requested_relations": table_names,
        "table_bytes": sum(row[1] for row in rows),
        "index_bytes": sum(row[2] for row in rows),
        "total_bytes": sum(row[3] for row in rows),
        "owned_sequence_bytes": sequence_bytes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--table",
        action="append",
        dest="tables",
        help="Relation to measure; repeat the option for multiple relations.",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    tables = args.tables or ["data_sources", "agencies", "categories", "service_requests"]
    with project_connection() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        rendered = json.dumps(relation_sizes(conn, tables), indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
