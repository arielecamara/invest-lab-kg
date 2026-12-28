"""Mandatory anti-leakage, D+1 execution, no-overlap, 0-trade, and determinism tests."""

from __future__ import annotations

from pathlib import Path

from invest_edu_kg.backtest.engine import run_walk_forward_backtest
from invest_edu_kg.backtest.pit import PointInTimeView
from invest_edu_kg.storage.db import init_db, session


def _seed_market_db(db_path: Path) -> None:
    init_db(db_path)
    with session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source, description)
            VALUES ('XAU', 'Gold', 'commodity', 'USD', 'yahoo_finance', 'Gold spot proxy'),
                   ('BTC', 'Bitcoin', 'crypto', 'USD', 'coingecko', 'Bitcoin')
            """
        )
        conn.execute(
            """
            INSERT INTO sources (source_id, source_type, publisher, trust_tier, title, url, published_at_utc, retrieved_at_utc)
            VALUES ('src_px', 'price_provider', 'Yahoo Finance', 1, 'Gold', 'https://finance.yahoo.com', NULL, '2026-01-01T00:00:00Z'),
                   ('src_gdelt_1', 'news_article', 'reuters.com', 1, 'Fed cuts rates', 'https://www.reuters.com/fed', '2026-01-02T14:00:00Z', '2026-01-02T15:00:00Z'),
                   ('src_gdelt_2', 'news_article', 'reuters.com', 1, 'Fed follow up', 'https://www.reuters.com/fed2', '2026-01-04T14:00:00Z', '2026-01-04T15:00:00Z'),
                   ('src_fred', 'macro_provider', 'FRED', 1, 'FRED', 'https://fred.stlouisfed.org', NULL, '2026-01-01T00:00:00Z')
            """
        )
        # 10 consecutive trading days with known closes
        prices = [
            ("2026-01-01T23:59:59Z", 2000.0),
            ("2026-01-02T23:59:59Z", 2020.0),  # Signal D = Jan 02 -> Entry D+1 = Jan 03 (2100.0)
            ("2026-01-03T23:59:59Z", 2100.0),  # Entry day (D+1)
            ("2026-01-04T23:59:59Z", 2120.0),  # Overlapping signal here must NOT open a second trade
            ("2026-01-05T23:59:59Z", 2150.0),
            ("2026-01-06T23:59:59Z", 2205.0),  # Exit day (entry_idx=2 + holding_days=3 -> idx=5)
            ("2026-01-07T23:59:59Z", 2190.0),
            ("2026-01-08T23:59:59Z", 2210.0),
            ("2026-01-09T23:59:59Z", 2230.0),
            ("2026-01-10T23:59:59Z", 2250.0),
        ]
        for ts, px in prices:
            conn.execute(
                """
                INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc)
                VALUES ('XAU', ?, '1d', ?, 'USD', 'src_px', '2026-01-11T00:00:00Z')
                """,
                (ts, px),
            )
        # Article 1: published on Jan 02 before close (visible at Jan 02 close)
        conn.execute(
            """
            INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc)
            VALUES ('na_11111111', 'Fed signals rate cut', 'central_banks_rates', '2026-01-02T14:00:00Z',
                    'https://www.reuters.com/fed', 'test', '2026-01-02T15:00:00Z')
            """
        )
        conn.execute(
            """INSERT INTO article_categories (article_id, category, matched_terms) VALUES ('na_11111111', 'central_banks_rates', '["fed"]')"""
        )
        conn.execute(
            "INSERT INTO article_sources (article_id, source_id) VALUES ('na_11111111', 'src_gdelt_1')"
        )
        # Article 2: published on Jan 04 while already in position (must NOT cause overlapping trade)
        conn.execute(
            """
            INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc)
            VALUES ('na_22222222', 'Fed follow-up statement', 'central_banks_rates', '2026-01-04T14:00:00Z',
                    'https://www.reuters.com/fed2', 'test', '2026-01-04T15:00:00Z')
            """
        )
        conn.execute(
            """INSERT INTO article_categories (article_id, category, matched_terms) VALUES ('na_22222222', 'central_banks_rates', '["fed"]')"""
        )
        conn.execute(
            "INSERT INTO article_sources (article_id, source_id) VALUES ('na_22222222', 'src_gdelt_2')"
        )
        # Macro observation released on Jan 05
        conn.execute(
            """
            INSERT INTO macro_observations
              (macro_id, series_id, name, observation_date, realtime_start, realtime_end,
               observed_at_utc, released_at_utc, release_estimated, value, unit, source_id, ingested_at_utc)
            VALUES ('mo_DFF_20260104_20260105', 'DFF', 'Federal Funds Effective Rate',
                    '2026-01-04', '2026-01-05', '2026-01-10',
                    '2026-01-04T00:00:00Z', '2026-01-05T12:00:00Z', 0, 3.75, 'percent',
                    'src_fred', '2026-01-05T13:00:00Z')
            """
        )


def test_pit_future_article_and_macro_invisible(tmp_path: Path) -> None:
    db_path = tmp_path / "market.db"
    _seed_market_db(db_path)
    pit = PointInTimeView(db_path)

    # At Jan 02 10:00 UTC, article published at Jan 02 14:00 UTC is in the future -> invisible
    assert pit.articles_as_of("central_banks_rates", "2026-01-02T10:00:00Z", lookback_hours=24) == []
    # At Jan 02 23:59:59 UTC, article is visible
    visible = pit.articles_as_of("central_banks_rates", "2026-01-02T23:59:59Z", lookback_hours=24)
    assert [a["article_id"] for a in visible] == ["na_11111111"]

    # Macro released at Jan 05 12:00 UTC must be invisible at Jan 05 11:59:59 UTC
    assert pit.macros_as_of("2026-01-05T11:59:59Z", lookback_hours=72) == []
    macros = pit.macros_as_of("2026-01-05T12:00:00Z", lookback_hours=72)
    assert [m["macro_id"] for m in macros] == ["mo_DFF_20260104_20260105"]


def test_future_news_never_leaks_into_earlier_backtest_decisions(tmp_path: Path) -> None:
    db_path = tmp_path / "market.db"
    _seed_market_db(db_path)

    base = run_walk_forward_backtest(
        db_path,
        asset_id="XAU",
        signal_category="central_banks_rates",
        holding_days=3,
        lookback_hours=24,
        transaction_cost_pct=0.0,
        initial_capital=10000.0,
    )

    # Insert a synthetic future article on Jan 09 (after the Jan 02-06 trade already closed)
    with session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc)
            VALUES ('na_99999999', 'Future shock', 'central_banks_rates', '2026-01-09T10:00:00Z',
                    'https://www.reuters.com/future', 'test', '2026-01-09T11:00:00Z')
            """
        )
        conn.execute(
            """INSERT INTO article_categories (article_id, category, matched_terms) VALUES ('na_99999999', 'central_banks_rates', '["fed"]')"""
        )

    after = run_walk_forward_backtest(
        db_path,
        asset_id="XAU",
        signal_category="central_banks_rates",
        holding_days=3,
        lookback_hours=24,
        transaction_cost_pct=0.0,
        initial_capital=10000.0,
    )

    # Trade #1 must be byte-for-byte identical — future article cannot alter earlier decisions
    assert after["trades"][0] == base["trades"][0]
    # Equity curve up through Jan 09 must be identical
    base_eq = dict(base["results"][0]["equity_curve"])
    after_eq = dict(after["results"][0]["equity_curve"])
    for day in ("2026-01-01T23:59:59Z", "2026-01-02T23:59:59Z", "2026-01-03T23:59:59Z", "2026-01-06T23:59:59Z", "2026-01-09T23:59:59Z"):
        assert after_eq[day] == base_eq[day]


