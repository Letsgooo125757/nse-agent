"""Command-line entry point: `nse-agent <command>` (or `python -m nse_agent`)."""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, time as dtime
from pathlib import Path

import psycopg

from . import commands, loaders
from .agent import cli as agent_cli
from .web import cli as web_cli
from . import dbcopy
from .agent.chat import MissingApiKey
from .config import NAIROBI_TZ, get_settings
from .db import apply_schema, connect
from .sources import afx, bills as bills_source, csv_files, mansa, rss
from .portfolio import PortfolioError
from .sources.base import SourceError

log = logging.getLogger("nse_agent")

# NSE equities trade 09:30–15:00 EAT, Monday–Friday.
MARKET_CLOSE = dtime(15, 0)


# ---------------------------------------------------------------- commands


def cmd_init_db(args) -> int:
    s = get_settings()
    with connect() as conn:
        apply_schema(conn)
        counts = loaders.seed_reference_data(conn)
        loaders.sync_news_sources(conn, rss.load_feeds(s.feeds_path))
    print("Schema applied. Seeded:", ", ".join(f"{v} {k}" for k, v in counts.items()))
    return 0


def cmd_seed(args) -> int:
    s = get_settings()
    with connect() as conn:
        counts = loaders.seed_reference_data(conn)
        loaders.sync_news_sources(conn, rss.load_feeds(s.feeds_path))
    print("Seeded:", ", ".join(f"{v} {k}" for k, v in counts.items()))
    return 0


def price_warnings(as_of, now: datetime, stale_after_days: int) -> list[str]:
    """Flag snapshots that are too old, or taken before today's close."""
    out = []
    today = now.date()
    if (today - as_of).days > stale_after_days:
        out.append(f"Stale data: source is showing {as_of}, {(today - as_of).days} days old")
    if as_of == today and now.time() < MARKET_CLOSE and now.weekday() < 5:
        out.append("Snapshot taken during trading hours; prices are not final closes — re-run after 15:00 EAT")
    return out


def _top_up_from_afx(batch, s, now: datetime) -> None:
    """Add what Mansa doesn't cover (about 16 securities, and the NASI index) from afx.

    Best effort: afx is blocked from GitHub's servers, so there this quietly does
    nothing. Mansa's prices always win where both have a security.
    """
    try:
        extra = afx.fetch_market(s.afx_base_url, fallback_date=now.date())
    except SourceError as exc:
        print(f"  note: afx not reachable, so securities Mansa doesn't list were not updated ({exc})")
        return
    have = {b.ticker for b in batch.bars}
    added = [b for b in extra.bars if b.ticker not in have]
    batch.bars += added
    batch.indices += extra.indices
    if added:
        print(f"  note: {len(added)} securities Mansa doesn't list were taken from afx (session {extra.as_of})")


def fetch_snapshot(source: str, s, now: datetime):
    """The latest all-securities snapshot from the chosen source.

    "auto" uses Mansa when MANSA_API_KEY is set (it works from GitHub's servers,
    which afx blocks), tops it up from afx where possible, and falls back to afx
    alone if Mansa fails. "mansa" uses Mansa only.
    """
    if source == "afx" or (source == "auto" and not s.mansa_api_key):
        return afx.fetch_market(s.afx_base_url, fallback_date=now.date())
    try:
        batch = mansa.fetch_market(s.mansa_base_url, s.mansa_api_key, fallback_date=now.date())
    except SourceError as exc:
        if source == "mansa":
            raise
        print(f"  Mansa failed ({exc}); trying afx", file=sys.stderr)
        batch = afx.fetch_market(s.afx_base_url, fallback_date=now.date())
        batch.warnings.append(f"Mansa failed, used afx instead: {exc}")
        return batch
    if source == "auto":
        _top_up_from_afx(batch, s, now)
    return batch


def cmd_ingest_prices(args) -> int:
    s = get_settings()
    now = datetime.now(NAIROBI_TZ)
    source = getattr(args, "source", "auto")
    planned = "afx" if source == "afx" or (source == "auto" and not s.mansa_api_key) else mansa.SOURCE
    with connect() as conn, loaders.ingestion_run(conn, "prices", planned) as run:
        batch = fetch_snapshot(source, s, now)  # inside the run, so a failed fetch is logged
        run.warnings += batch.warnings + price_warnings(batch.as_of, now, s.stale_after_days)
        loaders.upsert_prices(conn, batch.bars, run)
        loaders.upsert_indices(conn, batch.indices, run)

        if args.history:  # per-stock history only comes from afx (Mansa's is a paid feature)
            tickers = args.tickers or sorted(b.ticker for b in batch.bars if b.volume)
            for t in tickers:
                try:
                    loaders.upsert_prices(conn, afx.fetch_stock_history(s.afx_base_url, t), run)
                except SourceError as exc:
                    run.warnings.append(f"{t}: {exc}")
                time.sleep(args.delay)  # be polite to a free site
    print(f"Prices as of {batch.as_of} (from {batch.source}): {run.rows_written} rows written")
    for w in run.warnings:
        print("  warning:", w)
    return 0


