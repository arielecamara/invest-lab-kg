"""Unit tests for Yahoo Finance GC=F daily OHLCV parser (Decision 7)."""

from datetime import date

from invest_edu_kg.ingestion.yahoo_gold import YAHOO_GOLD_SOURCE_ID, parse_yahoo_chart_daily


def test_parse_yahoo_chart_daily_skips_nulls_and_formats_utc():
    sample = {
        "chart": {
            "result": [
                {
                    "meta": {"symbol": "GC=F", "currency": "USD"},
                    "timestamp": [1766586600, 1766673000, 1766759400],
                    "indicators": {
                        "quote": [
                            {
                                "open": [4500.0, None, 4520.0],
                                "high": [4515.0, None, 4550.0],
                                "low": [4490.0, None, 4510.0],
                                "close": [4502.8, None, 4545.2],
                                "volume": [1000, None, 1200],
                            }
                        ]
                    },
                }
            ]
        }
    }
    rows, meta = parse_yahoo_chart_daily(
        sample,
        ingested_at_utc="2026-12-24T15:00:00Z",
        from_date=date(2025, 12, 1),
        to_date=date(2026, 12, 31),
    )
    assert len(rows) == 2
    assert meta["null_closes_skipped"] == 1
    assert rows[0]["asset_id"] == "XAU"
    assert rows[0]["source_id"] == YAHOO_GOLD_SOURCE_ID
    assert rows[0]["observed_at_utc"] == "2025-12-24T23:59:59Z"
    assert rows[0]["price"] == 4502.8
    assert rows[1]["observed_at_utc"] == "2025-12-26T23:59:59Z"