def test_strict_d_plus_1_execution_and_no_overlap(tmp_path: Path) -> None:
    db_path = tmp_path / "market.db"
    _seed_market_db(db_path)

    res = run_walk_forward_backtest(
        db_path,
        asset_id="XAU",
        signal_category="central_banks_rates",
        holding_days=3,
        lookback_hours=24,
        transaction_cost_pct=0.0,
        initial_capital=10000.0,
    )

    # Only 1 trade should fire because Jan 04 signal occurred while holding Jan 03 -> Jan 06
    assert len(res["trades"]) == 1
    t = res["trades"][0]
    assert t["signal_date_utc"] == "2026-01-02T23:59:59Z"
    assert t["entry_date_utc"] == "2026-01-03T23:59:59Z"  # Strictly D+1, NOT Jan 02
    assert t["entry_price"] == 2100.0
    assert t["exit_date_utc"] == "2026-01-06T23:59:59Z"
    assert t["exit_price"] == 2205.0
    assert t["holding_days"] == 3
    # (2205 / 2100 - 1) * 100 = +5.0%
    assert t["net_return_pct"] == 5.0
    assert res["results"][0]["total_return_pct"] == 5.0


def test_zero_trades_honest_result(tmp_path: Path) -> None:
    db_path = tmp_path / "market.db"
    _seed_market_db(db_path)

    res = run_walk_forward_backtest(
        db_path,
        asset_id="XAU",
        signal_category="hacks_incidents",
        holding_days=5,
        lookback_hours=24,
        transaction_cost_pct=0.0,
        initial_capital=10000.0,
    )
    sig = res["results"][0]
    assert sig["n_trades"] == 0
    assert sig["total_return_pct"] == 0.0
    assert sig["final_equity"] == 10000.0
    assert sig["hit_rate"] is None
    assert res["trades"] == []
    assert "0 trades" in (res["notice"] or "")


def test_transaction_cost_and_determinism(tmp_path: Path) -> None:
    db_path = tmp_path / "market.db"
    _seed_market_db(db_path)

    r_free_1 = run_walk_forward_backtest(
        db_path,
        asset_id="XAU",
        signal_category="central_banks_rates",
        holding_days=3,
        transaction_cost_pct=0.0,
    )
    r_free_2 = run_walk_forward_backtest(
        db_path,
        asset_id="XAU",
        signal_category="central_banks_rates",
        holding_days=3,
        transaction_cost_pct=0.0,
    )
    assert r_free_1 == r_free_2

    r_cost = run_walk_forward_backtest(
        db_path,
        asset_id="XAU",
        signal_category="central_banks_rates",
        holding_days=3,
        transaction_cost_pct=0.50,
    )
    assert r_cost["results"][0]["final_equity"] < r_free_1["results"][0]["final_equity"]
    assert r_cost["trades"][0]["net_return_pct"] < r_free_1["trades"][0]["net_return_pct"]
