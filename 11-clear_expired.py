#!/usr/bin/env python3
"""
Clear lease fields for rows whose leases are already expired in Postgres.

Usage:
  python3 10-clear_expired.py            # prompts before clearing
  python3 10-clear_expired.py --yes      # skip prompt
  python3 10-clear_expired.py --table users --schema public
"""

import argparse
import datetime as dt
from typing import List, Tuple

from psycopg2 import sql

from db_config import get_pg_connection, get_pg_params

DB_PARAMS = get_pg_params()
DEFAULT_TABLE = DB_PARAMS.get("table", "users")
DEFAULT_SCHEMA = DB_PARAMS.get("schema", "public")
LEASE_COL = DB_PARAMS.get("lease_column", "leased_at")
LEASE_EXPIRES_COL = DB_PARAMS.get("lease_expires_at_column", "lease_expires_at")


def load_expired_uids(table: str, schema: str) -> Tuple[List[int], List[str]]:
    """Return list of uids whose lease_expires_at is in the past."""
    now = dt.datetime.now(dt.timezone.utc)
    expired_uids: List[int] = []
    parse_errors: List[str] = []

    tbl = sql.Identifier(schema, table)
    query = sql.SQL(
        "SELECT uid, {lease_expires} FROM {} WHERE {lease_expires} IS NOT NULL"
    ).format(
        tbl,
        lease_expires=sql.Identifier(LEASE_EXPIRES_COL),
    )

    with get_pg_connection() as conn, conn.cursor() as cur:
        cur.execute(query)
        for uid, ts in cur.fetchall():
            try:
                parsed = dt.datetime.fromisoformat(ts)
            except Exception as err:
                parse_errors.append(f"{uid}|{ts}|{err}")
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            if parsed < now:
                expired_uids.append(int(uid))

    return expired_uids, parse_errors


def clear_expired(table: str, schema: str, uids: List[int]) -> int:
    """Null out lease fields (but keep tokens) for provided uids."""
    if not uids:
        return 0

    tbl = sql.Identifier(schema, table)
    update_sql = sql.SQL(
        """
        UPDATE {}
        SET {lease_col} = NULL,
            {lease_expires} = NULL
        WHERE uid = ANY(%s)
        """
    ).format(
        tbl,
        lease_col=sql.Identifier(LEASE_COL),
        lease_expires=sql.Identifier(LEASE_EXPIRES_COL),
    )

    with get_pg_connection() as conn, conn.cursor() as cur:
        cur.execute(update_sql, (uids,))
        updated = cur.rowcount
        conn.commit()
        return updated


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Clear lease fields for rows whose leases are already expired (tokens untouched)."
    )
    parser.add_argument("--table", default=DEFAULT_TABLE, help="Table/view to update (default from config)")
    parser.add_argument("--schema", default=DEFAULT_SCHEMA, help="Schema name (default: public)")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Proceed without confirmation prompt",
    )
    args = parser.parse_args()

    uids, parse_errors = load_expired_uids(args.table, args.schema)
    print(f"Expired rows detected in {args.table}: {len(uids)}")
    if parse_errors:
        print("Rows skipped due to parse errors (uid|timestamp|error):")
        for row in parse_errors:
            print(row)

    if not uids:
        return

    if not args.yes:
        proceed = input("Clear lease fields (keep tokens) for these rows? [y/N]: ").strip().lower()
        if proceed != "y":
            print("Aborted; no rows updated.")
            return

    updated = clear_expired(args.table, args.schema, uids)
    print(f"Rows cleared: {updated}")


if __name__ == "__main__":
    main()