def cmd_compare_prices(args) -> int:
    """Fetch both sources live and print where they disagree. Writes nothing."""
    s = get_settings()
    now = datetime.now(NAIROBI_TZ)
    a = afx.fetch_market(s.afx_base_url, fallback_date=now.date())
    m = mansa.fetch_market(s.mansa_base_url, s.mansa_api_key, fallback_date=now.date())
    ab = {b.ticker: b for b in a.bars}
    mb = {b.ticker: b for b in m.bars}
    both = sorted(ab.keys() & mb.keys())
    diffs = [(t, ab[t].close, mb[t].close) for t in both if ab[t].close != mb[t].close]
    print(f"afx as of {a.as_of}: {len(ab)} securities. mansa as of {m.as_of}: {len(mb)} securities.")
    print(f"In both: {len(both)}. Same close: {len(both) - len(diffs)}. Different: {len(diffs)}.")
    for t, x, y in diffs:
        print(f"  {t:<6} afx {x:>10}  mansa {y:>10}  ({(y - x) / x * 100:+.2f}%)")
    only_a, only_m = sorted(ab.keys() - mb.keys()), sorted(mb.keys() - ab.keys())
    if only_a:
        print("Only in afx:", ", ".join(only_a))
    if only_m:
        print("Only in mansa:", ", ".join(only_m))
    return 0


def cmd_ingest_news(args) -> int:
    s = get_settings()
    feeds = [f for f in rss.load_feeds(s.feeds_path) if f.enabled]
    if args.source:
        feeds = [f for f in feeds if f.source_code in args.source]
    failures = 0
    with connect() as conn:
        loaders.sync_news_sources(conn, feeds)
        conn.commit()
        tagger = loaders.build_tagger(conn)
        for feed in feeds:
            try:
                with loaders.ingestion_run(conn, "news", feed.source_code) as run:
                    items = rss.fetch_feed(feed)
                    links = loaders.upsert_news(conn, items, tagger, run)
                    conn.execute("UPDATE news_sources SET last_ok_at = now(), last_error = NULL "
                                 "WHERE source_code = %s", (feed.source_code,))
                print(f"{feed.source_code}: {len(items)} items, {run.rows_written} new, {links} ticker links")
            except SourceError as exc:
                failures += 1
                conn.execute("UPDATE news_sources SET last_error = %s WHERE source_code = %s",
                             (str(exc)[:500], feed.source_code))
                conn.commit()
                print(f"{feed.source_code}: FAILED — {exc}", file=sys.stderr)
    return 1 if failures == len(feeds) and feeds else 0


def cmd_check_feeds(args) -> int:
    s = get_settings()
    for feed in rss.load_feeds(s.feeds_path):
        try:
            items = rss.fetch_feed(feed)
            newest = max((i.published_at for i in items if i.published_at), default=None)
            print(f"OK    {feed.source_code:24} {len(items):3} items, newest {newest}")
        except SourceError as exc:
            print(f"FAIL  {feed.source_code:24} {exc}")
    return 0


def _run_import(job: str, path: Path, reader, writer) -> int:
    result = reader(path)
    with connect() as conn, loaders.ingestion_run(conn, job, path.name) as run:
        run.warnings += result.skipped[:20]
        if len(result.skipped) > 20:
            run.warnings.append(f"... and {len(result.skipped) - 20} more skipped lines")
        writer(conn, result.rows, run)
    print(f"{path.name}: {run.rows_written} rows written, {len(result.skipped)} lines skipped")
    for w in run.warnings[:10]:
        print("  warning:", w)
    return 0


def cmd_import_prices(args) -> int:
    return _run_import("import-prices", args.file,
                       lambda p: csv_files.read_prices_csv(p, ticker=args.ticker, source=f"csv:{p.name}"),
                       loaders.upsert_prices)


def cmd_import_financials(args) -> int:
    return _run_import("import-financials", args.file, csv_files.read_financials_csv, loaders.upsert_financials)


