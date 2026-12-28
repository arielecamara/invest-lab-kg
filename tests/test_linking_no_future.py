"""Unit tests for strict anti-leakage UTC lookback linking and in_window semantics (Decision 6)."""

from invest_edu_kg.config import (
    find_project_root,
    load_event_categories,
    load_macro_series,
    load_pipeline_config,
)
from invest_edu_kg.ingestion.linking import link_events_and_macro
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session


def test_strict_no_future_and_in_window_distinction(tmp_path):
    db_path = tmp_path / "link.db"
    init_db(db_path)
    cfg_dir = find_project_root() / "config"
    pipeline_cfg = load_pipeline_config(cfg_dir)
    cat_cfg = load_event_categories(cfg_dir)
    macro_cfg = load_macro_series(cfg_dir)

    with session(db_path) as conn:
        repo.upsert_asset(conn, asset_id="XAU", name="Gold", asset_class="commodity", quote_currency="USD", price_source="yahoo_finance_gc_f")
        repo.upsert_price_movement(
            conn,
            {
                "movement_id": "pm_XAU_20260210T235959Z",
                "asset_id": "XAU",
                "window_start_utc": "2026-02-09T23:59:59Z",
                "window_end_utc": "2026-02-10T23:59:59Z",
                "start_price": 2800.0,
                "end_price": 2860.0,
                "return_pct": 2.142857,
                "direction": "up",
                "threshold_pct": 1.5,
                "detection_rule": "daily_close_to_close_abs_return_v1",
                "detected_at_utc": "2026-02-11T00:00:00Z",
            },
        )

        # 1. Published during movement day -> in_window = 1, lag = 10h
        repo.upsert_news_article(
            conn,
            article_id="na_in_window",
            title="Federal Reserve signals rate cut",
            primary_category="central_banks_rates",
            categories=["central_banks_rates"],
            published_at_utc="2026-02-10T13:59:59Z",
            url="https://www.reuters.com/in-window",
            classifier="test",
            ingested_at_utc="2026-02-11T00:00:00Z",
        )
        # 2. Published in 24h lookback strictly BEFORE window_start_utc -> in_window = 0, lag = 34h
        repo.upsert_news_article(
            conn,
            article_id="na_pre_window",
            title="US inflation heats up before Fed meeting",
            primary_category="central_banks_rates",
            categories=["central_banks_rates", "inflation"],
            published_at_utc="2026-02-09T13:59:59Z",
            url="https://www.reuters.com/pre-window",
            classifier="test",
            ingested_at_utc="2026-02-11T00:00:00Z",
        )
        # 3. Future article (+1 second after window_end_utc) -> MUST NOT BE LINKED
        repo.upsert_news_article(
            conn,
            article_id="na_future",
            title="Federal Reserve surprise announcement",
            primary_category="central_banks_rates",
            categories=["central_banks_rates"],
            published_at_utc="2026-02-11T00:00:00Z",
            url="https://www.reuters.com/future",
            classifier="test",
            ingested_at_utc="2026-02-11T00:00:00Z",
        )
        # 4. Stale article (>24h before window_start_utc) -> MUST NOT BE LINKED
        repo.upsert_news_article(
            conn,
            article_id="na_stale",
            title="Federal Reserve earlier remarks",
            primary_category="central_banks_rates",
            categories=["central_banks_rates"],
            published_at_utc="2026-02-08T23:59:58Z",
            url="https://www.reuters.com/stale",
            classifier="test",
            ingested_at_utc="2026-02-11T00:00:00Z",
        )
        # 5. Irrelevant category for XAU (hacks_incidents is BTC-only) -> MUST NOT BE LINKED
        repo.upsert_news_article(
            conn,
            article_id="na_irrelevant",
            title="Crypto exchange hack drains wallet",
            primary_category="hacks_incidents",
            categories=["hacks_incidents"],
            published_at_utc="2026-02-10T15:00:00Z",
            url="https://www.coindesk.com/hack",
            classifier="test",
            ingested_at_utc="2026-02-11T00:00:00Z",
        )

        res = link_events_and_macro(conn, pipeline_cfg, cat_cfg, macro_cfg, rebuild=True)
        assert res["article_movement_links"] == 2

        linked = {
            r["article_id"]: dict(r)
            for r in conn.execute("SELECT article_id, lag_hours, in_window, category_match FROM article_movement_links")
        }
        assert set(linked.keys()) == {"na_in_window", "na_pre_window"}
        assert linked["na_in_window"]["in_window"] == 1
        assert linked["na_in_window"]["lag_hours"] == 10.0
        assert linked["na_pre_window"]["in_window"] == 0
        assert linked["na_pre_window"]["lag_hours"] == 34.0
