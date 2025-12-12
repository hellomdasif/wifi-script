#!/usr/bin/env python3
"""
Lightweight backup helper for account tables.
Creates a SQLite copy of the configured table with a timestamped filename.
"""

import datetime as dt
import sqlite3
from pathlib import Path
from typing import List, Sequence

from psycopg2 import sql
from psycopg2.extras import RealDictCursor

from db_config import get_pg_connection, get_pg_params

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _ist_slug() -> str:
    now = dt.datetime.now(tz=IST)
    slug = now.strftime("%Y%m%d-%H%M%S")
    return slug


def _fetch_all(schema: str, table: str) -> tuple[List[dict], Sequence[str]]:
    tbl = sql.Identifier(schema, table)
    query = sql.SQL("SELECT * FROM {}").format(tbl)
    with get_pg_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query)
        rows = cur.fetchall()
        columns = [desc.name for desc in cur.description]
    return rows, columns


def backup_to_sqlite(label: str = "backup") -> int:
    cfg = get_pg_params()
    table = cfg.get("table", "users")
    schema = cfg.get("schema", "public")

    rows, columns = _fetch_all(schema, table)

    out_path = Path(f"{label}-{_ist_slug()}.db")
    if out_path.exists():
        out_path.unlink()

    conn = sqlite3.connect(out_path)
    try:
        cols_sql = ", ".join(f'"{col}" TEXT' for col in columns)
        conn.execute(f'CREATE TABLE "{table}" ({cols_sql});')
        placeholders = ", ".join(["?"] * len(columns))
        insert_sql = f'INSERT INTO "{table}" ({", ".join(f"""\"{c}\"""" for c in columns)}) VALUES ({placeholders});'
        data = [[row.get(col) for col in columns] for row in rows]
        conn.executemany(insert_sql, data)
        conn.commit()
        return len(rows)
    finally:
        conn.close()


if __name__ == "__main__":
    count = backup_to_sqlite()
    print(f"Backup complete: {count} rows")