def cmd_import_dividends(args) -> int:
    return _run_import("import-dividends", args.file, csv_files.read_dividends_csv, loaders.upsert_dividends)


def cmd_import_macro(args) -> int:
    return _run_import("import-macro", args.file, csv_files.read_macro_csv, loaders.upsert_macro)


def cmd_retag_news(args) -> int:
    with connect() as conn:
        n = loaders.retag_all_news(conn, loaders.build_tagger(conn))
    print(f"Re-tagged all articles: {n} ticker links")
    return 0


def cmd_analyze_news(args) -> int:
    """AI notes for new articles about held/watched companies."""
    from . import news_analysis
    from .agent.chat import MissingApiKey, describe_api_error, make_client
    try:
        client = make_client()
    except MissingApiKey as exc:
        if args.optional:
            print("analyze-news: skipped (no ANTHROPIC_API_KEY set).")
            return 0
        raise
    with connect() as conn:
        res = news_analysis.run(conn, client, days=args.days, limit=args.limit,
                                log=(lambda *_: None) if args.quiet else print)
    print(f"analyze-news: {res.articles_analysed} articles, {res.notes_saved} notes, "
          f"~${res.cost_usd:.4f}" + (f", {res.skipped_over_limit} left for the next run" if res.skipped_over_limit else ""))
    for f in res.failures[:5]:
        print(f"  failed: {f}", file=sys.stderr)
    return 1 if res.failures and not res.articles_analysed else 0


def cmd_import_bills(args) -> int:
    return _run_import("import-bills", args.file, csv_files.read_bills_csv, loaders.upsert_bills)


def cmd_ingest_bills(args) -> int:
    """Fetch bills from Parliament Watch and save new or changed ones."""
    base = get_settings().bills_base_url
    with connect() as conn:
        with loaders.ingestion_run(conn, "bills", bills_source.SOURCE) as run:
            skip = set() if args.all else loaders.settled_bill_refs(conn, bills_source.SOURCE)
            fetched, warnings = bills_source.fetch_bills(base, pages=args.pages, delay=args.delay,
                                                         skip=skip, max_detail=args.limit)
            run.warnings.extend(warnings)
            moved = loaders.upsert_bills(conn, fetched, run)
    print(f"ingest-bills: {len(fetched)} bills fetched, {moved} changed stage"
          + (f", {len(warnings)} warnings" if warnings else ""))
    for w in warnings[:5]:
        print(f"  warning: {w}", file=sys.stderr)
    return 0


def cmd_check_bills(args) -> int:
    """Test the live bill tracker without saving anything."""
    base = get_settings().bills_base_url
    listing = bills_source.fetch_listing(base, pages=1)
    print(f"Listing page OK: {len(listing)} bills found, e.g.")
    for ref, url, title in listing[:3]:
        print(f"  {ref:12} {title[:70] or '(no title on the link)'}")
    ref, url, _ = listing[0]
    b = bills_source.fetch_bill(ref, url)
    print(f"\nFirst bill page ({ref}) parsed as:")
    print(f"  title      {b.title}")
    print(f"  number     {b.bill_no}   house {b.house}   sponsor {b.sponsor}")
    print(f"  status     {b.status} ({b.status_date})   introduced {b.introduced_date}")
    print(f"  stages     {', '.join(f'{n} {d}' for n, d in b.stages) or 'none found'}")
    print(f"  text       {len(b.text or ''):,} characters   pdf {b.pdf_url or 'none'}")
    if not b.text or b.status == "unknown":
        print("\nSome fields were not found, so the site's wording may have changed. "
              "Send me this output and I'll adjust the parser.")
    return 0


def cmd_analyze_bills(args) -> int:
    """AI reading of new bills: summary, sectors and affected listed companies."""
    from . import bill_analysis
    from .agent.chat import MissingApiKey, make_client
    try:
        client = make_client()
    except MissingApiKey:
        if args.optional:
            print("analyze-bills: skipped (no ANTHROPIC_API_KEY set).")
            return 0
        raise
    with connect() as conn:
        res = bill_analysis.run(conn, client, since_year=args.since_year, limit=args.limit,
                                log=(lambda *_: None) if args.quiet else print)
    print(f"analyze-bills: {res.bills_analysed} bills, {res.impacts_saved} company impacts, "
          f"~${res.cost_usd:.4f}" + (f", {res.skipped_over_limit} left for the next run" if res.skipped_over_limit else ""))
    for f in res.failures[:5]:
        print(f"  failed: {f}", file=sys.stderr)
    return 1 if res.failures and not res.bills_analysed else 0


