"""
List expired leases per client_id in the remote Postgres accounts DB.

Usage:
  python3 4-list_expired_leases.py
  python3 4-list_expired_leases.py --table users --schema public
"""

import argparse
import datetime as dt
from collections import Counter, defaultdict
from typing import Optional

from psycopg2 import sql
from psycopg2.extras import RealDictCursor

from db_config import get_pg_connection, get_pg_params


DB_PARAMS = get_pg_params()
DEFAULT_TABLE = DB_PARAMS.get("table", "users")
DEFAULT_SCHEMA = DB_PARAMS.get("schema", "public")


def expired_counts(
    table: str, schema: str
) -> tuple[
    Counter[Optional[str]],
    list[str],
    list[tuple[Optional[str], float, str, dt.datetime]],
    int,
    int,
    list[tuple[Optional[int], Optional[str]]],
]:
    """Return lease stats.

    Returns:
      counts: Counter of expired leases per client_id
      bad_rows: parse errors
      hours_list: per-row (client_id, hours_to_expiry, status, lease_expires_at)
      total_accounts: total rows in table
      yet_to_lease: rows with lease_expires_at IS NULL
      tokenless_rows: list of (uid, client_id) with missing token
    """
    now = dt.datetime.now(dt.timezone.utc)
    bad_rows: list[str] = []
    counts: Counter[Optional[str]] = Counter()
    hours_list: list[tuple[Optional[str], float, str, dt.datetime]] = []
    tokenless_rows: list[tuple[Optional[int], Optional[str]]] = []

    tbl = sql.Identifier(schema, table)
    with get_pg_connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql.SQL("SELECT COUNT(*) AS c FROM {}").format(tbl))
        total_accounts = cur.fetchone()["c"]

        cur.execute(
            sql.SQL(
                "SELECT COUNT(*) AS c FROM {} WHERE lease_expires_at IS NULL"
            ).format(tbl)
        )
        yet_to_lease = cur.fetchone()["c"]

        cur.execute(
            sql.SQL(
                "SELECT uid, client_id FROM {} WHERE token IS NULL OR token = ''"
            ).format(tbl)
        )
        tokenless_rows = [
            (row["uid"], row["client_id"]) for row in cur.fetchall()
        ]

        cur.execute(
            sql.SQL(
                "SELECT client_id, lease_expires_at FROM {} WHERE lease_expires_at IS NOT NULL"
            ).format(tbl)
        )
        for row in cur.fetchall():
            client_id = row.get("client_id")
            ts = row.get("lease_expires_at")
            try:
                parsed = dt.datetime.fromisoformat(ts)
            except Exception as err:  # keep going on parse errors
                bad_rows.append(f"{client_id or 'NULL'}|{ts}|{err}")
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            hours_to_expiry = (parsed - now).total_seconds() / 3600.0
            status = "expired" if parsed < now else "active"
            hours_list.append((client_id, hours_to_expiry, status, parsed))
            if parsed < now:
                counts[client_id] += 1

    return (
        counts,
        bad_rows,
        hours_list,
        total_accounts,
        yet_to_lease,
        tokenless_rows,
    )


def main() -> None:
    ist_tz = dt.timezone(dt.timedelta(hours=5, minutes=30))

    def format_ist(ts: Optional[dt.datetime]) -> str:
        if ts is None:
            return "-"
        return ts.astimezone(ist_tz).strftime("%I:%M:%S %p IST")

    parser = argparse.ArgumentParser(description="Show hours until expiry per client_id (Postgres).")
    parser.add_argument("--table", default=DEFAULT_TABLE, help="Table/view to read (default from config)")
    parser.add_argument("--schema", default=DEFAULT_SCHEMA, help="Schema name (default: public)")
    args = parser.parse_args()

    counts, bad, hours_list, total_accounts, yet_to_lease, tokenless_rows = expired_counts(
        args.table, args.schema
    )
    total_rows = len(hours_list) + len(bad)
    expired_total = sum(counts.values())
    active_total = len(hours_list) - expired_total
    at_lease = total_accounts - yet_to_lease

    # Aggregate to the earliest expiry (smallest hours_left) per client_id.
    client_min_hours: dict[Optional[str], float] = defaultdict(lambda: float("inf"))
    client_earliest_expiry: dict[Optional[str], dt.datetime] = {}
    client_row_counts: Counter[Optional[str]] = Counter()
    for cid, hours_left, _, parsed in hours_list:
        if hours_left < client_min_hours[cid]:
            client_min_hours[cid] = hours_left
            client_earliest_expiry[cid] = parsed
        client_row_counts[cid] += 1

    print("=== Lease Summary ===")
    print(f"{'Total accounts':28s}: {total_accounts}")
    print(f"{'At lease (has lease_expires_at)':28s}: {at_lease}")
    print(f"{'Expired leases':28s}: {expired_total}")
    print(f"{'Active leases':28s}: {active_total}")
    print(f"{'Yet to lease (lease_expires_at is NULL)':28s}: {yet_to_lease}")
    print(f"{'Accounts without token':28s}: {len(tokenless_rows)}")
    print(
        f"{'Rows scanned':28s}: {total_rows} "
        f"(parsed: {len(hours_list)}, parse_errors: {len(bad)})"
    )

    print("\n=== Client earliest expiry ===")
    print(f"{'Client':40s} {'Count':>7s} {'Hours':>10s} {'Expiry (IST)':>22s}")
    print("-" * 86)
    for cid, hours_left in sorted(client_min_hours.items(), key=lambda row: row[1]):
        label = cid if cid is not None else "NULL"
        cnt = client_row_counts.get(cid, 0)
        expiry_ts = client_earliest_expiry.get(cid)
        print(f"{label:40s} {cnt:7d} {hours_left:10.2f} {format_ist(expiry_ts):>22s}")

    print("\n=== Expired leases by client_id (count) ===")
    for cid, cnt in counts.most_common():
        label = cid if cid is not None else "NULL"
        print(f"{label}\t{cnt}")

    if bad:
        print("\nRows skipped due to parse errors (client|timestamp|error):")
        for row in bad:
            print(row)

if __name__ == "__main__":
    main()
