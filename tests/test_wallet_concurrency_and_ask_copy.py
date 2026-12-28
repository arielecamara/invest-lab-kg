"""Wallet first-load concurrency/idempotency and Invest Lab 'practice cash' copy.

All databases are isolated tmp_path fixtures; data/sqlite/ is never touched.
"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from invest_edu_kg.services.portfolio import PaperPortfolioService
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository
from test_phase2_api_and_services import _make_isolated_env


def test_concurrent_first_load_wallet_is_idempotent(tmp_path: Path) -> None:
    market_db = tmp_path / "market.db"
    paper_db = tmp_path / "paper_portfolio.db"
    svc = PaperPortfolioService(paper_db, ReadOnlyMarketRepository(market_db))

    barrier_workers = 16

    def call(_: int) -> dict:
        return svc.get_portfolio()

    with ThreadPoolExecutor(max_workers=barrier_workers) as pool:
        results = list(pool.map(call, range(barrier_workers * 2)))

    assert len(results) == barrier_workers * 2
    assert all(r == results[0] for r in results)
    with sqlite3.connect(paper_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_accounts").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_concurrent_first_load_wallet_endpoint(tmp_path: Path) -> None:
    settings, client = _make_isolated_env(tmp_path)
    paper_db = Path(settings.paper_portfolio_db_path)
    with sqlite3.connect(paper_db) as conn:  # schema exists; account must not yet
        assert conn.execute("SELECT COUNT(*) FROM paper_accounts").fetchone()[0] == 0

    with ThreadPoolExecutor(max_workers=12) as pool:
        responses = list(pool.map(lambda _: client.get("/api/v1/wallet"), range(24)))

    assert [r.status_code for r in responses] == [200] * 24
    with sqlite3.connect(paper_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_accounts").fetchone()[0] == 1


def test_ensure_account_ignores_existing_row(tmp_path: Path) -> None:
    svc = PaperPortfolioService(tmp_path / "paper.db", ReadOnlyMarketRepository(tmp_path / "market.db"))
    svc.reset_portfolio(initial_balance=5000.0)
    with svc._session() as conn:
        row = svc._ensure_account(conn, "default")
    assert float(row["initial_balance"]) == 5000.0  # existing account is not overwritten


def test_ask_uses_practice_cash_wording(tmp_path: Path) -> None:
    _, client = _make_isolated_env(tmp_path)
    r = client.post(
        "/api/v1/ask",
        json={
            "question": "What happened?",
            "asset_id": "XAU",
            "as_of_date": "2026-02-02",
            "context": {"practice_portfolio": {"holdings_usd": 1000, "cash_usd": 9000}},
        },
    )
    assert r.status_code == 200, r.text
    answer = r.json()["answer"]
    assert "in practice cash" in answer
    assert "in simulated cash" not in answer
