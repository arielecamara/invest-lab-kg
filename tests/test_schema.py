"""Unit tests for SQLite schema constraints and idempotent upserts."""

import sqlite3
import pytest

from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session


def test_schema_enforces_utc_format(tmp_path):
    db_path = tmp_path / "test.db"
    init_db(db_path)

    with session(db_path) as conn:
        repo.upsert_asset(
            conn,
            asset_id="BTC",
            name="Bitcoin",
            asset_class="crypto",
            quote_currency="USD",
            price_source="coingecko",
        )
        repo.upsert_source(
            conn,
            source_id="src_coingecko",
            source_type="price_provider",
            publisher="CoinGecko",
            url="https://www.coingecko.com",
            retrieved_at_utc="2026-12-24T12:00:00Z",
        )
        # Non-canonical timestamp must fail CHECK constraint
        with pytest.raises(sqlite3.IntegrityError):
            repo.upsert_prices(
                conn,
                [
                    {
                        "asset_id": "BTC",
                        "observed_at_utc": "2026-12-24 23:59:59",
                        "price": 90000.0,
                        "source_id": "src_coingecko",
                        "ingested_at_utc": "2026-12-24T12:00:00Z",
                    }
                ],
            )


def test_idempotent_price_upsert(tmp_path):
    db_path = tmp_path / "test.db"
    init_db(db_path)

    with session(db_path) as conn:
        repo.upsert_asset(
            conn,
            asset_id="XAU",
            name="Gold",
            asset_class="commodity",
            quote_currency="USD",
            price_source="yahoo_finance_gc_f",
        )
        repo.upsert_source(
            conn,
            source_id="src_yahoo_finance_gc_f",
            source_type="price_provider",
            publisher="Yahoo Finance (GC=F)",
            url="https://yahoo_finance_gc_f.com/data/latest.csv",
            retrieved_at_utc="2026-12-24T12:00:00Z",
        )
        row = {
            "asset_id": "XAU",
            "observed_at_utc": "2026-02-20T23:59:59Z",
            "price": 5059.30,
            "source_id": "src_yahoo_finance_gc_f",
            "ingested_at_utc": "2026-12-24T12:00:00Z",
        }
        repo.upsert_prices(conn, [row])
        repo.upsert_prices(conn, [row])
        count = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
        assert count == 1
