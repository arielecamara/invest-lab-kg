"""Unit tests for deterministic PriceMovement detection (1.5% XAU, 5.0% BTC)."""

from invest_edu_kg.config import find_project_root, load_pipeline_config
from invest_edu_kg.ingestion.movements import detect_movements
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session


def test_movement_thresholds_xau_and_btc(tmp_path):
    db_path = tmp_path / "mv.db"
    init_db(db_path)
    pipeline_cfg = load_pipeline_config(find_project_root() / "config")

    with session(db_path) as conn:
        repo.upsert_asset(conn, asset_id="XAU", name="Gold", asset_class="commodity", quote_currency="USD", price_source="yahoo_finance_gc_f")
        repo.upsert_asset(conn, asset_id="BTC", name="Bitcoin", asset_class="crypto", quote_currency="USD", price_source="coingecko")
        repo.upsert_source(conn, source_id="src_test", source_type="price_provider", publisher="Test", url="https://example.com", retrieved_at_utc="2026-01-05T00:00:00Z")

        # XAU: +1.0% (no), +1.5% (yes up), -2.0% (yes down)
        repo.upsert_prices(
            conn,
            [
                {"asset_id": "XAU", "observed_at_utc": "2026-01-01T23:59:59Z", "price": 2000.0, "source_id": "src_test", "ingested_at_utc": "2026-01-05T00:00:00Z"},
                {"asset_id": "XAU", "observed_at_utc": "2026-01-02T23:59:59Z", "price": 2020.0, "source_id": "src_test", "ingested_at_utc": "2026-01-05T00:00:00Z"},
                {"asset_id": "XAU", "observed_at_utc": "2026-01-03T23:59:59Z", "price": 2050.3, "source_id": "src_test", "ingested_at_utc": "2026-01-05T00:00:00Z"},
                {"asset_id": "XAU", "observed_at_utc": "2026-01-04T23:59:59Z", "price": 2009.294, "source_id": "src_test", "ingested_at_utc": "2026-01-05T00:00:00Z"},
            ],
        )
        # BTC: +4.9% (no), +5.0% (yes up), -6.0% (yes down)
        repo.upsert_prices(
            conn,
            [
                {"asset_id": "BTC", "observed_at_utc": "2026-01-01T23:59:59Z", "price": 100000.0, "source_id": "src_test", "ingested_at_utc": "2026-01-05T00:00:00Z"},
                {"asset_id": "BTC", "observed_at_utc": "2026-01-02T23:59:59Z", "price": 104900.0, "source_id": "src_test", "ingested_at_utc": "2026-01-05T00:00:00Z"},
                {"asset_id": "BTC", "observed_at_utc": "2026-01-03T23:59:59Z", "price": 110145.0, "source_id": "src_test", "ingested_at_utc": "2026-01-05T00:00:00Z"},
                {"asset_id": "BTC", "observed_at_utc": "2026-01-04T23:59:59Z", "price": 103536.3, "source_id": "src_test", "ingested_at_utc": "2026-01-05T00:00:00Z"},
            ],
        )

        counts = detect_movements(conn, pipeline_cfg, rebuild=True)
        assert counts["XAU"] == 2
        assert counts["BTC"] == 2

        rows = conn.execute("SELECT asset_id, direction, threshold_pct FROM price_movements ORDER BY asset_id, window_end_utc").fetchall()
        assert [(r["asset_id"], r["direction"], r["threshold_pct"]) for r in rows] == [
            ("BTC", "up", 5.0),
            ("BTC", "down", 5.0),
            ("XAU", "up", 1.5),
            ("XAU", "down", 1.5),
        ]
