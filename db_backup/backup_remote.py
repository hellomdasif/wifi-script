#!/usr/bin/env python3
"""
Backup remote Postgres tables to local SQLite files with IST timestamped filenames.

Usage:
  python3 backup_remote.py                           # backup default table from config
  python3 backup_remote.py --table users             # backup a single table
  python3 backup_remote.py --all-tables              # backup every table in the schema
  python3 backup_remote.py --schema public           # choose schema (default: from config)
"""

import argparse
import datetime as dt
import sqlite3
import sys
from pathlib import Path
from typing import List, Sequence

from psycopg2 import sql
from psycopg2.extras import RealDictCursor

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db_config import get_pg_connection, get_pg_params


IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def ist_timestamp_slug(now: dt.datetime | None = None) -> str:
    """Return slug like 12dec-09-55pm (IST)."""
    now = now or dt.datetime.now(tz=IST)
    slug = now.strftime("%d%b-%I-%M%p").lower()
    # Drop leading zero on hour for friendlier names
    slug = slug.replace("-0", "-")
    return slug


def list_tables(schema: str, include_views: bool = True) -> List[str]:
    """List tables (and optionally views) in the given schema."""
    query = sql.SQL(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = %s
          AND table_type IN ({types})
        ORDER BY table_name
        """
    ).format(
        types=sql.SQL(", ").join(
            sql.Literal("BASE TABLE" if not include_views else t)
            for t in (["BASE TABLE", "VIEW"] if include_views else ["BASE TABLE"])
        )
    )
    with get_pg_connection() as conn, conn.cursor() as cur:
        cur.execute(query, (schema,))
        return [r[0] for r in cur.fetchall()]


def fetch_rows(schema: str, table: str) -> tuple[List[dict], Sequence[str]]:
    """Fetch all rows and column order from the remote table."""
    tbl = sql.Identifier(schema, table)
    query = sql.SQL("SELECT * FROM {}").format(tbl)

    with get_pg_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query)
        rows = cur.fetchall()
        columns = [desc.name for desc in cur.description]
    return rows, columns


def export_table(conn: sqlite3.Connection, rows: List[dict], columns: Sequence[str], table: str) -> int:
    """Write rows to an existing SQLite DB (all columns as TEXT for simplicity)."""
    cols_sql = ", ".join(f'"{col}" TEXT' for col in columns)
    conn.execute(f'CREATE TABLE "{table}" ({cols_sql});')
    placeholders = ", ".join(["?"] * len(columns))
    insert_sql = f'INSERT INTO "{table}" ({", ".join(f"""\"{c}\"""" for c in columns)}) VALUES ({placeholders});'
    data = [[row.get(col) for col in columns] for row in rows]
    conn.executemany(insert_sql, data)
    return len(rows)


def main() -> None:
    cfg = get_pg_params()

    parser = argparse.ArgumentParser(description="Backup remote Postgres table(s) to local SQLite with IST timestamped filename.")
    parser.add_argument("--table", default=cfg.get("table", "users"), help="Table to backup (default from config)")
    parser.add_argument("--schema", default=cfg.get("schema", "public"), help="Schema name (default: public)")
    parser.add_argument("--all-tables", action="store_true", default=True, help="Backup all tables (and views) in the schema")
    args = parser.parse_args()

    tables: List[str]
    if args.all_tables:
        tables = list_tables(args.schema, include_views=True)
        if not tables:
            print(f"[!] No tables found in schema '{args.schema}'")
            return
        print(f"[→] Backing up all tables in {args.schema}: {len(tables)} found")
    else:
        tables = [args.table]
        print(f"[→] Backing up table {args.schema}.{args.table}")

    ts_slug = ist_timestamp_slug()
    base_dir = Path(__file__).resolve().parent
    # Single consolidated DB when backing up multiple tables; otherwise keep per-table naming.
    if args.all_tables or len(tables) > 1:
        out_path = base_dir / f"{ts_slug}-backup.db"
    else:
        out_path = base_dir / f"{ts_slug}-{tables[0]}.db"

    if out_path.exists():
        out_path.unlink()
    conn = sqlite3.connect(out_path)

    try:
        for tbl_name in tables:
            rows, columns = fetch_rows(args.schema, tbl_name)
            print(f"  [⋯] {tbl_name}: rows={len(rows)}, cols={len(columns)}")
            written = export_table(conn, rows, columns, tbl_name)
            print(f"  [✔] Saved {written} rows to {out_path} (table {tbl_name})")
        conn.commit()
    finally:
        conn.close()

    print(f"[✅] Backup run complete: {out_path}")


if __name__ == "__main__":
    main()
