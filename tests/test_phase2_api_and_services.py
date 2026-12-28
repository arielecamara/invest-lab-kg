"""Isolated API, Read-Only DB safety, Paper Portfolio, GraphRAG, and Compliance tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.compliance import FRED_ATTRIBUTION_TEXT, FRED_TERMS_URL
from invest_edu_kg.config import Settings, find_project_root
from invest_edu_kg.storage.db import init_db, session
from invest_edu_kg.storage.readonly import connect_readonly


def _make_isolated_env(tmp_path: Path) -> tuple[Settings, TestClient]:
    root = find_project_root()
    market_db = tmp_path / "invest_edu.db"
    paper_db = tmp_path / "paper_portfolio.db"
    graph_json = tmp_path / "kg.json"
    graph_json.write_text('{"nodes": [{"id": "asset:XAU"}], "links": []}', encoding="utf-8")

    init_db(market_db)
    with session(market_db) as conn:
        conn.execute(
            """
            INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source, description)
            VALUES ('XAU', 'Gold', 'commodity', 'USD', 'yahoo_finance', 'Gold'),
                   ('BTC', 'Bitcoin', 'crypto', 'USD', 'coingecko', 'Bitcoin')
            """
        )
        conn.execute(
            """
            INSERT INTO sources (source_id, source_type, publisher, trust_tier, title, url, published_at_utc, retrieved_at_utc)
            VALUES ('src_px', 'price_provider', 'Yahoo', 1, 'Prices', 'https://finance.yahoo.com', NULL, '2026-01-01T00:00:00Z'),
                   ('src_news_1', 'news_article', 'reuters.com', 1, 'Inflation cools', 'https://www.reuters.com/cpi', '2026-02-02T14:00:00Z', '2026-02-02T15:00:00Z'),
                   ('src_news_future', 'news_article', 'cnbc.com', 2, 'Future news', 'https://www.cnbc.com/future', '2026-02-03T10:00:00Z', '2026-02-03T11:00:00Z'),
                   ('src_fred', 'macro_provider', 'FRED (St. Louis Fed)', 1, 'FRED', 'https://fred.stlouisfed.org', NULL, '2026-02-01T00:00:00Z')
            """
        )
        for day, xau_px, btc_px in [
            ("2026-02-01T23:59:59Z", 2500.0, 80000.0),
            ("2026-02-02T23:59:59Z", 2600.0, 85000.0),
            ("2026-02-03T23:59:59Z", 2620.0, 84000.0),
            ("2026-02-04T23:59:59Z", 2650.0, 86000.0),
        ]:
            conn.execute(
                "INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc) VALUES ('XAU', ?, '1d', ?, 'USD', 'src_px', '2026-02-05T00:00:00Z')",
                (day, xau_px),
            )
            conn.execute(
                "INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc) VALUES ('BTC', ?, '1d', ?, 'USD', 'src_px', '2026-02-05T00:00:00Z')",
                (day, btc_px),
            )
        # Movement 1 (with valid article + macro + synthetic future article that must be filtered)
        conn.execute(
            """
            INSERT INTO price_movements
              (movement_id, asset_id, window_start_utc, window_end_utc, start_price, end_price,
               return_pct, direction, threshold_pct, detection_rule, detected_at_utc)
            VALUES
              ('pm_XAU_20260202T235959Z', 'XAU', '2026-02-01T23:59:59Z', '2026-02-02T23:59:59Z',
               2500.0, 2600.0, 4.0, 'up', 1.5, 'daily_close_to_close_abs_return_v1', '2026-02-05T00:00:00Z'),
              ('pm_BTC_20260202T235959Z', 'BTC', '2026-02-01T23:59:59Z', '2026-02-02T23:59:59Z',
               80000.0, 85000.0, 6.25, 'up', 5.0, 'daily_close_to_close_abs_return_v1', '2026-02-05T00:00:00Z')
            """
        )
        # Multi-category article inside window
        conn.execute(
            """
            INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc)
            VALUES ('na_aaaa1111', 'CPI inflation cools ahead of Fed meeting', 'inflation', '2026-02-02T14:00:00Z',
                    'https://www.reuters.com/cpi', 'test', '2026-02-02T15:00:00Z'),
                   ('na_bbbb2222', 'Next-day article after close', 'inflation', '2026-02-03T10:00:00Z',
                    'https://www.cnbc.com/future', 'test', '2026-02-03T11:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO article_categories (article_id, category, matched_terms)
            VALUES ('na_aaaa1111', 'inflation', '["cpi"]'),
                   ('na_aaaa1111', 'central_banks_rates', '["fed"]'),
                   ('na_bbbb2222', 'inflation', '["cpi"]')
            """
        )
        conn.execute(
            """
            INSERT INTO article_sources (article_id, source_id)
            VALUES ('na_aaaa1111', 'src_news_1'),
                   ('na_bbbb2222', 'src_news_future')
            """
        )
        conn.execute(
            """
            INSERT INTO article_movement_links (article_id, movement_id, lag_hours, in_window, category_match, link_rule)
            VALUES ('na_aaaa1111', 'pm_XAU_20260202T235959Z', 10.0, 1, 1, 'strict_utc_lookback_24h_v1'),
                   ('na_bbbb2222', 'pm_XAU_20260202T235959Z', 0.0, 0, 1, 'injected_future_test')
            """
        )
        conn.execute(
            """
            INSERT INTO macro_observations
              (macro_id, series_id, name, observation_date, realtime_start, realtime_end,
               observed_at_utc, released_at_utc, release_estimated, value, unit, source_id, ingested_at_utc)
            VALUES ('mo_CPIAUCSL_20260101_20260202', 'CPIAUCSL', 'US CPI', '2026-01-01',
                    '2026-02-02', '2026-12-24', '2026-01-01T00:00:00Z', '2026-02-02T13:30:00Z',
                    0, 315.4, 'index', 'src_fred', '2026-02-02T14:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO macro_movement_links (macro_id, movement_id, lag_hours, link_rule)
            VALUES ('mo_CPIAUCSL_20260101_20260202', 'pm_XAU_20260202T235959Z', 10.5, 'strict_utc_macro_lookback_72h_v1')
            """
        )

    settings = Settings(
        project_root=root,
        config_dir=root / "config",
        data_dir=tmp_path,
        sqlite_path=market_db,
        paper_portfolio_db_path=paper_db,
        cache_dir=tmp_path / "cache",
        graph_path=graph_json,
        neo4j_export_dir=tmp_path / "neo4j",
        coingecko_demo_api_key=None,
        fred_api_key=None,
    )
    app = create_app(settings)
    return settings, TestClient(app)


def test_readonly_connection_blocks_writes(tmp_path: Path) -> None:
    settings, _ = _make_isolated_env(tmp_path)
    conn = connect_readonly(settings.sqlite_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM assets")
    finally:
        conn.close()


def test_health_openapi_and_ui_compliance(tmp_path: Path) -> None:
    _, client = _make_isolated_env(tmp_path)

    r_health = client.get("/api/v1/health")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["status"] == "ok"
    assert h["db_ready"] is True
    assert h["db_mode"] == "read_only"
    assert h["features"]["phase2_tip_check"] is False
    assert h["features"]["llm_synthesis_enabled"] is False
    assert h["compliance"]["fred_attribution_text"] == FRED_ATTRIBUTION_TEXT

    r_openapi = client.get("/openapi.json")
    assert r_openapi.status_code == 200
    assert "/api/v1/explain" in r_openapi.json()["paths"]
    assert "/api/v1/tips/check" not in r_openapi.json()["paths"]

    r_html = client.get("/")
    assert r_html.status_code == 200
    html = r_html.text
    assert "EU MiFID II / MAR / AFM" in html
    assert "This product uses the FRED" in html
    assert "not endorsed or certified by the Federal Reserve Bank of St. Louis." in html
    assert FRED_TERMS_URL in html
    # Stage 2 redesign: the approved tabs replace the old "Check a Tip" tab.
    for label in ("Start &amp; Learn", "Market Replay", "Year Archive", "Architecture", "Invest Lab"):
        assert label in html, label
    assert "influencer" not in html.lower()


def test_onboarding_glossary_and_boundary_edit(tmp_path: Path) -> None:
    _, client = _make_isolated_env(tmp_path)
    resp = client.get("/api/v1/onboarding")
    assert resp.status_code == 200
    data = resp.json()

    terms = {g["term"] for g in data["glossary"]}
    assert terms == {
        "Simulated Balance",
        "Knowledge Graph",
        "Anti-Leakage",
        "Deterministic",
        "ALFRED Macro Vintage",
    }
    never_text = " ".join(data["educational_boundary"]["what_this_app_never_does"]).lower()
    assert "influencer" not in never_text
    assert "social-media" not in never_text


def test_paper_portfolio_buy_sell_reset_and_indexed(tmp_path: Path) -> None:
    _, client = _make_isolated_env(tmp_path)

    # Reset to $5,000
    r_reset = client.post("/api/v1/wallet/reset", json={"initial_balance": 5000.0})
    assert r_reset.status_code == 200
    assert r_reset.json()["cash_balance"] == 5000.0

    # Buy $2,500 of XAU at historical date 2026-02-01 (price = 2500 -> 1.0 unit)
    r_buy = client.post(
        "/api/v1/wallet/trades",
        json={"asset_id": "XAU", "side": "buy", "notional_usd": 2500.0, "price_date": "2026-02-01"},
    )
    assert r_buy.status_code == 200
    buy_data = r_buy.json()
    assert buy_data["trade"]["quantity"] == 1.0
    assert buy_data["trade"]["price"] == 2500.0
    # Marked to latest price (2650.0) -> unrealized P&L = +150.0
    assert buy_data["portfolio"]["unrealized_pnl"] == 150.0
    assert buy_data["portfolio"]["total_value"] == 5150.0

    # Insufficient funds check
    r_over = client.post(
        "/api/v1/wallet/trades",
        json={"asset_id": "BTC", "side": "buy", "notional_usd": 99999.0},
    )
    assert r_over.status_code == 400
    assert r_over.json()["error"]["code"] == "INSUFFICIENT_FUNDS"

    # Sell 0.5 XAU at latest price (2650.0) -> realized P&L = (2650 - 2500) * 0.5 = +75.0
    r_sell = client.post(
        "/api/v1/wallet/trades",
        json={"asset_id": "XAU", "side": "sell", "quantity": 0.5},
    )
    assert r_sell.status_code == 200
    assert r_sell.json()["trade"]["realized_pnl"] == 75.0
    assert r_sell.json()["portfolio"]["realized_pnl"] == 75.0

    # Trade log has 2 trades
    r_log = client.get("/api/v1/wallet/trades")
    assert r_log.status_code == 200
    assert len(r_log.json()["trades"]) == 2

    # 12-month indexed comparison
    r_idx = client.get("/api/v1/assets/compare/indexed")
    assert r_idx.status_code == 200
    idx = r_idx.json()
    assert idx["series"]["XAU"][0]["indexed"] == 100.0
    assert idx["series"]["BTC"][0]["indexed"] == 100.0


def test_graphrag_explainer_decision6_and_anti_leakage(tmp_path: Path) -> None:
    _, client = _make_isolated_env(tmp_path)

    r_exp = client.post(
        "/api/v1/explain",
        json={"movement_id": "pm_XAU_20260202T235959Z", "lookback_hours": 24},
    )
    assert r_exp.status_code == 200
    data = r_exp.json()
    assert data["status"] == "ok"
    assert data["mode"] == "deterministic"
    # Synthetic future article na_bbbb2222 must have been defensively filtered out!
    assert [e["article_id"] for e in data["events"]] == ["na_aaaa1111"]
    assert data["anti_leakage"]["filtered_future_articles"] == 1
    assert set(data["events"][0]["categories"]) == {"inflation", "central_banks_rates"}
    assert data["events"][0]["trust_tier"] == 1
    assert data["events"][0]["url"] == "https://www.reuters.com/cpi"

    # MacroObservation has ALFRED vintage dates
    assert len(data["macro_context"]) == 1
    assert data["macro_context"][0]["realtime_start"] == "2026-02-02"
    assert data["macro_context"][0]["realtime_end"] == "2026-12-24"

    # Decision 6: NO MacroObservation -> Asset OF_ASSET edge in KG neighborhood
    for edge in data["graph"]["edges"]:
        assert not (edge["source"].startswith("macro:") and edge["target"].startswith("asset:"))
        if edge["type"] == "OF_ASSET":
            assert edge["source"].startswith("movement:")
            assert edge["target"].startswith("asset:")

    # Empty-window movement returns status=no_recorded_events with honest notice
    r_empty = client.post(
        "/api/v1/explain",
        json={"movement_id": "pm_BTC_20260202T235959Z"},
    )
    assert r_empty.status_code == 200
    empty = r_empty.json()
    assert empty["status"] == "no_recorded_events"
    assert empty["notice"] is not None


def test_backtest_api_roundtrip(tmp_path: Path) -> None:
    _, client = _make_isolated_env(tmp_path)

    r_cfg = client.get("/api/v1/backtests/config")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["defaults"]["holding_days"] == 5

    r_run = client.post(
        "/api/v1/backtests",
        json={
            "asset_id": "XAU",
            "signal_category": "inflation",
            "holding_days": 1,
            "apply_transaction_cost": True,
            "transaction_cost_pct": 0.1,
        },
    )
    assert r_run.status_code == 200
    payload = r_run.json()
    assert payload["status"] == "done"
    assert payload["anti_leakage"]["execution_rule"] == "next_trading_day_D+1"
    run_id = payload["run_id"]

    r_get = client.get(f"/api/v1/backtests/{run_id}")
    assert r_get.status_code == 200
    assert r_get.json()["run_id"] == run_id
