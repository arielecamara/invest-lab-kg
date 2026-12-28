-- invest-edu-kg SQLite schema (Decision 6: NewsArticle, MacroObservation with ALFRED vintages, multi-category)
-- Canonical UTC timestamps everywhere: YYYY-MM-DDTHH:MM:SSZ

CREATE TABLE IF NOT EXISTS assets (
  asset_id        TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  asset_class     TEXT NOT NULL CHECK (asset_class IN ('crypto','commodity')),
  quote_currency  TEXT NOT NULL DEFAULT 'USD',
  price_source    TEXT NOT NULL,
  description     TEXT
);

CREATE TABLE IF NOT EXISTS sources (
  source_id        TEXT PRIMARY KEY,
  source_type      TEXT NOT NULL CHECK (source_type IN ('news_article','price_provider','macro_provider')),
  publisher        TEXT,
  trust_tier       INTEGER CHECK (trust_tier IS NULL OR trust_tier IN (1, 2, 3)),
  title            TEXT,
  url              TEXT NOT NULL,
  published_at_utc TEXT CHECK (
    published_at_utc IS NULL OR
    published_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  retrieved_at_utc TEXT NOT NULL CHECK (
    retrieved_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  licence_note     TEXT
);

CREATE TABLE IF NOT EXISTS prices (
  price_id         INTEGER PRIMARY KEY,
  asset_id         TEXT NOT NULL REFERENCES assets(asset_id),
  observed_at_utc  TEXT NOT NULL CHECK (
    observed_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  granularity      TEXT NOT NULL DEFAULT '1d' CHECK (granularity IN ('1d','1h')),
  price            REAL NOT NULL CHECK (price > 0),
  currency         TEXT NOT NULL DEFAULT 'USD',
  source_id        TEXT NOT NULL REFERENCES sources(source_id),
  source_native_ts TEXT,
  ingested_at_utc  TEXT NOT NULL CHECK (
    ingested_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  UNIQUE (asset_id, granularity, observed_at_utc)
);
CREATE INDEX IF NOT EXISTS ix_prices_asset_time ON prices(asset_id, granularity, observed_at_utc);

CREATE TABLE IF NOT EXISTS price_movements (
  movement_id      TEXT PRIMARY KEY,
  asset_id         TEXT NOT NULL REFERENCES assets(asset_id),
  window_start_utc TEXT NOT NULL CHECK (
    window_start_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  window_end_utc   TEXT NOT NULL CHECK (
    window_end_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  start_price      REAL NOT NULL,
  end_price        REAL NOT NULL,
  return_pct       REAL NOT NULL,
  direction        TEXT NOT NULL CHECK (direction IN ('up','down')),
  threshold_pct    REAL NOT NULL,
  detection_rule   TEXT NOT NULL,
  detected_at_utc  TEXT NOT NULL CHECK (
    detected_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  CHECK (window_start_utc < window_end_utc),
  UNIQUE (asset_id, window_start_utc, window_end_utc, detection_rule)
);
CREATE INDEX IF NOT EXISTS ix_movements_asset_end ON price_movements(asset_id, window_end_utc);

CREATE TABLE IF NOT EXISTS news_articles (
  article_id       TEXT PRIMARY KEY,
  title            TEXT NOT NULL,
  primary_category TEXT NOT NULL CHECK (primary_category IN (
                     'central_banks_rates','inflation','geopolitics',
                     'crypto_regulation','etfs_institutional','hacks_incidents')),
  published_at_utc TEXT NOT NULL CHECK (
    published_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  occurred_at_utc  TEXT CHECK (
    occurred_at_utc IS NULL OR
    occurred_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  language         TEXT,
  source_country   TEXT,
  url              TEXT NOT NULL,
  classifier       TEXT NOT NULL,
  classifier_terms TEXT,
  summary          TEXT,
  ingested_at_utc  TEXT NOT NULL CHECK (
    ingested_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  )
);
CREATE INDEX IF NOT EXISTS ix_articles_published ON news_articles(published_at_utc);
CREATE INDEX IF NOT EXISTS ix_articles_primary_cat_pub ON news_articles(primary_category, published_at_utc);

CREATE TABLE IF NOT EXISTS article_categories (
  article_id    TEXT NOT NULL REFERENCES news_articles(article_id) ON DELETE CASCADE,
  category      TEXT NOT NULL CHECK (category IN (
                  'central_banks_rates','inflation','geopolitics',
                  'crypto_regulation','etfs_institutional','hacks_incidents')),
  matched_terms TEXT,
  PRIMARY KEY (article_id, category)
);
CREATE INDEX IF NOT EXISTS ix_article_categories_cat ON article_categories(category, article_id);

CREATE TABLE IF NOT EXISTS article_sources (
  article_id TEXT NOT NULL REFERENCES news_articles(article_id) ON DELETE CASCADE,
  source_id  TEXT NOT NULL REFERENCES sources(source_id),
  PRIMARY KEY (article_id, source_id)
);

CREATE TABLE IF NOT EXISTS macro_observations (
  macro_id          TEXT PRIMARY KEY,
  series_id         TEXT NOT NULL,
  name              TEXT NOT NULL,
  observation_date  TEXT NOT NULL,
  realtime_start    TEXT NOT NULL,
  realtime_end      TEXT NOT NULL,
  observed_at_utc   TEXT NOT NULL CHECK (
    observed_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  released_at_utc   TEXT NOT NULL CHECK (
    released_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  release_estimated INTEGER NOT NULL DEFAULT 0 CHECK (release_estimated IN (0,1)),
  value             REAL,
  unit              TEXT,
  previous_value    REAL,
  change_value      REAL,
  source_id         TEXT NOT NULL REFERENCES sources(source_id),
  ingested_at_utc   TEXT NOT NULL CHECK (
    ingested_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  UNIQUE (series_id, observation_date, realtime_start)
);
CREATE INDEX IF NOT EXISTS ix_macro_released ON macro_observations(released_at_utc);
CREATE INDEX IF NOT EXISTS ix_macro_series_vintage ON macro_observations(series_id, observation_date, realtime_start);

CREATE TABLE IF NOT EXISTS article_movement_links (
  article_id     TEXT NOT NULL REFERENCES news_articles(article_id) ON DELETE CASCADE,
  movement_id    TEXT NOT NULL REFERENCES price_movements(movement_id) ON DELETE CASCADE,
  lag_hours      REAL NOT NULL CHECK (lag_hours >= 0),
  in_window      INTEGER NOT NULL CHECK (in_window IN (0,1)),
  category_match INTEGER NOT NULL CHECK (category_match IN (0,1)),
  link_rule      TEXT NOT NULL,
  window         TEXT NOT NULL DEFAULT '24h_immediate',
  PRIMARY KEY (article_id, movement_id)
);

CREATE TABLE IF NOT EXISTS macro_movement_links (
  macro_id     TEXT NOT NULL REFERENCES macro_observations(macro_id) ON DELETE CASCADE,
  movement_id  TEXT NOT NULL REFERENCES price_movements(movement_id) ON DELETE CASCADE,
  lag_hours    REAL NOT NULL CHECK (lag_hours >= 0),
  link_rule    TEXT NOT NULL,
  PRIMARY KEY (macro_id, movement_id)
);

CREATE TABLE IF NOT EXISTS wallet_accounts (
  account_id      TEXT PRIMARY KEY,
  initial_balance REAL NOT NULL CHECK (initial_balance > 0),
  cash_balance    REAL NOT NULL CHECK (cash_balance >= 0),
  currency        TEXT NOT NULL DEFAULT 'USD',
  created_at_utc  TEXT NOT NULL CHECK (
    created_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  reset_at_utc    TEXT CHECK (
    reset_at_utc IS NULL OR
    reset_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  )
);

CREATE TABLE IF NOT EXISTS wallet_positions (
  account_id TEXT NOT NULL REFERENCES wallet_accounts(account_id) ON DELETE CASCADE,
  asset_id   TEXT NOT NULL REFERENCES assets(asset_id),
  quantity   REAL NOT NULL CHECK (quantity >= 0),
  avg_cost   REAL NOT NULL,
  PRIMARY KEY (account_id, asset_id)
);

CREATE TABLE IF NOT EXISTS wallet_trades (
  trade_id              INTEGER PRIMARY KEY,
  account_id            TEXT NOT NULL REFERENCES wallet_accounts(account_id) ON DELETE CASCADE,
  asset_id              TEXT NOT NULL REFERENCES assets(asset_id),
  side                  TEXT NOT NULL CHECK (side IN ('buy','sell')),
  quantity              REAL NOT NULL CHECK (quantity > 0),
  price                 REAL NOT NULL,
  price_observed_at_utc TEXT NOT NULL CHECK (
    price_observed_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  notional              REAL NOT NULL,
  cash_after            REAL NOT NULL,
  executed_at_utc       TEXT NOT NULL CHECK (
    executed_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  origin                TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual','tip_check_prefill'))
);

CREATE TABLE IF NOT EXISTS backtest_runs (
  run_id          TEXT PRIMARY KEY,
  asset_id        TEXT NOT NULL REFERENCES assets(asset_id),
  start_utc       TEXT NOT NULL CHECK (
    start_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  end_utc         TEXT NOT NULL CHECK (
    end_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  params_json     TEXT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('queued','running','done','failed')),
  error_note      TEXT,
  created_at_utc  TEXT NOT NULL CHECK (
    created_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  finished_at_utc TEXT CHECK (
    finished_at_utc IS NULL OR
    finished_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  )
);

CREATE TABLE IF NOT EXISTS backtest_results (
  run_id            TEXT NOT NULL REFERENCES backtest_runs(run_id) ON DELETE CASCADE,
  strategy          TEXT NOT NULL,
  total_return_pct  REAL,
  volatility_pct    REAL,
  max_drawdown_pct  REAL,
  hit_rate          REAL,
  n_trades          INTEGER,
  n_events          INTEGER,
  equity_curve_json TEXT,
  PRIMARY KEY (run_id, strategy)
);

CREATE TABLE IF NOT EXISTS ingestion_checkpoints (
  source               TEXT NOT NULL,
  cursor_or_window_utc TEXT NOT NULL,
  status               TEXT NOT NULL CHECK (status IN ('pending','running','done','failed','skipped')),
  updated_at_utc       TEXT NOT NULL CHECK (
    updated_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  error_note           TEXT,
  PRIMARY KEY (source, cursor_or_window_utc)
);

-- Phase 5A (KG schema v1.2): 7-day narrative buildup links.
-- Kept in a separate table so article_movement_links keeps its (article_id, movement_id)
-- primary key and every existing 24h_immediate query keeps its meaning.
CREATE TABLE IF NOT EXISTS article_movement_buildup_links (
  article_id       TEXT NOT NULL REFERENCES news_articles(article_id) ON DELETE CASCADE,
  movement_id      TEXT NOT NULL REFERENCES price_movements(movement_id) ON DELETE CASCADE,
  buildup_category TEXT NOT NULL CHECK (buildup_category IN (
                     'central_banks_rates','inflation','geopolitics',
                     'crypto_regulation','etfs_institutional','hacks_incidents')),
  lag_hours        REAL NOT NULL CHECK (lag_hours >= 0),
  in_window        INTEGER NOT NULL DEFAULT 0 CHECK (in_window = 0),
  category_match   INTEGER NOT NULL DEFAULT 1 CHECK (category_match IN (0,1)),
  link_rule        TEXT NOT NULL,
  window           TEXT NOT NULL DEFAULT '7d_buildup' CHECK (window = '7d_buildup'),
  buildup_ratio    REAL NOT NULL CHECK (buildup_ratio >= 0),
  days_elevated    INTEGER NOT NULL CHECK (days_elevated >= 0),
  baseline_30d_avg REAL NOT NULL CHECK (baseline_30d_avg >= 0),
  trust_tier       INTEGER NOT NULL CHECK (trust_tier IN (1, 2)),
  PRIMARY KEY (article_id, movement_id)
);
CREATE INDEX IF NOT EXISTS ix_buildup_links_movement ON article_movement_buildup_links(movement_id);

-- Per-movement, per-category buildup statistics (triggered or not) for narrative summaries.
CREATE TABLE IF NOT EXISTS movement_narrative_buildup (
  movement_id        TEXT NOT NULL REFERENCES price_movements(movement_id) ON DELETE CASCADE,
  category           TEXT NOT NULL,
  buildup_count      INTEGER NOT NULL,
  baseline_total     INTEGER NOT NULL,
  baseline_30d_avg   REAL NOT NULL,
  effective_baseline REAL NOT NULL,
  buildup_daily_avg  REAL NOT NULL,
  buildup_ratio      REAL NOT NULL,
  days_elevated      INTEGER NOT NULL,
  baseline_sparse    INTEGER NOT NULL CHECK (baseline_sparse IN (0,1)),
  triggered          INTEGER NOT NULL CHECK (triggered IN (0,1)),
  linked_articles    INTEGER NOT NULL,
  link_rule          TEXT NOT NULL,
  computed_at_utc    TEXT NOT NULL CHECK (
    computed_at_utc GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
  ),
  PRIMARY KEY (movement_id, category)
);
