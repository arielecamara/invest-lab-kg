"""Unit tests for the automatic CoinGecko pax-gold fallback when Yahoo Finance GC=F fails."""

import json
from datetime import date

import httpx

from invest_edu_kg.ingestion import yahoo_gold
from invest_edu_kg.ingestion.base import CachedResponse
from invest_edu_kg.ingestion.yahoo_gold import (
    PAX_GOLD_SOURCE_ID,
    YAHOO_GOLD_SOURCE_ID,
    ingest_xau_daily,
)
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session

YAHOO_SAMPLE = {
    "chart": {
        "result": [
            {
                "meta": {"symbol": "GC=F", "currency": "USD"},
                "timestamp": [1766586600, 1766673000],
                "indicators": {"quote": [{"close": [4502.8, 4520.1]}]},
            }
        ]
    }
}
PAXG_SAMPLE = {"prices": [[1766620800000, 4490.5], [1766707200000, 4510.2]]}


class FakeClient:
    """Minimal stand-in for CachedHttpClient: routes by URL, can simulate HTTP 429."""

    def __init__(self, *, yahoo_429: bool, paxg_429: bool = False):
        self.yahoo_429 = yahoo_429
        self.paxg_429 = paxg_429
        self.calls: list[str] = []

    def get_cached(self, *, source_key, url, cache_path, **kwargs):
        self.calls.append(url)
        is_yahoo = "yahoo" in url
        if (is_yahoo and self.yahoo_429) or (not is_yahoo and self.paxg_429):
            req = httpx.Request("GET", url)
            resp = httpx.Response(429, request=req, text="Too Many Requests")
            raise httpx.HTTPStatusError("HTTP 429: Too Many Requests", request=req, response=resp)
        body = json.dumps(YAHOO_SAMPLE if is_yahoo else PAXG_SAMPLE)
        return CachedResponse(
            request_url=url,
            retrieved_at_utc="2026-12-24T15:00:00Z",
            http_status=200,
            sha256="x",
            content_type="application/json",
            body=body,
            from_cache=False,
        )


def _seed(conn):
    repo.upsert_asset(
        conn,
        asset_id="XAU",
        name="Gold",
        asset_class="commodity",
        quote_currency="USD",
        price_source=YAHOO_GOLD_SOURCE_ID,
    )


def _run(conn, client, cache_dir):
    return ingest_xau_daily(
        conn,
        client,
        cache_dir,
        from_date=date(2025, 12, 24),
        to_date=date(2026, 12, 24),
    )


def test_yahoo_primary_used_when_available(tmp_path):
    db = tmp_path / "g.db"
    init_db(db)
    client = FakeClient(yahoo_429=False)
    with session(db) as conn:
        _seed(conn)
        res = _run(conn, client, tmp_path / "cache")
        assert res["status"] == "done"
        assert res["fallback_used"] is False
        assert all(PAX_GOLD_SOURCE_ID not in c for c in client.calls)
        assert not any("pax-gold" in c for c in client.calls)
        srcs = {r[0] for r in conn.execute("SELECT DISTINCT source_id FROM prices WHERE asset_id='XAU'")}
        assert srcs == {YAHOO_GOLD_SOURCE_ID}


def test_fallback_activates_on_yahoo_429_without_cache_or_stored_rows(tmp_path):
    db = tmp_path / "g.db"
    init_db(db)
    client = FakeClient(yahoo_429=True)
    with session(db) as conn:
        _seed(conn)
        res = _run(conn, client, tmp_path / "cache")
        assert res["status"] == "failed"
        assert res["fallback_used"] is True
        assert res["fallback"]["fallback_source"] == PAX_GOLD_SOURCE_ID
        assert any("pax-gold" in c for c in client.calls)
        rows = conn.execute(
            "SELECT source_id, COUNT(*) FROM prices WHERE asset_id='XAU' GROUP BY source_id"
        ).fetchall()
        assert [(r[0], r[1]) for r in rows] == [(PAX_GOLD_SOURCE_ID, 2)]
        note = conn.execute(
            "SELECT licence_note FROM sources WHERE source_id=?", (PAX_GOLD_SOURCE_ID,)
        ).fetchone()[0]
        assert "Fallback only" in note


def test_stored_yahoo_rows_kept_primary_when_yahoo_refresh_429(tmp_path):
    db = tmp_path / "g.db"
    init_db(db)
    with session(db) as conn:
        _seed(conn)
        _run(conn, FakeClient(yahoo_429=False), tmp_path / "cache")
        # Simulate a later refresh with a different window key (checkpoint not done) and no cache.
        client = FakeClient(yahoo_429=True)
        res = ingest_xau_daily(
            conn,
            client,
            tmp_path / "empty_cache",
            from_date=date(2025, 12, 25),
            to_date=date(2026, 12, 24),
        )
        assert res["status"] == "failed"
        assert res["fallback_used"] is False
        assert "kept as primary" in res["fallback_skipped_reason"]
        assert not any("pax-gold" in c for c in client.calls)
        srcs = {r[0] for r in conn.execute("SELECT DISTINCT source_id FROM prices WHERE asset_id='XAU'")}
        assert srcs == {YAHOO_GOLD_SOURCE_ID}


def test_cached_yahoo_checkpoint_done_skips_fallback(tmp_path):
    db = tmp_path / "g.db"
    init_db(db)
    with session(db) as conn:
        _seed(conn)
        _run(conn, FakeClient(yahoo_429=False), tmp_path / "cache")
        client = FakeClient(yahoo_429=True)
        res = _run(conn, client, tmp_path / "cache")
        assert res["status"] == "cached_done"
        assert res["fallback_used"] is False
        assert client.calls == []
