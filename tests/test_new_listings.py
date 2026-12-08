"""Securities added after the first release: the Dangote GDR (DNTE) and the WSA Banking ETF (WSAB)."""
from __future__ import annotations

from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from nse_agent import cli
from nse_agent.db import apply_schema, connect

ROOT = Path(__file__).parents[1]


def q(url, sql, *params):
    with psycopg.connect(url, row_factory=dict_row) as c:
        return c.execute(sql, params or None).fetchall()


def test_new_securities_are_seeded_with_their_types(db):
    rows = {r["ticker"]: r for r in q(db, "SELECT * FROM companies WHERE ticker IN ('DNTE','WSAB')")}
    assert rows["DNTE"]["security_type"] == "gdr" and rows["DNTE"]["sector_code"] == "ENERGY"
    assert rows["WSAB"]["security_type"] == "etf" and rows["WSAB"]["sector_code"] == "ETF"
    assert all(r["is_active"] for r in rows.values())


def test_an_older_database_gets_the_wider_security_type_list(db):
    """Neon already holds the old CHECK; init-db must widen it, repeatably."""
    with psycopg.connect(db, autocommit=True) as c:
        c.execute("ALTER TABLE companies DROP CONSTRAINT companies_security_type_check")
        c.execute("ALTER TABLE companies DROP CONSTRAINT companies_market_segment_check")
        c.execute("DELETE FROM companies WHERE security_type = 'gdr'")
        c.execute("ALTER TABLE companies ADD CONSTRAINT companies_market_segment_check "
                  "CHECK (market_segment IN ('MIMS','AIMS','GEMS','REIT','ETF','PREF'))")
        c.execute("ALTER TABLE companies ADD CONSTRAINT companies_security_type_check "
                  "CHECK (security_type IN ('equity','preference','reit','etf'))")
    for _ in range(2):
        with connect(db) as conn:
            apply_schema(conn)
    with psycopg.connect(db, autocommit=True) as c:
        c.execute("INSERT INTO companies(ticker, name, security_type) VALUES ('ZZGDR', 'Test GDR', 'gdr')")
        c.execute("UPDATE companies SET market_segment = 'GDR' WHERE ticker = 'ZZGDR'")
    assert q(db, "SELECT 1 FROM companies WHERE ticker = 'ZZGDR'")


def test_dangote_dividend_loads_as_upcoming(db, capsys):
    assert cli.main(["import-dividends", str(ROOT / "data/fundamentals/dividends_2026-12.csv")]) == 0
    row = q(db, "SELECT * FROM corporate_actions WHERE ticker = 'DNTE'")[0]
    assert float(row["amount_per_share"]) == 1.53 and str(row["book_closure_date"]) == "2027-01-22"
