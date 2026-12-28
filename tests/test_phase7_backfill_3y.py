"""Phase 7 unit tests: multi-year Yahoo BTC-USD backfill & checkpointed resumable GDELT backfill (mocked, no network)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from invest_edu_kg.backfill import (
    COMBINED_BACKFILL_TOPIC_QUERY,
    backfill_gdelt_batched,
    load_backfill_checkpoint,
)
from invest_edu_kg.config import (
    find_project_root,
    load_event_categories,
    load_trusted_sources,
)
from invest_edu_kg.ingestion.base import CachedResponse
from invest_edu_kg.ingestion.gdelt import build_tier_domain_batches
from invest_edu_kg.ingestion.yahoo_prices import (
    YAHOO_BTC_SOURCE_ID,
    YAHOO_GOLD_SOURCE_ID,
    ingest_btc_yahoo_daily,
    ingest_yahoo_asset_daily,
    parse_yahoo_asset_daily,
)
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session


def _yahoo_payload(symbol: str, day_prices: list[tuple[str, float | None]]) -> dict[str, Any]:
    timestamps: list[int] = []
    closes: list[float | None] = []
    for day_str, price in day_prices:
        dt = datetime.fromisoformat(f"{day_str}T18:00:00+00:00")
        timestamps.append(int(dt.timestamp()))
        closes.append(price)
    return {
        "chart": {
            "result": [
                {
                    "meta": {"symbol": symbol, "currency": "USD"},
                    "timestamp": timestamps,
                    "indicators": {
                        "quote": [
                            {
                                "open": closes,
                                "high": closes,
                                "low": closes,
                                "close": closes,
                                "volume": [1000] * len(closes),
                            }
                        ]
                    },
                }
            ]
        }
    }


class _FakeHttpClient:
    """Deterministic fake CachedHttpClient for offline unit tests."""

    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def get_cached(
        self,
        *,
        source_key: str,
        url: str,
        cache_path: Path,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        min_delay_sec: float = 1.0,
        force_refresh: bool = False,
    ) -> CachedResponse:
        call = {"source_key": source_key, "url": url, "params": params or {}, "cache_path": cache_path}
        self.calls.append(call)
        return self._handler(call)


def test_parse_yahoo_asset_daily_filters_dates_and_skips_nulls() -> None:
    payload = _yahoo_payload(
        "BTC-USD",
        [
            ("2023-11-09", 36500.0),
            ("2023-11-10", 37300.0),
            ("2023-11-11", None),
            ("2023-11-12", 37100.0),
            ("2026-12-29", 99000.0),
        ],
    )
    rows, meta = parse_yahoo_asset_daily(
        payload,
        asset_id="BTC",
        source_id=YAHOO_BTC_SOURCE_ID,
        ingested_at_utc="2026-12-28T12:00:00Z",
        from_date=date(2023, 11, 10),
        to_date=date(2026, 12, 28),
    )
    assert len(rows) == 2
    assert [r["observed_at_utc"][:10] for r in rows] == ["2023-11-10", "2023-11-12"]
    assert all(r["asset_id"] == "BTC" and r["source_id"] == YAHOO_BTC_SOURCE_ID for r in rows)
    assert meta["null_closes_skipped"] == 1
    assert meta["effective_from"] == "2023-11-10"
    assert meta["effective_to"] == "2023-11-12"


def test_ingest_btc_yahoo_daily_preserves_coingecko_and_attributes_source(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    init_db(db_path)

    payload = _yahoo_payload(
        "BTC-USD",
        [
            ("2024-01-01", 44000.0),
            ("2025-12-25", 91000.0),  # overlaps existing CoinGecko row
            ("2026-12-28", 95500.0),
        ],
    )

    def handler(call: dict[str, Any]) -> CachedResponse:
        return CachedResponse(
            request_url=call["url"],
            retrieved_at_utc="2026-12-28T12:00:00Z",
            http_status=200,
            sha256="abc",
            content_type="application/json",
            body=json.dumps(payload),
            from_cache=False,
        )

    client = _FakeHttpClient(handler)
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
            url="https://api.coingecko.com",
            retrieved_at_utc="2026-12-24T00:00:00Z",
        )
        repo.upsert_prices(
            conn,
            [
                {
                    "asset_id": "BTC",
                    "observed_at_utc": "2025-12-25T23:59:59Z",
                    "granularity": "1d",
                    "price": 90999.0,
                    "currency": "USD",
                    "source_id": "src_coingecko",
                    "ingested_at_utc": "2026-12-24T00:00:00Z",
                }
            ],
        )
        conn.commit()

        res = ingest_btc_yahoo_daily(
            conn,
            client,  # type: ignore[arg-type]
            tmp_path / "cache",
            from_date=date(2023, 11, 10),
            to_date=date(2026, 12, 28),
            preserve_coingecko=True,
        )
        assert res["status"] == "done"
        assert res["rows_upserted"] == 2
        assert res["rows_skipped_preserved"] == 1

        rows = conn.execute(
            "SELECT observed_at_utc, price, source_id FROM prices WHERE asset_id = 'BTC' ORDER BY observed_at_utc"
        ).fetchall()
        assert [(r["observed_at_utc"][:10], r["price"], r["source_id"]) for r in rows] == [
            ("2024-01-01", 44000.0, YAHOO_BTC_SOURCE_ID),
            ("2025-12-25", 90999.0, "src_coingecko"),
            ("2026-12-28", 95500.0, YAHOO_BTC_SOURCE_ID),
        ]

        src = conn.execute(
            "SELECT source_id, publisher FROM sources WHERE source_id = ?",
            (YAHOO_BTC_SOURCE_ID,),
        ).fetchone()
        assert src is not None
        assert "BTC-USD" in src["publisher"]

        # Second call is idempotent via checkpoint
        res2 = ingest_btc_yahoo_daily(
            conn,
            client,  # type: ignore[arg-type]
            tmp_path / "cache",
            from_date=date(2023, 11, 10),
            to_date=date(2026, 12, 28),
        )
        assert res2["status"] == "cached_done"
        assert len(client.calls) == 1


def test_yahoo_host_fallback_from_query2_to_query1(tmp_path: Path) -> None:
    db_path = tmp_path / "test_fallback.db"
    init_db(db_path)
    payload = _yahoo_payload("GC=F", [("2024-06-03", 2350.0)])

    def handler(call: dict[str, Any]) -> CachedResponse:
        if "query2.finance.yahoo.com" in call["url"]:
            raise RuntimeError("HTTP 429 on query2")
        return CachedResponse(
            request_url=call["url"],
            retrieved_at_utc="2026-12-28T12:00:00Z",
            http_status=200,
            sha256="def",
            content_type="application/json",
            body=json.dumps(payload),
            from_cache=False,
        )

    client = _FakeHttpClient(handler)
    with session(db_path) as conn:
        repo.upsert_asset(
            conn,
            asset_id="XAU",
            name="Gold",
            asset_class="commodity",
            quote_currency="USD",
            price_source="yahoo_finance_gc_f",
        )
        conn.commit()
        res = ingest_yahoo_asset_daily(
            conn,
            client,  # type: ignore[arg-type]
            tmp_path / "cache",
            asset_id="XAU",
            from_date=date(2023, 11, 10),
            to_date=date(2026, 12, 28),
        )
        assert res["status"] == "done"
        assert res["source_id"] == YAHOO_GOLD_SOURCE_ID
        assert res["rows_upserted"] == 1
        assert len(client.calls) == 2


def test_gdelt_backfill_query_length_under_limit() -> None:
    config_dir = find_project_root() / "config"
    trusted_cfg = load_trusted_sources(config_dir)
    for tier_tag, domain_clause in build_tier_domain_batches(trusted_cfg):
        full_q = f"{COMBINED_BACKFILL_TOPIC_QUERY} {domain_clause} sourcelang:eng"
        assert len(full_q) < 250, f"Query too long for {tier_tag}: {len(full_q)} chars"


def test_backfill_gdelt_checkpoint_resume_and_retry_failed(tmp_path: Path) -> None:
    db_path = tmp_path / "gdelt_resume.db"
    init_db(db_path)
    ck_path = tmp_path / "checkpoints" / "backfill_3y.json"
    config_dir = find_project_root() / "config"
    trusted_cfg = load_trusted_sources(config_dir)
    categories_cfg = load_event_categories(config_dir)

    fail_once = {"triggered": False}

    def handler(call: dict[str, Any]) -> CachedResponse:
        q = call["params"]["query"]
        start_s = call["params"]["startdatetime"]
        # Fail the second batch on first run to simulate transient failure
        if not fail_once["triggered"] and "federalreserve.gov" in q and start_s.startswith("20240101"):
            fail_once["triggered"] = True
            raise RuntimeError("Transient network timeout")

        if start_s.startswith("20240101"):
            art = {
                "url": f"https://www.reuters.com/markets/fed-inflation-{start_s}-{len(q)}",
                "title": "Federal Reserve signals interest rate hold as inflation cools",
                "domain": "reuters.com",
                "seendate": "20240115T120000Z",
                "language": "English",
            }
            body = json.dumps({"articles": [art]})
        else:
            body = json.dumps({"articles": []})

        return CachedResponse(
            request_url=call["url"],
            retrieved_at_utc="2026-12-28T12:00:00Z",
            http_status=200,
            sha256="ghi",
            content_type="application/json",
            body=body,
            from_cache=False,
        )

    client1 = _FakeHttpClient(handler)
    with session(db_path) as conn:
        stats1 = backfill_gdelt_batched(
            conn,
            client1,  # type: ignore[arg-type]
            tmp_path / "cache",
            ck_path,
            trusted_config=trusted_cfg,
            categories_config=categories_cfg,
            start_date=date(2024, 1, 1),
            end_date=date(2024, 2, 29),
            slice_days=30,
            min_delay_sec=0.0,
        )
        assert stats1["batches_total"] == 4
        assert stats1["batches_failed"] == 1
        assert stats1["batches_done"] == 1
        assert stats1["batches_empty"] == 2
        assert ck_path.exists()

        ck_after_run1 = load_backfill_checkpoint(ck_path)
        assert len(ck_after_run1["batches"]) == 4

        # Second run resumes: skips the 3 completed/empty batches and retries ONLY the 1 failed batch
        client2 = _FakeHttpClient(handler)
        stats2 = backfill_gdelt_batched(
            conn,
            client2,  # type: ignore[arg-type]
            tmp_path / "cache",
            ck_path,
            trusted_config=trusted_cfg,
            categories_config=categories_cfg,
            start_date=date(2024, 1, 1),
            end_date=date(2024, 2, 29),
            slice_days=30,
            min_delay_sec=0.0,
        )
        assert stats2["batches_skipped_completed"] == 3
        assert stats2["batches_done"] == 1
        assert stats2["batches_failed"] == 0
        assert len(client2.calls) == 1

        stored_count = conn.execute("SELECT COUNT(*) FROM news_articles").fetchone()[0]
        assert stored_count >= 1


def test_backfill_gdelt_circuit_breaker_trips_on_consecutive_429(tmp_path: Path) -> None:
    db_path = tmp_path / "gdelt_cb.db"
    init_db(db_path)
    ck_path = tmp_path / "checkpoints" / "backfill_3y.json"
    config_dir = find_project_root() / "config"
    trusted_cfg = load_trusted_sources(config_dir)
    categories_cfg = load_event_categories(config_dir)

    def handler(call: dict[str, Any]) -> CachedResponse:
        raise RuntimeError("HTTP 429: Please limit requests to one every 5 seconds")

    client = _FakeHttpClient(handler)
    with session(db_path) as conn:
        stats = backfill_gdelt_batched(
            conn,
            client,  # type: ignore[arg-type]
            tmp_path / "cache",
            ck_path,
            trusted_config=trusted_cfg,
            categories_config=categories_cfg,
            start_date=date(2024, 1, 1),
            end_date=date(2024, 6, 30),
            slice_days=30,
            min_delay_sec=0.0,
            max_consecutive_rate_limits=3,
        )
        assert stats["circuit_breaker_tripped"] is True
        assert stats["batches_failed"] == 3
        assert len(client.calls) == 3

        ck = load_backfill_checkpoint(ck_path)
        assert ck["circuit_breaker"]["tripped"] is True
        assert ck["circuit_breaker"]["consecutive_rate_limits"] == 3
        assert len(ck["batches"]) == 3

def test_backfill_gdelt_gentle_options_prioritize_unattempted_and_cap(tmp_path: Path) -> None:
    db_path = tmp_path / "gdelt_gentle.db"
    init_db(db_path)
    ck_path = tmp_path / "checkpoints" / "backfill_3y.json"
    config_dir = find_project_root() / "config"
    trusted_cfg = load_trusted_sources(config_dir)
    categories_cfg = load_event_categories(config_dir)

    ck_path.parent.mkdir(parents=True, exist_ok=True)
    failed_key = "backfill3y:tier2_wires:20240101000000_20240130235959"
    ck_path.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "batches": {
                    failed_key: {
                        "slice_key": failed_key,
                        "tier_tag": "tier2_wires",
                        "start_date": "2024-01-01",
                        "end_date": "2024-01-30",
                        "status": "failed",
                        "articles_fetched": 0,
                        "articles_stored": 0,
                        "error": "HTTP 429",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    def handler(call: dict[str, Any]) -> CachedResponse:
        return CachedResponse(
            request_url=call["url"],
            retrieved_at_utc="2026-12-28T12:00:00Z",
            http_status=200,
            sha256="gentle",
            content_type="application/json",
            body=json.dumps({"articles": []}),
            from_cache=False,
        )

    client = _FakeHttpClient(handler)
    with session(db_path) as conn:
        stats = backfill_gdelt_batched(
            conn,
            client,  # type: ignore[arg-type]
            tmp_path / "cache",
            ck_path,
            trusted_config=trusted_cfg,
            categories_config=categories_cfg,
            start_date=date(2024, 1, 1),
            end_date=date(2024, 2, 29),
            slice_days=30,
            min_delay_sec=17.0,
            rate_limit_cooldown_sec=70.0,
            max_batches=2,
            prioritize_unattempted=True,
            sleep_fn=lambda _s: None,
        )
    assert stats["stopped_by_max_batches"] is True
    assert stats["batches_attempted"] == 2
    assert stats["min_delay_sec"] == 17.0
    assert len(client.calls) == 2
    ck = load_backfill_checkpoint(ck_path)
    assert ck["batches"][failed_key]["status"] == "failed"


def test_backfill_gdelt_429_cooldown_retries_once_then_succeeds(tmp_path: Path) -> None:
    db_path = tmp_path / "gdelt_cooldown.db"
    init_db(db_path)
    ck_path = tmp_path / "checkpoints" / "backfill_3y.json"
    config_dir = find_project_root() / "config"
    trusted_cfg = load_trusted_sources(config_dir)
    categories_cfg = load_event_categories(config_dir)
    sleeps: list[float] = []
    state = {"n": 0}

    def handler(call: dict[str, Any]) -> CachedResponse:
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("HTTP 429: Please limit requests to one every 5 seconds")
        return CachedResponse(
            request_url=call["url"],
            retrieved_at_utc="2026-12-28T12:00:00Z",
            http_status=200,
            sha256="ok",
            content_type="application/json",
            body=json.dumps({"articles": []}),
            from_cache=False,
        )

    client = _FakeHttpClient(handler)
    with session(db_path) as conn:
        stats = backfill_gdelt_batched(
            conn,
            client,  # type: ignore[arg-type]
            tmp_path / "cache",
            ck_path,
            trusted_config=trusted_cfg,
            categories_config=categories_cfg,
            start_date=date(2024, 1, 1),
            end_date=date(2024, 1, 30),
            slice_days=30,
            min_delay_sec=0.0,
            rate_limit_cooldown_sec=70.0,
            max_consecutive_rate_limits=4,
            sleep_fn=sleeps.append,
        )
    assert sleeps == [70.0]
    assert stats["cooldown_retries"] == 1
    assert stats["batches_failed"] == 0
    assert stats["batches_empty"] == 2
    assert stats["circuit_breaker_tripped"] is False


def test_backfill_3y_cli_exposes_gentle_gdelt_flags() -> None:
    from invest_edu_kg.__main__ import main
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            main(["backfill-3y", "--help"])
        except SystemExit as exc:
            assert exc.code == 0
    help_text = buf.getvalue()
    assert "--gdelt-delay" in help_text
    assert "--gdelt-429-cooldown" in help_text
    assert "--max-batches" in help_text
