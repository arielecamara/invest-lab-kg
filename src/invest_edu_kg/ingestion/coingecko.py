"""CoinGecko Demo API client for Bitcoin (BTC/USD) daily history and live spot prices."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.ingestion.base import CachedHttpClient
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.timeutil import date_to_daily_close_utc, ms_epoch_to_utc, now_utc

COINGECKO_BASE = "https://api.coingecko.com/api/v3"
COINGECKO_SOURCE_ID = "src_coingecko"


def _auth_headers(api_key: str | None) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["x-cg-demo-api-key"] = api_key
    return headers


def fetch_btc_spot_price(
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    api_key: str | None = None,
    min_delay_sec: float = 3.0,
) -> dict[str, Any]:
    """Fetch current BTC/USD spot price via CoinGecko /simple/price."""
    cache_path = cache_dir / "coingecko" / "btc_usd_spot_latest.json"
    resp = client.get_cached(
        source_key="coingecko",
        url=f"{COINGECKO_BASE}/simple/price",
        params={
            "ids": "bitcoin",
            "vs_currencies": "usd",
            "include_last_updated_at": "true",
        },
        headers=_auth_headers(api_key),
        cache_path=cache_path,
        min_delay_sec=min_delay_sec,
        force_refresh=True,
    )
    payload = json.loads(resp.body)
    btc = payload.get("bitcoin") or {}
    price = float(btc["usd"])
    last_updated = btc.get("last_updated_at")
    observed = (
        ms_epoch_to_utc(int(last_updated) * 1000)
        if last_updated is not None
        else resp.retrieved_at_utc
    )
    return {
        "asset_id": "BTC",
        "price": price,
        "currency": "USD",
        "observed_at_utc": observed,
        "retrieved_at_utc": resp.retrieved_at_utc,
        "source_id": COINGECKO_SOURCE_ID,
    }


def parse_market_chart_daily(payload: dict[str, Any], ingested_at_utc: str) -> list[dict[str, Any]]:
    """Convert CoinGecko market_chart 'prices' [[ms, price], ...] to daily close rows."""
    raw_prices = payload.get("prices") or []
    by_day: dict[str, tuple[int, float]] = {}
    for item in raw_prices:
        if not isinstance(item, list) or len(item) < 2:
            continue
        ms_ts = int(item[0])
        price = float(item[1])
        if price <= 0:
            continue
        utc_day = datetime.fromtimestamp(ms_ts / 1000.0, tz=UTC).strftime("%Y-%m-%d")
        prev = by_day.get(utc_day)
        if prev is None or ms_ts >= prev[0]:
            by_day[utc_day] = (ms_ts, price)

    rows: list[dict[str, Any]] = []
    for day_str in sorted(by_day.keys()):
        ms_ts, price = by_day[day_str]
        rows.append(
            {
                "asset_id": "BTC",
                "observed_at_utc": date_to_daily_close_utc(day_str),
                "granularity": "1d",
                "price": price,
                "currency": "USD",
                "source_id": COINGECKO_SOURCE_ID,
                "source_native_ts": str(ms_ts),
                "ingested_at_utc": ingested_at_utc,
            }
        )
    return rows


def ingest_btc_daily(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    from_date: date | None = None,
    to_date: date | None = None,
    days: int = 365,
    api_key: str | None = None,
    min_delay_sec: float = 3.0,
) -> dict[str, Any]:
    """Ingest BTC/USD daily prices from CoinGecko Demo API with cache and checkpoints."""
    end_d = to_date or datetime.now(UTC).date()
    start_d = from_date or (end_d - timedelta(days=days))
    window_key = f"{start_d.isoformat()}_{end_d.isoformat()}"

    if repo.get_checkpoint_status(conn, "coingecko", window_key) == "done":
        return {"status": "cached_done", "window": window_key, "rows_upserted": 0}

    repo.set_checkpoint(conn, source="coingecko", cursor_or_window_utc=window_key, status="running")
    conn.commit()

    cache_path = cache_dir / "coingecko" / f"btc_usd_market_chart_{window_key}.json"
    try:
        req_days = min(max((end_d - start_d).days + 1, 1), 365)
        resp = client.get_cached(
            source_key="coingecko",
            url=f"{COINGECKO_BASE}/coins/bitcoin/market_chart",
            params={"vs_currency": "usd", "days": str(req_days), "interval": "daily"},
            headers=_auth_headers(api_key),
            cache_path=cache_path,
            min_delay_sec=min_delay_sec,
        )
        payload = json.loads(resp.body)
        ingested_at = now_utc()
        repo.upsert_source(
            conn,
            source_id=COINGECKO_SOURCE_ID,
            source_type="price_provider",
            publisher="CoinGecko",
            title="CoinGecko Demo API (BTC/USD daily market_chart)",
            url="https://www.coingecko.com/en/api",
            retrieved_at_utc=resp.retrieved_at_utc,
            licence_note="CoinGecko Public/Demo API (attribution required; educational prototype).",
        )
        rows = parse_market_chart_daily(payload, ingested_at)
        rows = [
            r
            for r in rows
            if start_d.isoformat() <= r["observed_at_utc"][:10] <= end_d.isoformat()
        ]
        count = repo.upsert_prices(conn, rows)
        repo.set_checkpoint(conn, source="coingecko", cursor_or_window_utc=window_key, status="done")
        conn.commit()
        return {
            "status": "done",
            "window": window_key,
            "rows_upserted": count,
            "from_cache": resp.from_cache,
        }
    except Exception as exc:
        repo.set_checkpoint(
            conn,
            source="coingecko",
            cursor_or_window_utc=window_key,
            status="failed",
            error_note=str(exc)[:500],
        )
        conn.commit()
        return {"status": "failed", "window": window_key, "error": str(exc)}
