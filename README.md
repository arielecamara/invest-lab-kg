# invest-lab-kg

[![CI](https://github.com/arielecamara/invest-lab-kg/actions/workflows/ci.yml/badge.svg)](https://github.com/arielecamara/invest-lab-kg/actions/workflows/ci.yml)

An educational prototype that helps beginners explore how real-world news and macroeconomic releases relate to historical price movements in **Bitcoin (`BTC`)** and **Gold (`XAU`)**. It combines a local SQLite database, an embedded knowledge graph (KG) with deterministic GraphRAG explanations, a paper-trading portfolio with fictional money, and an experimental walk-forward backtester.

Everything runs locally in one Python process. Market data is stored in SQLite, the graph is a JSON file, and a FastAPI backend serves both the REST API and a small web UI.

![Invest Lab End-to-End Architecture (v1.2)](docs/architecture_pipeline.png)

## Table of Contents

- [Educational Scope](#educational-scope)
- [EU Regulatory and Educational Boundary](#eu-regulatory-and-educational-boundary)
- [FRED® API Attribution](#fred-api-attribution)
- [Features](#features)
- [Architecture](#architecture)
- [Knowledge Graph Schema](#knowledge-graph-schema)
- [Data Sources](#data-sources)
- [Anti-Leakage Design](#anti-leakage-design)
- [7-Day Narrative Buildup](#7-day-narrative-buildup)
- [Walk-Forward Lab](#walk-forward-lab)
- [Setup](#setup)
- [Configuration](#configuration)
- [Data Ingestion and Graph Build](#data-ingestion-and-graph-build)
- [FAIR / Semantic Graph Export](#fair--semantic-graph-export)
- [Run the Local Server](#run-the-local-server)
- [Data Freshness and Incremental Refresh](#data-freshness-and-incremental-refresh)
- [Local MCP Server for AI Agents](#local-mcp-server-for-ai-agents)
- [Tests](#tests)
- [Optional: Import into Neo4j with Docker](#optional-import-into-neo4j-with-docker)
- [Current Data State](#current-data-state)
- [Project Documentation](#project-documentation)
- [Privacy](#privacy)
- [License](#license)

## Educational Scope

invest-lab-kg is a **100% educational MVP**. It lets a beginner:

- follow a short guided introduction to investing, risk, and volatility;
- practise buying and selling `BTC` and `XAU` in a paper portfolio with fictional money at real historical or current prices;
- ask **"Why Did It Move?"** about a historical price movement and see the news articles and macro releases recorded around it, with links to the original sources;
- **test an idea** with an experimental walk-forward backtest and compare it with buy-and-hold.

The project does not predict prices and does not give investment advice.

## EU Regulatory and Educational Boundary

The project is designed to stay within an educational and simulated scope in the EU context of **MiFID II** (Markets in Financial Instruments Directive), **MAR** (Market Abuse Regulation), and the **AFM** (the Dutch Authority for the Financial Markets):

- **Fictional money only.** There is no real trade execution, no broker connection, and no payment flow.
- **No personalized financial advice.** Explanations describe what happened and what was recorded ("the price rose", "articles associated with this movement"). They never tell a user to buy or sell.
- **No return or prediction guarantees.** Backtests are labelled experimental, and past patterns are never presented as future results.
- **Association, not causality.** Links between news, macro releases, and price movements show timing and context only.
- **Verifiable source citations.** Every explanation cites the original articles and data sources it relies on, so users can check them.
- **Mandatory disclaimer.** API responses and the web UI carry the educational disclaimer.

## FRED® API Attribution

> This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis.

[FRED® API Terms of Use](https://fred.stlouisfed.org/docs/api/terms_of_use.html)

Only public-domain US government series are used: `DFF` (Federal Funds Effective Rate), `CPIAUCSL` (Consumer Price Index for All Urban Consumers), and `DTWEXBGS` (Nominal Broad U.S. Dollar Index).

## Features

| Area | What it does |
|---|---|
| Start & Learn | Guided onboarding cards and a comparison of indexed `BTC` and `XAU` prices, including rolling holding periods of 1 day, 7 days, 1 month and 1 year in Step 1. |
| Paper Portfolio | Simulated wallet with a configurable initial balance, buy/sell trades, positions, and trade history. |
| Why Did It Move? | Deterministic GraphRAG explanation of a selected price movement, with associated news, macro observations, and source citations. |
| Data freshness | A strip at the top of the web UI shows how current the data is, with an "Update to today" button that asks for confirmation before fetching. |
| 7-day narrative buildup | Shows news categories that ran above their usual level in the days before a price movement, as context only. |
| MCP server | A local stdio MCP server (`invest-lab-mcp`) that lets AI agents use the lab through seven tools. |
| Walk-Forward Lab | Educational out-of-sample benchmark: simple models are tested week by week on later data and compared with a naive baseline. Never a trading signal. |
| Test an Idea | Walk-forward backtest of a simple news-based rule against buy-and-hold. |
| Phase 2 preview | A disabled preview of a planned "Check a tip" feature (claim-level check only). |

The web UI is static HTML, CSS, and JavaScript served by the same backend, with no CDN dependencies.

## Architecture

```text
External APIs                 Batched ingestion (CLI)            Storage                         Serving
-------------                 -----------------------            -------                         -------
CoinGecko (BTC)        ->     prices, movement detection  ->     data/sqlite/invest_edu.db  ->   FastAPI /api/v1
Yahoo Finance GC=F     ->     news + macro ingestion      ->     (read-only at serving time)     + 5-tab Web UI
GDELT DOC 2.0 (news)   ->     temporal linking            ->
FRED / ALFRED (macro)  ->     graph build + Neo4j export  ->     data/graph/kg.json
                                                                 data/exports/neo4j/
                                                                 data/sqlite/paper_portfolio.db (simulated trades)
```

| Component | Location | Role |
|---|---|---|
| Market database | `data/sqlite/invest_edu.db` | Single source of truth for prices, movements, news, macro observations, sources, and links. Opened with SQLite `mode=ro` and `query_only` when serving. |
| Paper portfolio database | `data/sqlite/paper_portfolio.db` | Separate writable SQLite file for simulated accounts, positions, trades, and backtest history, so the market database stays read-only. Created on first use. |
| Embedded knowledge graph | `data/graph/kg.json` | Deterministic NetworkX graph rebuilt from SQLite. |
| Neo4j export | `data/exports/neo4j/` | CSV files, `import.cypher`, and `manifest.json` for an optional Neo4j import. |
| API and UI | `src/invest_edu_kg/api/`, `src/invest_edu_kg/web/` | FastAPI REST API with OpenAPI docs, and the static 5-tab web UI (Start & Learn, Market Replay, Year Archive, Walk-Forward Lab, Architecture). |
| Services | `src/invest_edu_kg/services/` | Onboarding, paper portfolio, and the GraphRAG explainer. |
| Backtesting | `src/invest_edu_kg/backtest/` | Point-in-time views and the walk-forward engine. |
| Ingestion | `src/invest_edu_kg/ingestion/` | Source clients with local cache, checkpoints, classification, movement detection, and linking. |

Raw API responses are cached under `data/cache/`. By default, ingestion, movement detection, linking, graph building, retrieval, and backtesting are plain deterministic Python.

### Optional LLM hook

Explanations are deterministic by default. An optional LLM rewrite can be enabled with environment variables (see [Configuration](#configuration)). When enabled, the LLM only rewrites the evidence retrieved from the graph, and any citation it produces is checked against the retrieved set. If the check fails, the deterministic text is used.

## Knowledge Graph Schema

**Node types**

| Label | Description |
|---|---|
| `Asset` | `BTC` and `XAU`. |
| `PriceMovement` | A daily close-to-close move at or above the asset threshold (`BTC` `>= 5.0%`, `XAU` `>= 1.5%`). |
| `NewsArticle` | One GDELT article URL. Supports several categories per article (`categories` list). |
| `MacroObservation` | One FRED/ALFRED observation vintage, with ALFRED `realtime_start` and `realtime_end`. Keyed by `(series_id, observation_date, realtime_start)`, so revisions are kept as separate rows. |
| `Source` | The citable origin of an article, price series, or macro series, with publisher and trust tier where applicable. |

**Edge types**

| Edge | Direction | Meaning |
|---|---|---|
| `OF_ASSET` | `PriceMovement -> Asset` | The movement belongs to this asset. |
| `ASSOCIATED_WITH` | `NewsArticle -> PriceMovement`, `MacroObservation -> PriceMovement` | Temporal and contextual association, with `lag_hours` and `link_rule` (and `in_window` for articles). |
| `CITED_IN` | `NewsArticle -> Source`, `MacroObservation -> Source` | Citation of the original source. |

**Schema version v1.2.** The active knowledge graph (`kg.json`) and the Neo4j export use schema `1.2`. Compared with `1.1`, v1.2 adds a `window` property to `ASSOCIATED_WITH` edges, with three values:

| `window` | Link |
|---|---|
| `24h_immediate` | News article published in the 24-hour lookback before the movement. |
| `7d_buildup` | News article from days -7 to -2 before the movement, in a category that was elevated against its 30-day baseline (see [7-Day Narrative Buildup](#7-day-narrative-buildup)). |
| `72h_macro` | Macro observation released no later than the movement's close, within the macro lookback. |

Node labels, edge types, and deterministic IDs are unchanged from `1.1`.

There are **zero `MacroObservation -> Asset` `OF_ASSET` edges**: macro observations connect to assets only through the movements they are associated with.

Article categories: `central_banks_rates`, `inflation`, `geopolitics`, `crypto_regulation`, `etfs_institutional`, `hacks_incidents`.

## Data Sources

| Data | Source | Notes |
|---|---|---|
| `BTC` daily prices | CoinGecko | Daily closes. An optional Demo API key is supported. |
| `XAU` daily prices | Yahoo Finance Gold Futures (`GC=F`) | Keyless, unofficial public chart endpoint. If it fails, a CoinGecko gold-backed token price (PAX Gold) is used as a fallback. |
| News | GDELT DOC 2.0 | English articles only, kept only if the publisher domain is in the 3-tier allowlist `config/trusted_sources.yaml` (Tier 1: central banks and regulators; Tier 2: established financial and news wires; Tier 3: specialist crypto and commodities press). |
| Macro | FRED / ALFRED | `DFF`, `CPIAUCSL`, `DTWEXBGS` with ALFRED vintage dates. Requires a free `FRED_API_KEY`; without it, the macro step is skipped. |

## Anti-Leakage Design

- **Strict UTC timestamps** on all prices, articles, and macro releases (`YYYY-MM-DDTHH:MM:SSZ`).
- **24-hour lookback for news:** an article is associated with a movement only if it was published no later than the movement's close and no earlier than 24 hours before the movement window starts (`strict_utc_lookback_24h_v1`).
- **Macro releases:** a macro observation is associated with a movement only if it was released no later than the movement's close (`strict_utc_macro_lookback_72h_v1`).
- **ALFRED vintage dates:** macro values are stored per vintage (`realtime_start` / `realtime_end`). Each vintage's `released_at_utc` is set to the UTC midnight after its `realtime_start`, and point-in-time queries (movement linking and the backtester) only use macro releases with `released_at_utc` at or before the evaluation time, so later revisions are not used early.
- **D+1 walk-forward backtesting:** a signal is evaluated at the close of trading day D using only data published up to that close, and the trade is executed at the next trading day's close (D+1). Positions never overlap. Defaults are in `config/backtest.yaml`.
- **Honest "0 trades" handling:** if no signal fires, the backtest reports 0 trades and states that the strategy stayed in cash, instead of inventing results. Small samples produce a warning.

## 7-Day Narrative Buildup

The **7-day narrative buildup** (`7d_buildup`) looks at the news in the days before a price movement, to show whether a topic was already getting more coverage than usual. It is strictly temporal and contextual: it shows timing, never a cause, and it never uses anything published after the movement.

For each price movement and each news category relevant to its asset:

- **Buildup window:** days **-7 to -2** before the movement date (the UTC date of the movement's close), 6 days in total.
- **Baseline:** the 30 days before that window, days **-37 to -8**.
- **`buildup_ratio`:** the average daily article count in the buildup window divided by the baseline's daily average. If the baseline average is very low, a floor of `0.0333` is used instead, so a near-empty baseline does not inflate the ratio.
- **`days_elevated`:** the number of buildup days with at least one article and more articles than the baseline daily average.
- **Trigger:** a category counts as a buildup when `buildup_ratio >= 1.5`, `days_elevated >= 2`, and the buildup window has at least 2 articles.
- **Linked articles:** only Tier 1 and Tier 2 articles from the buildup window are linked to the movement, as `ASSOCIATED_WITH` edges with `window = 7d_buildup`. A buildup article must be published strictly before the 24-hour immediate lookback starts, so a `7d_buildup` link never duplicates a `24h_immediate` link.

The thresholds are set under `linking` in `config/pipeline.yaml`. In the current graph, 548 `7d_buildup` links cover 63 of the 105 movements.

## Walk-Forward Lab

The **Walk-Forward Lab** is an educational out-of-sample benchmark. It checks how well simple models would have scored on past weekly forecasts, testing each week only on data the model had not seen. It is a learning experiment: the results describe past data, are **not financial advice**, and are **never trading signals**.

**How it works**

- **Daily feature rows.** For each asset (`XAU`, `BTC`) and each price date `T`, one row is built with an information cutoff of `T` 23:59:59 UTC. Every feature uses only data available at or before that cutoff.
- **Features.** Price, news, narrative-buildup and macro features:
  - price (5): `ret_5d`, `ret_20d`, `vol_5d`, `vol_20d`, `dist_ma20`;
  - news (3): `news_count_24h`, `news_count_7d`, `tier12_share_7d`;
  - buildup: one `buildup_ratio_<category>` per news category relevant to the asset (6 for `BTC`, 4 for `XAU`);
  - macro (6): `macro_<series>_val` and `macro_<series>_chg` for `CPIAUCSL`, `DFF` and `DTWEXBGS`.

  This gives **20 features for `BTC`** and **18 for `XAU`**, because `crypto_regulation` and `hacks_incidents` are relevant only to `BTC`.
- **Point-in-time macro features.** Only FRED/ALFRED vintages with `observation_date <= T`, `realtime_start <= T` and a release time at or before the cutoff are visible, so later revisions are never used early. Missing macro values are filled with the training-fold median inside each fold.
- **Two 7-day targets**, measured over the next 7 calendar days, `(T, T + 7 days]`:
  - `high_volatility_7d`: 1 if any daily absolute close-to-close move in the window reaches the asset threshold (`XAU` 1.5%, `BTC` 5.0% by default);
  - `direction_up_7d`: 1 if the close of the last bar in the window is above the close at `T`.

  Rows whose 7-day window is not fully covered by stored prices are dropped.
- **Expanding-window weekly validation.** Forecast origins start 90 days after the first price date and repeat every 7 days. For each origin, the training set grows to include all earlier rows, and the models are fitted again inside that fold only.
- **Strict 7-day embargo.** A row `t` is used for training at an origin only if `t + 7 days <= origin`, so no training target window overlaps the week being forecast.
- **Three compared models** (`logistic_l2` and `hist_gb_shallow` use `scikit-learn`):
  - `logistic_l2`: median imputation, standard scaling and L2-regularised logistic regression;
  - `hist_gb_shallow`: a shallow histogram gradient-boosting classifier (`max_depth=2`);
  - `naive_baseline`: predicts the share of positive outcomes in the training window.
- **Metrics.** Brier Score, ROC-AUC and Accuracy, aggregated over all out-of-sample weekly folds and compared with the naive baseline (`brier_skill_vs_baseline`, `accuracy_lift_vs_baseline`). ROC-AUC is empty when the outcomes contain only one class.
- **`latest_7d_holdout`.** The most recent completed weekly fold is reported separately, with each model's prediction and the actual outcome. It is also included in the aggregate metrics.
- **Feature weights.** Logistic-regression weights from the latest fold's training window show which features the model relied on. They describe association in past data, not causes.

### CLI

```bash
# Both assets (default)
.venv/bin/python -m invest_edu_kg walk-forward

# One asset: XAU, BTC or ALL
.venv/bin/python -m invest_edu_kg walk-forward --asset XAU
```

The command is read-only and prints the result as JSON.

### REST API

| Endpoint | Behaviour |
|---|---|
| `GET /api/v1/walk-forward?asset=ALL` | Walk-forward benchmark for `ALL` (default), `XAU` or `BTC`. Any other asset returns HTTP 400 with code `INVALID_ASSET`. |
| `GET /api/v1/learn/holding-periods` | Read-only rolling holding-period statistics for `BTC` and `XAU`, cached in memory until the daily price data changes. |

Results are cached in memory per asset until a **confirmed** `POST /api/v1/refresh` (`{"confirm": true}`) succeeds, which clears the cache. A refresh without confirmation does not clear it.

```bash
curl "http://127.0.0.1:8000/api/v1/walk-forward?asset=ALL"
```

### Web UI

**Market Replay** (UI v1.4) runs day by day from 1 December 2026 to the latest stored close of Bitcoin or Gold. Bitcoin trades every day; on days without a Gold close, such as weekends, Gold carries its previous close. At the latest available day, **Next Day** is disabled. Use **Update** next to it, or **Update to today** at the top, to fetch newer closes; the update runs only after confirmation and saves a backup first. Newly stored days then unlock one at a time, while saved replay progress and practice trades are preserved. Daily agent advice for the new closes is computed in the background, reusing earlier advice whose inputs have not changed. Each day's advice still trains only on 7-day outcomes that were already known on that day.

**Year Archive** lists each month's big price moves: days when Gold moved 1.5% or more, or Bitcoin 5% or more. Agent advice badges are shown in Market Replay.

In **Market Replay**, the Bitcoin and Gold cards show the selected day's closing price and its change, plus the quantity held in the practice portfolio and its value on that day. Gold quantities are in troy ounces (oz). The Day panel opens on **Summary** and also offers **Mini-Graph**; questions are asked through the floating chat button available on every tab (UI v1.2.2).

The **Walk-Forward Lab** tab sits between **Year Archive** and **Architecture**. The tab order is Start & Learn, Market Replay, Year Archive, Walk-Forward Lab, Architecture. The tab shows the model comparison, the latest 7-day holdout, feature weights and the weekly folds.

- **Accessible dynamic tooltips.** Small help buttons next to the live results open plain-language tooltips that interpret the current values: `ROC-AUC`, `Accuracy`, `Brier Score`, and `Brier Skill` against `naive_baseline`, plus the feature weights. Each tooltip explains what the metric means and how the shown value compares with the naive baseline. The tooltips work with mouse hover, keyboard focus, and touch or tap, and close with `Escape`.

## Chat Answer Format

The global floating chat uses POST /api/v1/ask.
The response includes decision, summary, sources, and details, alongside the existing
answer, citations, and notice fields.

- For questions about Gold or Bitcoin direction or what to do, decision uses
  Walk-Forward Lab direction_up_7d features for the latest close on or before the selected day.
  Both models are trained only on samples whose 7-day labels were known by that close,
  including in historical Replay. The result is cached per asset and close date,
  and the floating chat shows the origin date.
  CHAT_DECISION_MARGIN in src/invest_edu_kg/config.py is **0.05**:
  Buy when both logistic_l2 and hist_gb_shallow are at least 0.55,
  Sell when both are at most 0.45, and Wait otherwise.
  Informational questions return a null decision.
- summary is one sentence. sources lists dated links to the news and data used.
  details contains the expanded answer shown by **Show more**.
- The floating chat shows one disclaimer in its footer.

## Setup

Requirements: Python 3.12 or newer (developed on Python 3.13) on Linux or macOS. Commands below use the virtual environment directly.

```bash
cd invest-lab-kg
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e ".[dev]"
```

This installs the runtime dependencies from `pyproject.toml`, including `scikit-learn>=1.5.0` (used by the Walk-Forward Lab), and `pytest` for the tests.

```bash
cp .env.example .env
```

## Configuration

Settings are read from **environment variables**. The application does not load the `.env` file by itself, so export the values you need before running a command, for example:

```bash
set -a; source .env; set +a
```

`.env` is ignored by git. Never commit real keys.

| Variable | Default | Purpose |
|---|---|---|
| `HOST` | `127.0.0.1` | Default host for `serve`. |
| `PORT` | `8000` | Default port for `serve`. |
| `WALLET_INITIAL_BALANCE` | `10000.00` | Initial fictional paper-portfolio balance. |
| `WALLET_CURRENCY` | `USD` | Paper-portfolio currency. |
| `FRED_API_KEY` | unset | Free FRED API key. If unset, macro ingestion is skipped. |
| `COINGECKO_DEMO_API_KEY` | unset | Optional CoinGecko Demo key. |
| `LLM_SYNTHESIS_ENABLED` | `false` | Enables the optional LLM rewrite of explanations. Off by default. |
| `LLM_PROVIDER` | unset | LLM provider name (OpenAI-compatible API). |
| `LLM_MODEL` | unset | LLM model name. |
| `LLM_API_KEY` | unset | LLM API key. Keep it out of git and out of chat. |
| `LLM_API_BASE` | unset | Optional base URL of the OpenAI-compatible API (read by the code; not listed in `.env.example`). |
| `ENABLE_PHASE2_TIP_CHECK` | `false` | Phase 2 "Check a tip" plug-in switch. |
| `INVEST_EDU_KG_PAPER_DB_PATH` | `data/sqlite/paper_portfolio.db` | Paper-portfolio database path. |
| `INVEST_EDU_KG_DATA_DIR` | `data/` | Data folder override. |
| `INVEST_EDU_KG_DB_PATH` | `data/sqlite/invest_edu.db` | Market database path override. |
| `INVEST_EDU_KG_GRAPH_PATH` | `data/graph/kg.json` | Graph file path override. |
| `INVEST_EDU_KG_NEO4J_DIR` | `data/exports/neo4j/` | Neo4j export folder override. |
| `INVEST_EDU_KG_ROOT` | auto-detected | Project root override. |

Pipeline settings (assets and thresholds, lookback windows, rate limits, GDELT slice size) are in `config/pipeline.yaml`. Other config files: `config/trusted_sources.yaml`, `config/event_categories.yaml`, `config/macro_series.yaml`, `config/backtest.yaml`.

## Data Ingestion and Graph Build

Ingestion is batched, cached, and checkpointed. By default it covers the last 12 months.

```bash
# Full pipeline: prices, news, macro (if FRED_API_KEY is set), movements, linking, graph build
.venv/bin/python -m invest_edu_kg ingest --source all

# Same, and also write the Neo4j export
.venv/bin/python -m invest_edu_kg ingest --source all --export-neo4j

# Single sources
.venv/bin/python -m invest_edu_kg ingest --source coingecko
.venv/bin/python -m invest_edu_kg ingest --source fred
.venv/bin/python -m invest_edu_kg ingest --source gdelt

# Optional date range (YYYY-MM-DD) and movement rebuild
.venv/bin/python -m invest_edu_kg ingest --source all --from 2025-12-24 --to 2026-12-24 --rebuild-movements
```

**Resuming the GDELT news backfill.** GDELT limits requests to about one every 5 seconds per IP, so some slices can fail with HTTP 429 or be interrupted. Each slice is recorded in `ingestion_checkpoints`. Re-running the GDELT ingestion skips slices marked `done` and retries slices marked `failed` or `running`:

```bash
.venv/bin/python -m invest_edu_kg ingest --source gdelt
```

The slice length is `gdelt.slice_days` in `config/pipeline.yaml` (currently `30`). Checkpoint keys include the slice window, so change the slice length only if you intend to fetch a new set of windows.

**Gold prices.** The CLI accepts `--source yahoo_gold`, but the pipeline currently runs the gold step only for `--source all`. Use `--source all` to refresh gold prices.

**Rebuild the graph and export:**

```bash
# Rebuild data/graph/kg.json from SQLite
.venv/bin/python -m invest_edu_kg build-graph

# Write CSVs, import.cypher and manifest.json to data/exports/neo4j/
.venv/bin/python -m invest_edu_kg export-neo4j

# Live BTC/USD spot price from CoinGecko
.venv/bin/python -m invest_edu_kg spot-btc

# FAIR export of kg.json to data/exports/fair/ (see FAIR / Semantic Graph Export)
.venv/bin/python -m invest_edu_kg export-fair
```

**3-year resumable backfill (`backfill-3y`).** This command extends the local history to about 3 years. By default it starts on `2023-11-10` (3 full years plus a lookback buffer for the 30-day baselines and 20-day price features). Unless `--gdelt-only` is set, it first loads multi-year `XAU` and `BTC` daily prices from Yahoo Finance, FRED/ALFRED macro observations (only if `FRED_API_KEY` is set), and the official RSS feeds. It then backfills GDELT news in batches from the start date through `2025-12-23`. `--end-date` sets the end of the price and macro range (default: today, UTC); it does not change the GDELT end date.

The GDELT step is checkpointed. Progress is saved after every batch to `data/checkpoints/backfill_3y.json` and to `ingestion_checkpoints` in the database. Re-running the command skips batches already marked `done` or `empty` and retries failed ones, so an interrupted run can resume. To stay gentle with GDELT's rate limit, requests are spaced out, an HTTP 429 triggers a cooldown and one retry, and the run stops after several HTTP 429 responses in a row. Unless `--no-rebuild-graph` is set, the command then rebuilds movements, links, and `kg.json`, and writes the Neo4j export unless `--no-export-neo4j` is set.

```bash
# Full 3-year backfill with the default gentle pacing
.venv/bin/python -m invest_edu_kg backfill-3y

# Only the GDELT news batches, at most 20 batches in this run (resume later)
.venv/bin/python -m invest_edu_kg backfill-3y --gdelt-only --max-batches 20
```

| Flag | Default | Purpose |
|---|---|---|
| `--start-date` | `2023-11-10` | Backfill start date (`YYYY-MM-DD`). |
| `--end-date` | today (UTC) | End date for prices and macro (`YYYY-MM-DD`). |
| `--slice-days` | `30` | Length of each GDELT batch window, in days. |
| `--gdelt-only` | off | Run only the GDELT news batches (skip Yahoo Finance, FRED, and RSS). |
| `--gdelt-delay` | `16.0` | Seconds to wait between GDELT requests. |
| `--gdelt-429-cooldown` | `65.0` | Seconds to wait after an HTTP 429 before retrying that batch. |
| `--max-batches` | no limit | Maximum number of GDELT batches to attempt in this run. |
| `--max-consecutive-429` | `4` | Stop the GDELT step after this many HTTP 429 responses in a row. |
| `--no-rss` | off | Skip RSS feed ingestion. |
| `--no-rebuild-graph` | off | Skip the movement, linking, graph, and Neo4j rebuild after the batches. |
| `--no-export-neo4j` | off | Skip the Neo4j CSV export. |

## FAIR / Semantic Graph Export

`export-fair` writes the knowledge graph in open, machine-readable formats that follow the FAIR principles (Findable, Accessible, Interoperable, Reusable). It reads `data/graph/kg.json` without changing it and does not open the SQLite database.

```bash
# Write the three FAIR files to data/exports/fair/
.venv/bin/python -m invest_edu_kg export-fair

# Optional: choose the input graph and the output folder
.venv/bin/python -m invest_edu_kg export-fair --kg-path data/graph/kg.json --output-dir data/exports/fair
```

| File | Contents |
|---|---|
| `kg.jsonld` | The graph as JSON-LD 1.1, mapped onto W3C vocabularies: PROV-O (provenance), DCAT, Dublin Core Terms, and Schema.org, plus a project namespace for graph-specific terms. |
| `kg.ttl` | The same triples serialized as RDF Turtle. |
| `dataset_dcat.jsonld` | FAIR dataset metadata as a DCAT `dcat:Dataset`: title, description, MIT license, sources, the FRED® attribution, node and edge counts, and the two distributions (`kg.jsonld` and `kg.ttl`). |

The output is deterministic: the same `kg.json` always produces byte-identical files, and the generation time is taken from the graph itself rather than the clock. If the input graph does not exist, the command prints an error and exits with status 2.

`ASSOCIATED_WITH` links are modelled strictly as temporal and contextual associations (`inv:TemporalContextualAssociation`, `inv:associationNature` = `temporal_contextual`). Each one records that a news article or macro release fell within a defined time window before a price movement. They show timing and context only, never a cause.

## Run the Local Server

```bash
.venv/bin/python -m invest_edu_kg serve --host 127.0.0.1 --port 8000
```

- Web UI: <http://127.0.0.1:8000/>
- OpenAPI docs: <http://127.0.0.1:8000/docs>
- Health check: <http://127.0.0.1:8000/api/v1/health>

The server binds to localhost by default. Keep it local unless you deliberately decide otherwise.

## Data Freshness and Incremental Refresh

The stored data can fall behind today. Freshness checks are read-only. A refresh is **incremental**: for each source it fetches only the missing days, from the day after the latest stored date through today (UTC). It then detects movements, relinks the context (including the 7-day buildup), rebuilds `kg.json`, and writes the Neo4j export. Before writing, it saves backups of the database and the graph under `data/backups/`. Sources that are already up to date are skipped without any request.

**`FRED_API_KEY` is optional.** If it is not set, the macro (FRED) part of the refresh is skipped and prices and news are still updated.

### CLI

```bash
# Read-only report: latest date, days behind and stale flag per source, plus KG schema version and counts
.venv/bin/python -m invest_edu_kg freshness

# Fetch the missing data, relink, rebuild kg.json and write the Neo4j export
.venv/bin/python -m invest_edu_kg refresh-incremental

# Same, but do not write the Neo4j export
.venv/bin/python -m invest_edu_kg refresh-incremental --no-export-neo4j
```

The CLI refresh runs as soon as you start it; it does not ask for confirmation.

### REST API

| Endpoint | Behaviour |
|---|---|
| `GET /api/v1/freshness` | Read-only freshness report, the same as the `freshness` CLI command. |
| `POST /api/v1/refresh` | Runs the incremental refresh only if the JSON body is `{"confirm": true}`. Without confirmation it returns HTTP 400 with code `REFRESH_NOT_CONFIRMED` and fetches nothing. On success it reloads the server's cached data and returns the refresh result and the new freshness. |

```bash
curl http://127.0.0.1:8000/api/v1/freshness
curl -X POST http://127.0.0.1:8000/api/v1/refresh -H "Content-Type: application/json" -d '{"confirm": true}'
```

### Web UI

**Freshness strip (UI v1.4.1).** The strip at the top of the web UI shows the latest data date, the KG schema version, and whether every completed daily market close is stored. The API reports this in `price_close_status`. Bitcoin's daily close is at 00:00 UTC at the end of each day; Gold closes at about 17:00 New York time (usually 23:00 in Amsterdam) on weekdays only. When no completed close is missing, the strip says "Up to date — next close at HH:MM CET" (Amsterdam time, or CEST in summer). It reports days behind only for completed closes that are missing; other existing freshness fields keep their calendar-day counts. The **"Update to today"** button opens an inline prompt that explains what will be fetched. Nothing is downloaded until you press **"Confirm update"**; the UI then sends `POST /api/v1/refresh` with `{"confirm": true}`. **Cancel** closes the prompt without fetching. If no FRED API key is configured, the result message says that the macro series were skipped.

**Replay controls and holding periods (UI v1.4.2).** On desktop and mobile, Market Replay shows **Next Day** and **Update** side by side, with a short note explaining each button. Before the latest stored day, Next Day is the primary button and Update is disabled. On the latest stored day, Update becomes the primary button only when the freshness status reports a completed close that is missing; if everything is up to date, both buttons are disabled and the note lists the closing times in Amsterdam time. Update opens the same confirmation prompt as the freshness strip, and the replay position and practice trades are kept after updating. In Start & Learn, **Hold longer or shorter?** appears only in Step 1, as a small table showing how often Bitcoin and Gold ended with a gain after 1 day, 1 month and 1 year; **Show more** opens the remaining details.

**English advice labels (UI v1.4.3).** Daily agent advice and direct chat answers use **Buy**, **Sell**, and **Wait**. Cached advice from earlier versions is read and shown with these English labels.

## Local MCP Server for AI Agents

`invest-lab-mcp` is a local [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server that lets AI agents and assistants, such as Cursor or Claude Desktop, use the lab. It uses the **stdio** transport: the client starts it as a local process and talks to it over standard input and output. It does not open a network port.

Reading market data and the knowledge graph is read-only. The practice portfolio writes only to the separate paper-portfolio database. No external API is called unless `refresh_data` is called with `confirm=true`. The question-answering tool always uses the deterministic explainer and never calls an external LLM.

### Install and run

The server is installed with the package (see [Setup](#setup)); `pip install -e ".[dev]"` adds the `invest-lab-mcp` command to `.venv/bin/`.

```bash
.venv/bin/invest-lab-mcp
# or
.venv/bin/python -m invest_edu_kg.mcp_server
```

Add `--help` to list the seven tools. Started without arguments, the server waits for a client on stdio.

### Client configuration

Use the absolute path to the installed command on your machine. Replace `/path/to/invest-lab-kg` with the folder where you cloned the project:

```json
{
  "mcpServers": {
    "invest-lab": {
      "command": "/path/to/invest-lab-kg/.venv/bin/invest-lab-mcp"
    }
  }
}
```

Alternatively, use the Python interpreter as the command: `"command": "/path/to/invest-lab-kg/.venv/bin/python"` with `"args": ["-m", "invest_edu_kg.mcp_server"]`.

### Tools

| Tool | Parameters | What it does |
|---|---|---|
| `get_data_freshness` | none | Reports how current the local prices, news, macro data, and knowledge graph are (latest dates, days behind, stale flags, KG schema version and counts). Read-only. |
| `refresh_data` | `confirm` (default `false`) | With `confirm=false`, fetches nothing and returns the current freshness with a request to confirm. With `confirm=true`, runs the incremental refresh, with backups. |
| `get_day_context` | `asset_id` (`BTC` or `XAU`), `date` (`YYYY-MM-DD`) | Educational context for an asset on a day: prices up to that day, movements, ranked news, the 7-day narrative buildup for movements on that day, and ALFRED macro values. No data after the given date. |
| `get_temporal_subgraph` | `movement_id` | Mini knowledge graph of one price movement: asset, movement, `24h_immediate` news, `7d_buildup` news, macro observations, cited sources, and source URLs. |
| `ask_market_context` | `asset_id`, `date` (`YYYY-MM-DD`), `question` (up to 1,000 characters) | Answers a beginner question with deterministic, graph-grounded context as of that day, with citations. Educational only; never investment advice. |
| `practice_portfolio` | `action` (`summary`, `buy`, `sell`, `reset`; default `summary`), `asset_id`, `amount_usd`, `date` | Simulated practice portfolio with fictional money. `buy` and `sell` need `asset_id` and `amount_usd`; `date` is an optional historical day. `reset` accepts an optional new starting balance in `amount_usd`. |
| `get_walk_forward_benchmark` | `asset` (`ALL`, `XAU` or `BTC`; default `ALL`) | Walk-Forward Lab benchmark: out-of-sample metrics for the 7-day high-volatility and direction targets versus the naive baseline, the latest 7-day holdout fold, and feature weights. Read-only and deterministic. Educational benchmark only; never a forecast or trading signal. |

## Tests

```bash
.venv/bin/pytest -v
```

The tests cover the schema, UTC handling, movement detection, classification, FRED ingestion, gold ingestion and fallback, no-future linking, graph build and Neo4j export, the API, the paper portfolio, the GraphRAG explainer, compliance notices, backtest anti-leakage, the 7-day narrative buildup, data freshness and incremental refresh, the MCP server, the Walk-Forward Lab, the 3-year backfill, the FAIR export, and the UI tooltips. The suite currently collects **253 tests** locally. On GitHub Actions, which checks out the repository without the local `data/` folder, 9 tests that need the stored database, graph, or Neo4j export are skipped, so **244 tests** run there.

## Optional: Import into Neo4j with Docker

The export in `data/exports/neo4j/` contains:

- node files: `nodes_Asset.csv`, `nodes_PriceMovement.csv`, `nodes_NewsArticle.csv`, `nodes_MacroObservation.csv`, `nodes_Source.csv`
- relationship files: `rels_OF_ASSET.csv`, `rels_ASSOCIATED_WITH.csv`, `rels_CITED_IN.csv`
- `import.cypher` (idempotent Neo4j 5 script) and `manifest.json` (schema `1.2`, file counts)

```bash
# 1. Start Neo4j 5 with the export folder mounted as the import directory.
#    Choose your own local password in place of <choose-a-local-password>.
docker run -d --name invest-edu-neo4j \
  -p 7474:7474 -p 7687:7687 \
  -v "$PWD/data/exports/neo4j:/var/lib/neo4j/import:ro" \
  -e NEO4J_AUTH=neo4j/<choose-a-local-password> \
  neo4j:5

# 2. Wait until the database is ready, then run the import script.
docker exec -i invest-edu-neo4j cypher-shell -u neo4j -p <choose-a-local-password> \
  -f /var/lib/neo4j/import/import.cypher

# 3. Check the counts (expected: 3,591 nodes and 4,635 edges for the current export).
docker exec -i invest-edu-neo4j cypher-shell -u neo4j -p <choose-a-local-password> \
  "MATCH (n) RETURN count(n) AS nodes;"
docker exec -i invest-edu-neo4j cypher-shell -u neo4j -p <choose-a-local-password> \
  "MATCH ()-[r]->() RETURN count(r) AS edges;"
```

Neo4j Browser is then available at <http://127.0.0.1:7474/>. Stop and remove the container with `docker rm -f invest-edu-neo4j`.

## Current Data State

Verified on 2026-12-27 (details in [`docs/data_audit.md`](docs/data_audit.md)). The knowledge graph and the Neo4j export use schema **v1.2**.

| Item | Count |
|---|---:|
| Daily prices | 617 (`BTC` 365, `XAU` 252) |
| Price movements | 105 (`XAU` 81, `BTC` 24) |
| News articles | 1,412 (1,704 article-category rows) |
| Macro observations | 656 (`DFF`, `CPIAUCSL`, `DTWEXBGS`) |
| Graph nodes | 3,591 (2 `Asset`, 105 `PriceMovement`, 1,412 `NewsArticle`, 656 `MacroObservation`, 1,416 `Source`) |
| Graph edges | 4,635 (105 `OF_ASSET`, 2,461 `ASSOCIATED_WITH`, 2,069 `CITED_IN`) |
| `ASSOCIATED_WITH` news, `24h_immediate` | 938 |
| `ASSOCIATED_WITH` news, `7d_buildup` | 548 (across 63 of 105 movements) |
| `ASSOCIATED_WITH` macro, `72h_macro` | 975 |
| Temporal leakage violations | 0 |

The Neo4j export in `data/exports/neo4j/` matches `kg.json`. The latest stored prices and news are from 2026-12-24, so the data can be a few days behind; see [Data Freshness and Incremental Refresh](#data-freshness-and-incremental-refresh).

## Project Documentation

- [`docs/data_audit.md`](docs/data_audit.md): verified data audit of the current database, graph, and Neo4j export.
- [`docs/architecture_pipeline.png`](docs/architecture_pipeline.png): diagram of the data pipeline, from the external sources to the knowledge graph and the serving layer.
- [`config/`](config/): pipeline, trusted sources, event categories, macro series, and backtest settings.
- [`.env.example`](.env.example): environment variable template.

## Privacy

The project stores only public market, news, and macro data. It contains no personal data, and configuration files hold no real API keys.

## License

This project is released under the [MIT License](LICENSE). See [`LICENSE`](LICENSE) for the full text.
