"""Unit tests for trusted-sources tiering, multi-category classification, and FRED skip."""

from datetime import date

from invest_edu_kg.config import (
    find_project_root,
    load_event_categories,
    load_macro_series,
    load_trusted_sources,
)
from invest_edu_kg.ingestion.base import CachedHttpClient
from invest_edu_kg.ingestion.classify import classify_article
from invest_edu_kg.ingestion.fred import ingest_fred_macro
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session


def test_trusted_sources_tiers_and_multi_category_classification():
    cfg_dir = find_project_root() / "config"
    trusted = load_trusted_sources(cfg_dir)
    cats = load_event_categories(cfg_dir)

    # Multi-category article matching BOTH central_banks_rates and inflation
    r_multi = classify_article(
        title="ECB signals interest rate cut as eurozone CPI inflation cools",
        url="https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.mp260101.en.html",
        domain="ecb.europa.eu",
        trusted_config=trusted,
        categories_config=cats,
    )
    assert r_multi is not None
    assert r_multi.trust_tier == 1
    assert r_multi.primary_category == "central_banks_rates"
    assert set(r_multi.categories) == {"central_banks_rates", "inflation"}

    # Tier 2 wire (subdomain)
    r2 = classify_article(
        title="US CPI inflation rises faster than expected in January",
        url="https://markets.reuters.com/article/us-cpi",
        domain="markets.reuters.com",
        trusted_config=trusted,
        categories_config=cats,
    )
    assert r2 is not None
    assert r2.trust_tier == 2
    assert r2.categories == ["inflation"]

    # Tier 3 specialist press
    r3 = classify_article(
        title="Spot Bitcoin ETF sees record BlackRock inflows",
        url="https://www.coindesk.com/markets/2026/01/10/btc-etf",
        domain="coindesk.com",
        trusted_config=trusted,
        categories_config=cats,
    )
    assert r3 is not None
    assert r3.trust_tier == 3
    assert r3.categories == ["etfs_institutional"]

    # Untrusted domain must be rejected
    r_untrusted = classify_article(
        title="Federal Reserve cuts interest rates by 50 bps",
        url="https://random-crypto-blog.example/post",
        domain="random-crypto-blog.example",
        trusted_config=trusted,
        categories_config=cats,
    )
    assert r_untrusted is None


def test_fred_skips_gracefully_without_api_key(tmp_path):
    db_path = tmp_path / "fred.db"
    init_db(db_path)
    macro_cfg = load_macro_series(find_project_root() / "config")

    with session(db_path) as conn, CachedHttpClient() as client:
        res = ingest_fred_macro(
            conn,
            client,
            tmp_path / "cache",
            macro_config=macro_cfg,
            api_key=None,
            from_date=date(2025, 12, 24),
            to_date=date(2026, 12, 24),
        )
        assert res["status"] == "skipped"
        ck = repo.get_checkpoint_status(conn, "fred", "2025-12-24_2026-12-24")
        assert ck == "skipped"
