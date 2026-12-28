"""Phase 3.1: strict read-only enforcement on invest_edu.db and write isolation to the paper DB."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.backtest.engine import run_walk_forward_backtest
from invest_edu_kg.config import Settings, find_project_root
from invest_edu_kg.storage.db import init_db, session
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository, connect_readonly


def _fingerprint(path: Path) -> tuple[str, int, int] | None:
    if not path.exists():
        return None
    st = path.stat()
    return hashlib.sha256(path.read_bytes()).hexdigest(), st.st_size, st.st_mtime_ns


def _assert_wal_has_no_frames(before, after) -> None:
    """SQLite creates empty -wal/-shm sidecars even for mode=ro readers of a WAL-mode DB.

    That is expected; what must never happen is committed frames landing in the WAL.
    """
    if before["-wal"] is None:
        assert after["-wal"] is None or after["-wal"][1] == 0, "frames were written to invest_edu.db-wal"
    else:
        assert after["-wal"] == before["-wal"], "invest_edu.db-wal changed during read operations"


def _db_family(path: Path) -> dict[str, tuple[str, int, int] | None]:
    return {suffix or "db": _fingerprint(Path(str(path) + suffix)) for suffix in ("", "-wal", "-shm")}


def _seed(market_db: Path) -> None:
    init_db(market_db)
    with session(market_db) as conn:
        conn.execute(
            "INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source) VALUES "
            "('XAU', 'Gold', 'commodity', 'USD', 'test'), ('BTC', 'Bitcoin', 'crypto', 'USD', 'test')"
        )
        conn.execute(
            "INSERT INTO sources (source_id, source_type, publisher, trust_tier, url, retrieved_at_utc) VALUES "
            "('src_px', 'price_provider', 'test', 1, 'https://example.com', '2026-01-01T00:00:00Z'), "
            "('src_news', 'news_article', 'reuters.com', 1, 'https://www.reuters.com/a', '2026-02-02T15:00:00Z')"
        )
        for day, x, b in [
            ("2026-02-01T23:59:59Z", 2500.0, 80000.0),
            ("2026-02-02T23:59:59Z", 2600.0, 85000.0),
            ("2026-02-03T23:59:59Z", 2620.0, 84000.0),
            ("2026-02-04T23:59:59Z", 2650.0, 86000.0),
        ]:
            for aid, px in (("XAU", x), ("BTC", b)):
                conn.execute(
                    "INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc) "
                    "VALUES (?, ?, '1d', ?, 'USD', 'src_px', '2026-02-05T00:00:00Z')",
                    (aid, day, px),
                )
        conn.execute(
            "INSERT INTO price_movements (movement_id, asset_id, window_start_utc, window_end_utc, start_price, end_price, "
            "return_pct, direction, threshold_pct, detection_rule, detected_at_utc) VALUES "
            "('pm_XAU_20260202T235959Z', 'XAU', '2026-02-01T23:59:59Z', '2026-02-02T23:59:59Z', 2500, 2600, 4.0, 'up', 1.5, "
            "'daily_close_to_close_abs_return_v1', '2026-02-05T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc) "
            "VALUES ('na_aaaa1111', 'Inflation cools', 'inflation', '2026-02-02T14:00:00Z', 'https://www.reuters.com/a', 'test', "
            "'2026-02-02T15:00:00Z')"
        )
        conn.execute("INSERT INTO article_categories (article_id, category) VALUES ('na_aaaa1111', 'inflation')")
        conn.execute("INSERT INTO article_sources (article_id, source_id) VALUES ('na_aaaa1111', 'src_news')")
        conn.execute(
            "INSERT INTO article_movement_links (article_id, movement_id, lag_hours, in_window, category_match, link_rule) "
            "VALUES ('na_aaaa1111', 'pm_XAU_20260202T235959Z', 10.0, 1, 1, 'strict_utc_lookback_24h_v1')"
        )


def _settings(tmp_path: Path, market_db: Path, paper_db: Path) -> Settings:
    root = find_project_root()
    graph = tmp_path / "kg.json"
    graph.write_text('{"nodes": [], "links": []}', encoding="utf-8")
    return Settings(
        project_root=root,
        config_dir=root / "config",
        data_dir=tmp_path,
        sqlite_path=market_db,
        paper_portfolio_db_path=paper_db,
        cache_dir=tmp_path / "cache",
        graph_path=graph,
        neo4j_export_dir=tmp_path / "neo4j",
        coingecko_demo_api_key=None,
        fred_api_key=None,
    )


@pytest.fixture
def env(tmp_path: Path):
    market_db = tmp_path / "market" / "invest_edu.db"
    paper_db = tmp_path / "paper" / "paper_portfolio.db"
    _seed(market_db)
    return market_db, paper_db, _settings(tmp_path, market_db, paper_db)


def test_readonly_connection_rejects_all_write_statements(env) -> None:
    market_db, _, _ = env
    conn = connect_readonly(market_db)
    try:
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        for sql in (
            "INSERT INTO assets (asset_id, name, asset_class, price_source) VALUES ('ETH', 'Ether', 'crypto', 'x')",
            "UPDATE prices SET price = 1.0",
            "DELETE FROM news_articles",
            "DROP TABLE sources",
            "CREATE TABLE evil (x INTEGER)",
        ):
            with pytest.raises(sqlite3.OperationalError):
                conn.execute(sql)
    finally:
        conn.close()


def test_readonly_connection_does_not_create_missing_db(tmp_path: Path) -> None:
    missing = tmp_path / "nope" / "invest_edu.db"
    with pytest.raises(FileNotFoundError):
        connect_readonly(missing)
    assert not missing.exists()
    assert not missing.parent.exists()


def test_api_operations_leave_market_db_unchanged_and_write_only_paper_db(env) -> None:
    market_db, paper_db, settings = env
    before = _db_family(market_db)
    client = TestClient(create_app(settings))

    calls = [
        ("GET", "/api/v1/health", None),
        ("GET", "/", None),
        ("GET", "/api/v1/assets", None),
        ("GET", "/api/v1/assets/compare/indexed", None),
        ("GET", "/api/v1/assets/XAU/movements", None),
        ("GET", "/api/v1/assets/BTC/movements", None),
        ("GET", "/api/v1/assets/XAU/prices", None),
        ("GET", "/api/v1/movements/pm_XAU_20260202T235959Z", None),
        ("GET", "/api/v1/categories", None),
        ("GET", "/api/v1/onboarding", None),
        ("POST", "/api/v1/explain", {"movement_id": "pm_XAU_20260202T235959Z"}),
        ("POST", "/api/v1/backtests", {"asset_id": "XAU", "signal_category": "inflation", "holding_days": 1}),
        ("GET", "/api/v1/wallet", None),
        ("POST", "/api/v1/wallet/reset", {"initial_balance": 5000.0}),
        ("POST", "/api/v1/wallet/trades", {"asset_id": "XAU", "side": "buy", "notional_usd": 1000.0}),
        ("POST", "/api/v1/wallet/trades", {"asset_id": "XAU", "side": "sell", "quantity": 0.1}),
        ("GET", "/api/v1/wallet/trades", None),
    ]
    for method, path, body in calls:
        r = client.request(method, path, json=body)
        assert r.status_code == 200, f"{method} {path} -> {r.status_code}: {r.text[:200]}"

    after = _db_family(market_db)
    assert after["db"] == before["db"], "invest_edu.db content/size/mtime changed during API operations"
    _assert_wal_has_no_frames(before, after)

    # Writes landed in the isolated paper DB only.
    assert paper_db.exists()
    pconn = sqlite3.connect(str(paper_db))
    try:
        assert pconn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0] == 2
        assert pconn.execute("SELECT COUNT(*) FROM backtest_history").fetchone()[0] == 1
    finally:
        pconn.close()

    # No paper-portfolio tables were created inside the market DB.
    mconn = sqlite3.connect(f"file:{market_db.as_posix()}?mode=ro", uri=True)
    try:
        names = {r[0] for r in mconn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        mconn.close()
    assert not ({"paper_accounts", "paper_positions", "paper_trades", "backtest_history"} & names)
    assert _legacy_wallet_tables_empty(market_db)


def _legacy_wallet_tables_empty(market_db: Path) -> bool:
    conn = sqlite3.connect(f"file:{market_db.as_posix()}?mode=ro", uri=True)
    try:
        for t in ("wallet_accounts", "wallet_positions", "wallet_trades", "backtest_runs"):
            if conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] != 0:
                return False
        return True
    finally:
        conn.close()


def test_paper_db_path_is_distinct_from_market_db(env) -> None:
    market_db, paper_db, settings = env
    assert settings.resolved_paper_db_path().resolve() == paper_db.resolve()
    assert settings.resolved_paper_db_path().resolve() != market_db.resolve()


def test_backtest_engine_and_repository_do_not_modify_market_db(env) -> None:
    market_db, _, _ = env
    before = _db_family(market_db)
    repo = ReadOnlyMarketRepository(market_db)
    repo.db_health()
    repo.list_assets()
    repo.get_prices("XAU")
    repo.list_movements(asset_id="BTC")
    run_walk_forward_backtest(market_db, asset_id="XAU", signal_category="inflation", holding_days=1)
    after = _db_family(market_db)
    assert after["db"] == before["db"]
    _assert_wal_has_no_frames(before, after)