def cmd_bills(args) -> int:
    """List bills, optionally only those that could affect one company."""
    with connect() as conn:
        if args.ticker:
            rows = conn.execute(
                """SELECT b.title, b.status, b.status_date, i.direction, i.confidence, i.mechanism
                   FROM bill_impacts i JOIN bills b ON b.id = i.bill_id
                   WHERE i.ticker = %s ORDER BY b.status_changed_at DESC NULLS LAST""",
                (args.ticker.upper(),)).fetchall()
            for r in rows:
                print(f"{r['status']:15} {r['direction']:8} ({r['confidence']}) {r['title']}\n{'':15} {r['mechanism']}")
            if not rows:
                print(f"No analysed bill is linked to {args.ticker.upper()} yet.")
        else:
            rows = conn.execute(
                """SELECT b.title, b.status, b.status_date,
                          (SELECT count(*) FROM bill_impacts i WHERE i.bill_id = b.id) AS n
                   FROM bills b ORDER BY b.status_changed_at DESC NULLS LAST LIMIT %s""",
                (args.limit,)).fetchall()
            for r in rows:
                print(f"{r['status']:15} {r['status_date'] or '':10} {r['n']:2} companies  {r['title']}")
            if not rows:
                print("No bills yet. Run `nse-agent ingest-bills` (or `import-bills FILE`).")
    return 0


def cmd_daily(args) -> int:
    """What cron runs after market close: prices, then news."""
    rc = 0
    try:
        cmd_ingest_prices(argparse.Namespace(history=False, tickers=None, delay=0))
    except Exception as exc:  # keep going to news even if prices fail
        print(f"prices FAILED — {exc}", file=sys.stderr)
        rc = 1
    rc |= cmd_ingest_news(argparse.Namespace(source=None))
    try:  # legislation is a bonus: never let it fail the run
        cmd_ingest_bills(argparse.Namespace(pages=3, delay=1.0, limit=40, all=False))
        cmd_analyze_bills(argparse.Namespace(since_year=None, limit=None, quiet=True, optional=True))
    except Exception as exc:
        print(f"bills FAILED — {exc}", file=sys.stderr)
    try:  # AI notes on the new articles, if an API key is configured
        cmd_analyze_news(argparse.Namespace(days=3, limit=None, quiet=True, optional=True))
    except Exception as exc:
        print(f"analyze-news FAILED — {exc}", file=sys.stderr)
    # then alerts for every profile
    with connect() as conn:
        pids = [r["id"] for r in conn.execute("SELECT id FROM investor_profiles ORDER BY id")]
    for pid in pids:
        commands.cmd_alerts_run(argparse.Namespace(profile=pid, date=None))
    return rc


