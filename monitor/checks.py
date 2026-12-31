"""
Step 2: run the SQL checks on the feed and turn the flagged rows into a list of problems.

This file is given the feed and the approved fixes, nothing else. It does not know where the answer file is.
"""
from datetime import timedelta
from pathlib import Path

import duckdb
import pandas as pd

SQL = Path(__file__).parent / "sql"
MARKETS = ["DE", "AT", "FR", "NL", "UK", "SE"]
EVENTS = ["view_item", "add_to_cart", "begin_checkout", "purchase", "quote_request"]
# Order matters: a dead event is also a "drop", so the first check to flag a market and event keeps it.
VOLUME_CHECKS = ["01_missing_events", "02_sudden_drops", "03_seven_day_drops"]


def connect(feed_path, run_date, fixes=()):
    """Load the feed and the approved fixes into an in-memory DuckDB database."""
    con = duckdb.connect()
    con.execute("CREATE TABLE raw_events AS SELECT * REPLACE (event_date::DATE AS event_date) FROM read_parquet(?)",
                [str(feed_path)])
    con.execute(f"SET VARIABLE run_date = DATE '{run_date:%Y-%m-%d}'")
    con.execute("CREATE TABLE expected_markets (market VARCHAR)")
    con.execute("CREATE TABLE expected_events (event_name VARCHAR)")
    con.executemany("INSERT INTO expected_markets VALUES (?)", [[m] for m in MARKETS])
    con.executemany("INSERT INTO expected_events VALUES (?)", [[e] for e in EVENTS])
    con.execute("CREATE TABLE fix_duplicates (transaction_id VARCHAR PRIMARY KEY)")
    con.execute("CREATE TABLE fix_outages (market VARCHAR, event_name VARCHAR, start_date DATE, end_date DATE)")
    con.execute("""CREATE TABLE fix_utms (market VARCHAR, old_source VARCHAR, old_medium VARCHAR, old_campaign VARCHAR,
                                          new_source VARCHAR, new_medium VARCHAR, new_campaign VARCHAR)""")
    for fix in fixes:
        if fix["type"] == "remove_duplicates":
            con.executemany("INSERT OR IGNORE INTO fix_duplicates VALUES (?)", [[t] for t in fix["transaction_ids"]])
        elif fix["type"] == "mark_outage":
            con.execute("INSERT INTO fix_outages VALUES (?, ?, ?, ?)",
                        [fix["market"], fix["event"], fix["start"], fix["end"]])
        elif fix["type"] == "map_utm":
            con.execute("INSERT INTO fix_utms VALUES (?, ?, ?, ?, ?, ?, ?)", [fix["market"], *fix["old"], *fix["new"]])
    con.execute((SQL / "00_apply_fixes.sql").read_text(encoding="utf-8"))
    return con


def _rows(con, name):
    cursor = con.execute((SQL / f"{name}.sql").read_text(encoding="utf-8"))
    columns = [c[0] for c in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def run_checks(feed_path, run_date, fixes=()):
    """Return one dictionary per problem. The fingerprint identifies the same problem on another day."""
    con = connect(feed_path, run_date, fixes)
    problems, seen = [], set()

    for check in VOLUME_CHECKS:
        rows = [r for r in _rows(con, check) if (r["event_name"], r["market"]) not in seen]
        for event in EVENTS:
            hits = [r for r in rows if r["event_name"] == event]
            seen |= {(event, r["market"]) for r in hits}
            if len(hits) == len(MARKETS):        # every market at once is one problem, not six
                hits = [{"market": "ALL", "event_name": event, "days": hits[0]["days"],
                         "actual": sum(r["actual"] for r in hits), "expected": sum(r["expected"] for r in hits)}]
            for r in hits:
                span = 7 if check == "03_seven_day_drops" else 1
                problems.append({
                    "check": check, "family": "volume", "market": r["market"], "event": event,
                    "fingerprint": f"volume:{event}:{r['market']}", "date": run_date.isoformat(),
                    "actual": int(r["actual"]), "expected": float(r["expected"]), "days": r["days"],
                    "start": (run_date - timedelta(days=span - 1)).isoformat()})

    for r in _rows(con, "04_duplicate_transactions"):
        problems.append({
            "check": "04_duplicate_transactions", "family": "duplicate", "market": r["market"], "event": "purchase",
            "fingerprint": f"duplicate:purchase:{r['market']}", "date": run_date.isoformat(),
            "extra_rows": r["extra_rows"], "extra_value_eur": float(r["extra_value_eur"]),
            "transaction_ids": r["transaction_ids"]})

    for r in _rows(con, "05_broken_utms"):
        utm = [r["utm_source"], r["utm_medium"], r["utm_campaign"]]
        problems.append({
            "check": "05_broken_utms", "family": "utm", "market": r["market"], "event": "*",
            "fingerprint": f"utm:{r['market']}:" + "|".join(v or "(empty)" for v in utm), "date": run_date.isoformat(),
            "utm": utm, "rows_affected": r["rows_affected"], "problem": r["problem"]})
    con.close()
    return problems


def write_feed(events: pd.DataFrame, path):
    con = duckdb.connect()
    con.register("events", events)
    con.execute(f"COPY events TO '{Path(path).as_posix()}' (FORMAT PARQUET)")
    con.close()
