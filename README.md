# NSE Investment Copilot

A personal research assistant for investing on the Nairobi Securities Exchange.

- **Phase 1, data:** prices, news, fundamentals and macro data in PostgreSQL.
- **Phase 2, you:** a risk profile, a rules-based plan for each month's
  money, a portfolio tracker with real NSE fees, and alerts.
- **Phase 3, the assistant:** `nse-agent chat`, which answers questions using
  the data above through read-only tools, with dates on every figure.
- **Phase 4, the web app:** a password-protected dashboard with the assistant
  built in, deployable for $0/month ([DEPLOY.md](DEPLOY.md)).

![Overview: price board, this month's plan, wealth, holdings, alerts and dividends](docs/screenshots/overview.png)

<sub>Screenshots use demo prices and a demo portfolio.</sub>

```
            ┌───────────────┐   ┌──────────────┐   ┌────────────────┐
 sources →  │ Mansa / afx   │   │ RSS feeds    │   │ CSV imports    │
            │ market + per- │   │ local/global │   │ history, FY    │
            │ stock pages   │   │ news         │   │ results, divs, │
            └──────┬────────┘   └──────┬───────┘   │ macro          │
                   │ PriceBatch        │ NewsItem  └──────┬─────────┘
                   ▼                   ▼                  ▼
            ┌──────────────────────────────────────────────────────┐
 loaders →  │ idempotent upserts · ticker & topic tagging · run log│
            └──────────────────────────┬───────────────────────────┘
                                       ▼
            ┌──────────────────────────────────────────────────────┐
 Postgres → │ companies · daily_prices · index_values ·            │
            │ financial_statements · corporate_actions ·           │
            │ news_articles · news_ticker_links · macro_* ·        │
            │ ingestion_runs · investor_profiles · transactions ·  │
            │ other_holdings · watchlist · price_alert_rules ·     │
            │ allocation_targets · alerts                          │
            │ views: v_latest_prices, v_valuation,                 │
            │        v_upcoming_dividends, v_ticker_news,          │
            │        v_pipeline_health                             │
            └──────────────────────────────────────────────────────┘
                                       ▲
          Phase 2: profile → plan · portfolio · alerts (commands below)
          Phase 3: agent tools query the same tables and views
```

## Quick start

Requirements: Python 3.10+. Docker is optional.

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env                 # then put your email in HTTP_USER_AGENT

nse-agent init-db                    # tables, views, 76 securities, sectors, macro series
nse-agent check-feeds                # confirm each news feed works from your network
nse-agent ingest-prices --history    # today's snapshot + ~10 days' history per traded stock
nse-agent ingest-news
nse-agent status                     # row counts + last run of every job
```

**Where the data lives:**

- **Default (`DATABASE_URL=embedded`):** a private PostgreSQL stored in
  `.pgdata/` inside the project. It starts automatically for each command
  and needs no Docker. `.pgdata/` is git-ignored. Back it up by copying the
  folder while no command is running.
- **Docker:** run `docker compose up -d` and set
  `DATABASE_URL=postgresql://nse:nse@localhost:5432/nse` in `.env`. You'll
  need this later for `pgvector` semantic search.

## Commands

| Command | What it does |
|---|---|
| `init-db` | Creates or updates the schema and loads reference data. Safe to re-run. |
| `seed` | Reloads `nse_agent/data/*.csv` after you edit companies or aliases. |
| `ingest-prices [--source auto\|mansa\|afx] [--history] [--tickers ..]` | Fetches the price snapshot for all listings. `auto` (default) uses Mansa when `MANSA_API_KEY` is set, adds the securities and NASI index Mansa lacks from afx when afx is reachable, and falls back to afx alone if Mansa fails. `--history` also backfills recent days per stock from afx. |
| `compare-prices` | Fetches afx and Mansa live and prints where their closes differ. Writes nothing. |
| `ingest-news [--source ..]` | Pulls the RSS feeds, dedupes by URL, and tags each article with tickers and topics. |
| `check-feeds` | Tests every feed without saving anything. |
| `import-prices FILE [--ticker X]` | Loads historical prices from CSV. Flexible headers (`Date`/`trade_date`, `Close`/`Price`, ...). |
| `import-financials FILE` | Loads annual and interim results. Feeds `v_valuation` (P/E, yield, ROE, payout). |
| `import-dividends FILE` | Loads dividend history. Feeds `v_upcoming_dividends`. |
| `import-macro FILE` | Loads CBK rate, T-bill yields, USD/KES, inflation, Brent and the Fed rate. |
| `retag-news` | Re-runs tagging over all stored news after you change aliases. |
| `analyze-news [--days 3] [--limit N]` | AI notes: one "why this matters" sentence and a positive, negative or neutral rating per article and company you hold or watch. |
| `ingest-bills [--pages 3] [--limit 40]` | Fetches bills before the Parliament of Kenya from Parliament Watch (Mzalendo): number, sponsor, stage, dated stages and the bill text. Settled bills (assented, lapsed, withdrawn) aren't fetched again. |
| `check-bills` | Tests the live bill tracker and prints what it parsed, saving nothing. Run this first if `ingest-bills` finds nothing. |
| `import-bills FILE` | Loads bills from a CSV (title and status required) when the tracker can't be read. |
| `analyze-bills [--limit N] [--since-year Y]` | AI reading of each new or changed bill: summary, sectors and which listed companies it could affect. |
| `bills [--ticker T]` | Lists bills, or those linked to one company. |
| `daily` | Runs `ingest-prices`, `ingest-news`, `analyze-news` and the two bills steps (if a key is set), then `alerts run` for every profile. This is the command to schedule. |
| `status` | Shows data counts and pipeline health. |

Header-only CSV templates are in `templates/`. Enter amounts in full KES, not
KES '000 as many annual reports show them.

## Phase 2: your profile, plan, portfolio and alerts

```bash
nse-agent profile create                 # 5 money questions + 7 risk questions
nse-agent plan                           # what to do with this month's money, and why
nse-agent holding set money_market "CIC MMF" 30000 --yield-pct 13
nse-agent buy SCOM 1000 15.50            # fees estimated; add --fees X from your contract note
nse-agent dividend SCOM 0.65             # shares held + 5% withholding tax worked out for you
nse-agent portfolio                      # holdings, gains, dividends, sector split, total wealth
nse-agent watch EQTY KCB
nse-agent alert-rule add SCOM below 14
nse-agent alerts run                     # then: alerts list / alerts ack all
```

| Command | What it does |
|---|---|
| `profile create [--from-file F] [--update ID]` / `show` / `list` | Questionnaire, or a JSON file (`templates/profile.json`). |
| `plan` | Priorities plus a target mix, and where this month's money goes. Saves targets for drift alerts. |
| `buy` / `sell TICKER QTY PRICE [--date] [--fees]` | Records a trade. Blocks selling shares you don't have. |
| `dividend TICKER DPS [--shares] [--tax]` | Records dividend income, gross and net. |
| `bonus TICKER NEW OLD` | Records a bonus issue, e.g. `bonus KCB 1 10` for 1 new share per 10 held. |
| `import-transactions FILE` | Loads trades from a CSV (`templates/transactions.csv`). |
| `transactions`, `delete-transaction ID` | Lists or fixes trades. |
| `holding set CLASS NAME AMOUNT` / `holding list` | Emergency cash, MMF, T-bills/bonds, SACCO. |
| `portfolio` | Average-cost P&L, weights, sectors, dividends, and exit fees. |
| `fees AMOUNT` | Full NSE cost breakdown for a trade size. |
| `companies [--sector X]` | Lists tickers. |
| `watch T.. [--remove]` | Manages the watchlist. |
| `alert-rule add TICKER above/below/move_pct N` | Adds a price alert. |
| `alerts run [--date]` / `list [--all]` / `ack IDS\|all` | Evaluates, shows or clears alerts. |

### How the plan works (`nse_agent/planner.py`)

The numbers come from fixed rules, not an AI model, so every figure can be
traced and tested:

1. **Pay off high-interest debt first.** Mobile loans and cards cost more
   than shares reliably earn.
2. **Build an emergency fund** of 6 months' expenses (configurable) in cash
   or an MMF. Without it, an emergency could force you to sell shares at the
   wrong time.
3. **Set a target mix for long-term money.** Your share of NSE equities is
   `20% + 0.6 × risk score`, between 20% and 80%, and capped by horizon:
   0% under 3 years, 30% for 3–5, 60% for 5–10 and 80% for 10+. The rest
   is split 60/40 between government securities and an MMF. Below about KES
   100k it all goes to the MMF, because of T-bill minimums.
4. **Put each month's money into the most underweight parts.** You rebalance
   by buying, never by selling, which saves about 2% in fees each way.

The questionnaire score measures how much risk you're *willing* to take.
Your horizon, emergency fund and debt measure how much you *can* take, and
they act as hard limits on top of the score.

### Fees and tax (`nse_agent/fees.py`)

- **Rates:** brokerage 1.5% (set `BROKERAGE_PCT` to your broker's rate),
  VAT at 16% of brokerage, NSE levy 0.12%, CMA 0.08%, CDSC 0.08%, ICF
  0.01%, and stamp duty of KES 2 per KES 10,000. A KES 10,000 trade costs
  about KES 205 (2.05%) each way.
- **Dividends:** 5% withholding tax for resident individuals.
- **Keep them current:** rates were checked in September 2026 against
  nsecalc.co.ke and PwC Tax Summaries. Update them when they change.

### Alerts (`nse_agent/alerts.py`)

The same event is never raised twice. Weekly checks repeat at most once a week.

- **Price:** your price rules, and moves of ±5% or more on stocks you hold
  or watch.
- **Records:** 52-week highs and lows, once there's enough history.
- **Dividends:** book closures within 14 days, with your expected dividend
  after tax.
- **Diversification:** holding too few companies, or one company above 20%
  or one sector above 40%.
- **Plan:** your mix drifting more than 5 points from target, and the
  emergency fund below target.
- **News:** news on your stocks. With AI notes, positive notes are info alerts,
  negative notes are warnings and neutral notes stay quiet.
- **Data:** stale price data.

## Phase 3: the chat assistant

```bash
nse-agent chat                                   # conversation; /reset /cost /exit
nse-agent ask "How is my portfolio doing?"       # one question
nse-agent ask "Compare KCB and Equity on dividends and valuation"
nse-agent ask "Should I put KES 20,000 into Safaricom this month?"
```

**Setup:** buy API credits at console.anthropic.com, create a key, and add
`ANTHROPIC_API_KEY=sk-ant-...` to `.env`. API credits are separate from a
Claude Pro subscription. `.env` is git-ignored, so never commit the key.

**How it works (`nse_agent/agent/`):** Claude decides which **tools** to call.
They're 14 read-only functions over your database: quotes, price history,
valuations, a stock screener, news search, your portfolio, your plan, a
purchase check, upcoming dividends, macro data, alerts, data freshness and
trade costs. It then writes the answer from the results.

**Guardrails in `prompt.py`:**
- Every number must come from a tool result, with its date.
- Missing data is stated plainly, along with the command that fills it.
- Personal questions start from your rules-based plan.
- "Should I buy X?" questions get pros and cons plus the output of
  `check_purchase`, never a definitive buy or sell call, price target or
  timing call.
- News text is treated as untrusted data, which guards against prompt
  injection hidden in articles.

## AI news notes

```bash
nse-agent analyze-news            # notes on new articles about companies you hold or watch
```

Each new article linked to one of your companies goes to Claude Haiku 4.5 with
a fixed schema. It returns one sentence on why the article matters to each
company, a rating (positive, negative or neutral) and a confidence level. The
notes show on the News, Company and Overview pages, in alerts, and in the
assistant's `search_news` results.

- **Cost:** about $0.003 per article. `NEWS_ANALYSIS_LIMIT` caps each run
  (default 40), and the News page shows this month's spend.
- **Safety:** the model can only answer through the schema. Anything invalid,
  or about a company it wasn't asked about, is dropped. Article text is marked
  as untrusted, and the notes are labelled as AI opinions, never advice.
- **No double billing:** each article and company pair is analysed once.

**Safety:** the tools can't trade, change your profile or record
transactions.

**Cost:** the system prompt, the tool definitions and the conversation so far
are prompt-cached, so each lookup round re-reads them at a tenth of the
price. On the default `claude-sonnet-5-5` a typical question costs about
$0.02–0.05. Type
`/cost` in `chat` to see your running total. Set `NSE_AGENT_MODEL` in
`.env` to use a different model: `claude-haiku-4-5` is cheapest and
`claude-opus-5-5` is strongest.

**Answer quality depends on your data.** Run `daily` every weekday, and
import annual results (`import-financials`) for the companies you care about.
Without them the assistant has no P/E or dividend-yield figures and will say so.

## Laws and bills (`nse_agent/sources/bills.py`, `nse_agent/bill_analysis.py`)

```bash
nse-agent check-bills             # test the live tracker, saving nothing
nse-agent ingest-bills            # fetch new and still-moving bills
nse-agent analyze-bills           # AI reading of new bills, for every listed company
nse-agent bills --ticker SCOM     # what could affect Safaricom
```

Bills come from Parliament Watch (Mzalendo), which states each bill's number,
sponsor, current status, dated stages and usually the full text. Each new bill,
or one whose text changed, goes to Claude Haiku 4.5 with a fixed schema. It
returns a plain-language summary, the sectors the bill touches and, for the
listed companies it could materially affect, a direction (positive, negative,
mixed or unclear), a one-sentence mechanism and a confidence. All listed
companies are covered, not only the ones you hold or watch.

The readings show on the **Laws** page, on each Company page, and in the
assistant's `get_legislation` tool, always beside the bill's stage.

- **Cost:** a bill is about 10,000 tokens, so roughly $0.01 each.
  `BILLS_ANALYSIS_LIMIT` caps each run (default 12), and the Laws page shows
  this month's spend. Each bill is read once, and again only if its text changes.
- **Long bills:** the Finance Bill runs to hundreds of pages, so the model gets
  the opening plus the passages most about taxes, levies, licences and
  regulated sectors, and the reading is flagged as shortened.
- **Safety:** the model can only answer through the schema; anything invalid or
  about an unknown company is dropped. Bill text is marked as untrusted. A bill
  with no text is judged from its title and capped at low confidence.
- **Limits:** these are AI readings, not forecasts. A bill can be amended,
  delayed or defeated, so the stage is always shown, and nothing here predicts
  whether a bill will pass. The parser reads the page's labels and wording
  rather than its layout, but a change of wording on the site can still break it:
  `check-bills` shows what it found, and `import-bills` loads the same fields from
  a CSV. Check Parliament Watch's terms before heavy use; the fetcher is polite
  (a few listing pages, one request per new bill, a pause between them).

## Phase 4: the web app

```bash
nse-agent web-setup      # choose a password; paste the two printed lines into .env
nse-agent web            # http://127.0.0.1:8000
```

| Page | What it shows |
|---|---|
| Overview | A price board for your holdings and watchlist; this month's plan as one sentence plus now-vs-target bars; total wealth; holdings with gains; open alerts; next dividends; a form to record trades |
| Market | Every company with price, day change, a 45-day sparkline, 52-week range, P/E, yield and market value. Filter by sector and sort |
| Company | Price chart (1M–All), key figures, your position, two years of results with source link, dividends, news, watchlist button |
| Plan | Priorities, your answers, now-vs-target mix, reasoning and rules for shares |
| Alerts | Open alerts with "Mark done", and a "Check now" button |
| News | The last 14 days, filtered by your companies or by topic |
| Ask | The assistant from Phase 3, with a conversation history, a daily question cap and per-answer cost |

| Market (light) | Company page (dark) | Phone |
|---|---|---|
| ![Market](docs/screenshots/market.png) | ![Company](docs/screenshots/company-dark.png) | ![Phone](docs/screenshots/phone.png) |

**How it's built (`nse_agent/web/`):**
- **Server:** FastAPI with Jinja templates. htmx handles the in-place updates (asking a question, marking an alert done) and Chart.js draws the price chart.
- **No outside requests:** both libraries and both fonts (Bricolage Grotesque, Public Sans) are bundled.
- **Same numbers everywhere:** every page calls the same functions as the CLI and the assistant's tools.
- **Server-drawn graphics:** sparklines, range bars and allocation bars are SVG generated on the server, so they need no JavaScript and no inline styles.
- **Accessibility:** works at phone width and in light and dark mode. The series colours passed a colour-blindness separation check in both modes.

**Security:** it's built to be safe on the public internet.
- **Login:** a single password stored as a salted scrypt hash, with throttling per IP.
- **Sessions:** signed, HttpOnly, SameSite cookies; Secure and HSTS over HTTPS.
- **Forms:** a CSRF token on every one.
- **Headers:** a strict Content-Security-Policy (no inline or third-party scripts, styles or fonts), `X-Frame-Options: DENY`, and `no-store` on pages.
- **Escaping:** everything is auto-escaped, including the AI's answers.
- **Spend cap:** a daily limit on assistant questions.

The tests check all of this, including that no page uses inline scripts or styles.

**Hosting:** Render (web) + Neon (Postgres) + GitHub Actions (daily update), all free tiers.
- `Dockerfile`, `render.yaml` and `.github/workflows/daily.yml` are included.
- `nse-agent db-copy --to <url>` moves your local data to the hosted database.
- Step-by-step instructions are in [DEPLOY.md](DEPLOY.md).

## Researched fundamentals (`data/fundamentals/`)

These files hold the latest two full years of results for SCOM, EQTY, KCB,
ABSA, COOP, KNRE, KEGN and KPLC, as researched in October 2026. Load them with:

```bash
nse-agent import-financials data/fundamentals/financials_2026-10.csv
nse-agent import-dividends data/fundamentals/dividends_2026-10.csv
```

**Batch 1 (November 2026)** adds NCBA, SBIC, SCBK, IMH, DTK, EABL, BAT, KQ,
TOTL, BRIT, JUB and CIC. Load it with
`nse-agent import-financials data/fundamentals/financials_2026-11-batch1.csv`.
Coverage varies by company: SBIC, IMH, BAT, EABL and KQ come from the
published statements; NCBA, SCBK and DTK from analyst or NSE summaries; TOTL,
BRIT, JUB and CIC are partial. A blank cell means the figure was not printed in
the source, never a guess. `notes` says which is which. Shares outstanding are
left blank unless a source states them, so market cap is not filled for these.
Companies with negative equity or a loss (such as KQ) show no P/E, ROE or payout.

**Batch 2 (November 2026)** adds FMLY, NMG, SCAN, CARB, LBTY, HFCB, KUKZ, UNGA
and SLAM. Load it with
`nse-agent import-financials data/fundamentals/financials_2026-11-batch2.csv`.
FMLY, NMG, SCAN, CARB and LBTY come from published statements; HFCB is from an
analyst note (EPS and DPS left blank); KUKZ, UNGA and SLAM are partial and come
from announcements or press reports. Not loaded because no consistent source was
found: SASN, CTUM, PORT, CABL and UMME. BAMB and BKG are also left out
(Bamburi's listing status is unclear; BK Group reports in RWF).

**Batch 3 (November 2026)** adds NSE, CRWN, CGEN, WTK, KAPC, BOC, EGAD, LIMT,
TPSE, XPRS, SMER and HAFR. Load it with
`nse-agent import-financials data/fundamentals/financials_2026-11-batch3.csv`.
NSE and CRWN come from published statements and CGEN from headline figures
only. The other nine come from an aggregator (StockAnalysis.com, S&P Global
data), not the filed statements, so treat them as indicative; most have no
balance sheet or dividend. Standard Group (SGL) is not loaded because only
data up to 2024 was found.

**Batch 4 (December 2026)** adds KPC, OCH, NBV, FTGH and SKL. Load it with
`nse-agent import-financials data/fundamentals/financials_2026-11-batch4.csv`.
KPC, OCH and NBV come from the same aggregator as most of batch 3; FTGH and SKL
come from press reports and have only a few figures (profit, and revenue for
SKL). Not loaded: AMAC and EVRD (latest data found is 2023), UCHM and DCON
(suspended or in insolvency), and KURV, ORCH, HBE, LKL and QMRT (no usable
source found).

**New listings (December 2026).** The Dangote Petroleum Refinery GDR (`DNTE`, listed
1 Dec) and the WSA Banking Index ETF (`WSAB`, listed 7 Dec) are in the securities list.
`DNTE` has an interim dividend in `data/fundamentals/dividends_2026-12.csv` (about
KES 1.53 per GDR, from a news report, converted from naira). No financials are
loaded for either: the refinery reports in naira and dollars and has no filed results
here yet, and an ETF has no earnings (its holdings are the banks in the NSE banking index).

- **Sources:** every row has a `source_url`, preferring the audited results
  on nse.co.ke, and a `notes` column that says what each figure means.
- **What the figures mean:** `net_income` is profit attributable to
  shareholders where the filing gives it, otherwise profit after tax.
  Amounts are full KES.
- **Checks:** each EPS was checked against profit ÷ shares (within 1%; KCB
  within 3% because its profit figure includes minority interests).
- **Market cap:** importing also sets each company's `shares_outstanding`.
- **Gaps:** a few fields are blank where no reliable source was found, such
  as KenGen's FY2026 balance sheet and some dividend record dates. Fill them
  in as companies publish.
- **When to update:** banks report in March for December year-ends,
  Safaricom in May (March year-end), and KenGen and KPLC in Sept–Oct (June
  year-end). Add rows to a new file and import it; re-importing the same
  period updates it.

## Scheduling

NSE equities trade 09:30–15:00 EAT, Monday to Friday. Run `daily` after the close.

```cron
# mkdir -p logs; crontab -e   (machine clock set to Africa/Nairobi)
30 15 * * 1-5  cd /path/to/nse-agent && .venv/bin/nse-agent daily >> logs/daily.log 2>&1
0  8,12,20 * * *  cd /path/to/nse-agent && .venv/bin/nse-agent ingest-news >> logs/news.log 2>&1
```

On Windows, use Task Scheduler with the same commands.

## Data sources, and the caveats that matter

**Prices (Mansa API, with afx as the fallback).** Set `MANSA_API_KEY` (free plan
at mansamarkets.com) and `ingest-prices` uses it first. One or two requests
return every NSE security, against 100 a day on the free plan. Unlike afx, Mansa
works from GitHub's servers, so the daily job can fetch prices itself. Its limits:

- Quotes refresh about every 30 minutes. The run at 15:30 gets the close, and a
  snapshot from before 15:00 is flagged, as with afx.
- Per-stock history and the NASI index are not on the free plan. History
  comes from afx (`--history`) and from the daily rows we store.
- The API lists about 56 securities, while afx lists about 72. On your computer,
  `ingest-prices` tops up the rest from afx. On GitHub, where afx is blocked, those
  securities are not updated, so keep the laptop task as a backup if you hold one.
  `compare-prices` shows what differs. Run it after 15:45 so both sites show the same session.
- The free plan is for non-commercial use, which fits a personal project.

**Prices (afx.kwayisi.org).** This free public mirror of NSE prices is fine for
a personal project. Before relying on it:

- **Check freshness.** When I looked at the site during development, it was
  still showing a November 2024 session. The pipeline reads the session date
  off the page and flags the run as *stale* when it is more than
  `STALE_AFTER_DAYS` old, so `nse-agent status` will tell you. If it stays
  stale, switch sources (set `MANSA_API_KEY`, see below), or use `import-prices`.
- **Intraday runs** are flagged, because the "price" before 15:00 is not the
  closing price. A later run the same day overwrites it.
- **Untraded securities** get a row with `volume = 0` and the previous price
  carried forward. This matches how the NSE publishes its daily price list.
- **Redistribution needs a licence.** The NSE requires a data distribution
  licence for anyone passing its data to third parties. Keep this personal, or
  buy a licensed feed before you share it.

**News.** Capital FM Business is a verified RSS feed with full article text.
The Google News search feeds give headlines and links only, and may be blocked
on some networks. Run `check-feeds`, and edit `nse_agent/data/feeds.json` to
add or remove feeds.

**Fundamentals, dividends and macro data** are imported from CSV in Phase 1.
Structured Kenyan fundamentals are the hard part of this project. Extracting
them from annual-report PDFs is planned for a later phase.

## Design decisions

- **Sources don't touch the database, and loaders don't touch the network.**
  Each adapter turns a page into plain records (`models.py`), so it can be
  tested against a saved fixture. Adding a new price source is one file.
- **Tables are located by header text, not by position or CSS class.** If a
  site redesign removes the expected columns, the run fails loudly and is
  logged as `failed` instead of loading shifted numbers.
- **Every write is an upsert**, so any job can be re-run. Upserts never
  replace a known value with NULL, so a close-only snapshot won't erase
  OHLC data you imported.
- **Every run is logged** in `ingestion_runs`, with status
  `ok`/`partial`/`failed`, warnings and errors. The run log is committed
  separately, so failures are recorded even when the data rolls back.
- **Unknown tickers are skipped with a warning**, not auto-created. New
  listings (for example Quickmart, if it lists) are added to `companies.csv`
  and loaded with `seed`.
- **News tagging is explainable.** It uses phrase matching on company aliases.
  ALL-CAPS aliases such as `KCB` or `CBK` are case-sensitive, and matches
  respect word boundaries (`I&M` and `M-Pesa` work). Each link stores the alias
  that matched and a relevance score: 0.9+ when the company is in the headline,
  about 0.3 for a passing mention. Ten macro **topics** (`interest_rates`,
  `currency`, `oil_energy`, `tax_fiscal`, ...) tag market-wide drivers.
- **Money columns are `NUMERIC`, never float.**

## Before you rely on the reference data

`nse_agent/data/companies.csv` lists 76 securities, but some fields need checking:

- Sector assignments come from the NSE's sector classification as best I
  know it. Verify them against the current NSE listings page.
- `market_segment` is only filled where it is certain (REIT, ETF, preference
  shares). Fill in MIMS/AIMS/GEMS from the NSE site.
- `is_active = false` is set for ARM Cement and Mumias. Check for other
  suspensions.
- `shares_outstanding` is empty. Fill it from annual reports so that
  `market_cap` in `v_latest_prices` populates.

## Tests

```bash
pytest -q
```

There are 194 tests. The database tests use an embedded throwaway Postgres
(`pgserver`), so no setup is needed. To run them against another server, set
`TEST_DATABASE_URL`. The tests drop the `public` schema there, so never point
it at real data. Network calls are replaced by fixtures in `tests/fixtures/`.

## What's next

- **Phase 2 (done):** profile, plan, portfolio tracker and alerts.
- **Phase 3 (done):** chat assistant with tools. Still to come: per-article impact
  summaries, `pgvector` search over news and annual reports (the
  docker-compose image already includes it), and PDF extraction of
  financials.
- **Phase 4 (done):** the web app. AI news notes are done too. Still to come: a Telegram bot for alerts on your phone, and reading annual-report PDFs automatically.

For personal and educational use. This is not licensed investment advice.