def cmd_status(args) -> int:
    url = get_settings().database_url
    print(f"database             {'embedded (' + str(get_settings().pgdata_dir) + ')' if url == 'embedded' else url.split('@')[-1]}")
    with connect() as conn:
        counts = conn.execute("""
            SELECT (SELECT count(*) FROM companies)            AS companies,
                   (SELECT count(*) FROM daily_prices)         AS price_rows,
                   (SELECT max(trade_date) FROM daily_prices)  AS latest_price_date,
                   (SELECT count(*) FROM news_articles)        AS articles,
                   (SELECT count(*) FROM news_ticker_links)    AS ticker_links,
                   (SELECT count(*) FROM financial_statements) AS financial_rows,
                   (SELECT count(*) FROM macro_observations)   AS macro_rows
        """).fetchone()
        for k, v in counts.items():
            print(f"{k:20} {v}")
        print("\nLast run per job/source:")
        for r in conn.execute("SELECT * FROM v_pipeline_health ORDER BY job, source"):
            print(f"  {r['job']:18} {r['source']:24} {r['status']:8} "
                  f"{r['started_at']:%Y-%m-%d %H:%M}  wrote {r['rows_written']}"
                  + (f"  ERROR {r['error']}" if r["error"] else "")
                  + (f"  ({len(r['warnings'])} warnings)" if r["warnings"] else ""))
    return 0


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nse-agent", description="NSE investment research copilot")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create tables/views and load reference data").set_defaults(func=cmd_init_db)
    sub.add_parser("seed", help="reload companies, sectors, macro series, feeds").set_defaults(func=cmd_seed)

    sp = sub.add_parser("ingest-prices", help="fetch the latest NSE price snapshot")
    sp.add_argument("--history", action="store_true", help="also backfill recent days per stock")
    sp.add_argument("--tickers", nargs="*", help="limit --history to these tickers")
    sp.add_argument("--delay", type=float, default=1.0, help="seconds between per-stock requests")
    sp.add_argument("--source", choices=["auto", "mansa", "afx"], default="auto",
                    help="auto = Mansa if MANSA_API_KEY is set (falls back to afx), else afx")
    sp.set_defaults(func=cmd_ingest_prices)

    sub.add_parser("compare-prices", help="compare live afx and Mansa closes (writes nothing)"
                   ).set_defaults(func=cmd_compare_prices)

    sp = sub.add_parser("ingest-news", help="fetch RSS feeds and tag articles")
    sp.add_argument("--source", nargs="*", help="only these source_codes")
    sp.set_defaults(func=cmd_ingest_news)

    sub.add_parser("check-feeds", help="test every configured feed without saving").set_defaults(func=cmd_check_feeds)

    for name, func, helptext in [
        ("import-prices", cmd_import_prices, "load historical prices from CSV"),
        ("import-financials", cmd_import_financials, "load annual/interim results from CSV"),
        ("import-dividends", cmd_import_dividends, "load dividend history from CSV"),
        ("import-macro", cmd_import_macro, "load macro series (CBR, T-bills, FX) from CSV"),
    ]:
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("file", type=Path)
        if name == "import-prices":
            sp.add_argument("--ticker", help="ticker for single-stock files without a ticker column")
        sp.set_defaults(func=func)

    sub.add_parser("retag-news", help="re-run ticker/topic tagging on stored news").set_defaults(func=cmd_retag_news)
    commands.register(sub)
    sp = sub.add_parser("analyze-news", help="AI 'why this matters' notes on news about your companies")
    sp.add_argument("--days", type=int, default=3, help="look back this many days (default 3)")
    sp.add_argument("--limit", type=int, help="max articles this run (default NEWS_ANALYSIS_LIMIT or 40)")
    sp.add_argument("--quiet", action="store_true")
    sp.add_argument("--optional", action="store_true", help="exit quietly if no API key is set")
    sp.set_defaults(func=cmd_analyze_news)
    sp = sub.add_parser("ingest-bills", help="fetch bills before Parliament (Parliament Watch) and save them")
    sp.add_argument("--pages", type=int, default=3, help="listing pages to read (default 3)")
    sp.add_argument("--limit", type=int, default=40, help="max bill pages to fetch per run (default 40)")
    sp.add_argument("--delay", type=float, default=1.0, help="seconds between requests (default 1)")
    sp.add_argument("--all", action="store_true", help="also re-fetch bills that are already settled")
    sp.set_defaults(func=cmd_ingest_bills)
    sub.add_parser("check-bills", help="test the live bill tracker without saving").set_defaults(func=cmd_check_bills)
    sp = sub.add_parser("import-bills", help="load bills from a CSV (when the tracker can't be read)")
    sp.add_argument("file", type=Path)
    sp.set_defaults(func=cmd_import_bills)
    sp = sub.add_parser("analyze-bills", help="AI reading of bills: sectors and affected companies")
    sp.add_argument("--since-year", type=int, help="ignore bills older than this year (default: last year)")
    sp.add_argument("--limit", type=int, help="max bills this run (default BILLS_ANALYSIS_LIMIT or 12)")
    sp.add_argument("--quiet", action="store_true")
    sp.add_argument("--optional", action="store_true", help="exit quietly if no API key is set")
    sp.set_defaults(func=cmd_analyze_bills)
    sp = sub.add_parser("bills", help="list bills, or those that could affect one company")
    sp.add_argument("--ticker", help="only bills linked to this company")
    sp.add_argument("--limit", type=int, default=20)
    sp.set_defaults(func=cmd_bills)
    agent_cli.register(sub)
    web_cli.register(sub)
    dbcopy.register(sub)
    sub.add_parser("daily", help="prices + news + bills + alerts (schedule this after 15:00 EAT)").set_defaults(func=cmd_daily)
    sub.add_parser("status", help="row counts and last run of each job").set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        return args.func(args)
    except MissingApiKey as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    except psycopg.errors.UndefinedTable:
        print("error: the database isn't set up yet. Run `nse-agent init-db` first.", file=sys.stderr)
        return 3
    except psycopg.OperationalError as exc:
        print(f"error: can't reach the database ({str(exc).splitlines()[0]}).\n"
              "  - No Docker? Set DATABASE_URL=embedded in your .env file (stores data in .pgdata/).\n"
              "  - Using Docker? Start Docker Desktop, then run `docker compose up -d`.",
              file=sys.stderr)
        return 3
    except (SourceError, csv_files.CsvFormatError, PortfolioError, LookupError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
