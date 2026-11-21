"""Collect comparable PostgreSQL table and index sizes for a benchmark report."""

import argparse
import json
import os
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import make_conninfo


def project_conninfo() -> str:
    return make_conninfo(
        host="127.0.0.1",
        port=int(os.getenv("NYC311_DB_PORT", "15439")),
        dbname="nyc311",
        user="nyc311_local",
        password=os.environ["NYC311_DB_PASSWORD"],
    )


def collect(table_names: list[str]) -> dict[str, Any]:
    placeholders = ", ".join(["%s"] * len(table_names))
    sql = f"""
        SELECT c.relname AS relation_name,
               pg_table_size(c.oid) AS table_bytes,
               pg_indexes_size(c.oid) AS index_bytes,
               pg_total_relation_size(c.oid) AS total_bytes
        FROM pg_class AS c
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p')
          AND c.relname IN ({placeholders})
        ORDER BY c.relname
    """
    with psycopg.connect(project_conninfo()) as conn, conn.cursor() as cursor:
        cursor.execute(sql, table_names)
        rows = cursor.fetchall()
    return {
        "relations": [
            {
                "relation_name": row[0],
                "table_bytes": row[1],
                "index_bytes": row[2],
                "total_bytes": row[3],
            }
            for row in rows
        ],
        "requested_relations": table_names,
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
    rendered = json.dumps(collect(tables), indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
