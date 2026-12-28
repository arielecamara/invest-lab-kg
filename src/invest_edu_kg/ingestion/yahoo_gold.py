"""Yahoo Finance Gold Futures (GC=F) daily OHLCV client for Gold (XAU/USD) (Decision 7)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.ingestion.base import CachedHttpClient
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.timeutil import date_to_daily_close_utc, now_utc

YAHOO_GC_F_URL = "https://query1.finance.yahoo.com/v8/finance/chart/GC=F"
YAHOO_GOLD_SOURCE_ID = "yahoo_finance_gc_f"
STANDARD_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def parse_yahoo_chart_daily(
    payload: dict[str, Any],
    *,
    ingested_at_utc: str,
    from_date: date | None = None,
    to_date: date | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse Yahoo Finance v8 chart JSON into canonical daily close price rows."""
    chart = payload.get("chart") or {}
    results = chart.get("result") or []
    if not results:
        return [], {"symbol": "GC=F", "raw_points": 0, "null_closes_skipped": 0}

    result0 = results[0]
    meta_raw = result0.get("meta") or {}
    timestamps = result0.get("timestamp") or []
    quotes = (result0.get("indicators") or {}).get("quote") or [{}]
    q0 = quotes[0] if quotes else {}
    closes = q0.get("close") or []
    opens = q0.get("open") or []
    highs = q0.get("high") or []
    lows = q0.get("low") or []
    volumes = q0.get("volume") or []

    by_day: dict[str, tuple[int, float, dict[str, Any]]] = {}
    null_skipped = 0

    for idx, ts in enumerate(timestamps):
        close_val = closes[idx] if idx < len(closes) else None
        if close_val is None or float(close_val) <= 0:
            null_skipped += 1
            continue
        ts_int = int(ts)
        utc_day = datetime.fromtimestamp(ts_int, tz=UTC).strftime("%Y-%m-%d")
        if from_date and utc_day < from_date.isoformat():
            continue
        if to_date and utc_day > to_date.isoformat():
            continue
        ohlcv = {
            "ts": ts_int,
            "o": opens[idx] if idx < len(opens) else None,
            "h": highs[idx] if idx < len(highs) else None,
            "l": lows[idx] if idx < len(lows) else None,
            "c": float(close_val),
            "v": volumes[idx] if idx < len(volumes) else None,
        }
        prev = by_day.get(utc_day)
        if prev is None or ts_int >= prev[0]:
            by_day[utc_day] = (ts_int, float(close_val), ohlcv)

    rows: list[dict[str, Any]] = []
    for day_str in sorted(by_day.keys()):
        ts_int, close_val, ohlcv = by_day[day_str]
        rows.append(
            {
                "asset_id": "XAU",
                "observed_at_utc": date_to_daily_close_utc(day_str),
                "granularity": "1d",
                "price": close_val,
                "currency": meta_raw.get("currency", "USD"),
                "source_id": YAHOO_GOLD_SOURCE_ID,
                "source_native_ts": f"{ts_int}|o={ohlcv['o']}|h={ohlcv['h']}|l={ohlcv['l']}|v={ohlcv['v']}",
                "ingested_at_utc": ingested_at_utc,
            }
        )

    meta = {
        "symbol": meta_raw.get("symbol", "GC=F"),
        "currency": meta_raw.get("currency", "USD"),
        "raw_points": len(timestamps),
        "null_closes_skipped": null_skipped,
        "effective_from": rows[0]["observed_at_utc"][:10] if rows else None,
        "effective_to": rows[-1]["observed_at_utc"][:10] if rows else None,
    }
    return rows, meta


COINGECKO_PAX_GOLD_URL = "https://api.coingecko.com/api/v3/coins/pax-gold/market_chart"
PAX_GOLD_SOURCE_ID = "src_coingecko_pax_gold"


def _cached_yahoo_response_usable(cache_path: Path) -> bool:
    """Return True if a successful Yahoo Finance response is cached on disk."""
    if not cache_path.exists():
        return False
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return int(raw.get("http_status", 0)) == 200 and bool(str(raw.get("body", "")).strip())
    except Exception:
        return False


def parse_pax_gold_daily(
    payload: dict[str, Any],
    *,
    ingested_at_utc: str,
    from_date: date | None = None,
    to_date: date | None = None,
) -> list[dict[str, Any]]:
    """Convert CoinGecko pax-gold market_chart 'prices' [[ms, price], ...] to daily close rows."""
    by_day: dict[str, tuple[int, float]] = {}
    for item in payload.get("prices") or []:
        if not isinstance(item, list) or len(item) < 2 or item[1] is None:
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
    for day_str in sorted(by_day):
        if from_date and day_str < from_date.isoformat():
            continue
        if to_date and day_str > to_date.isoformat():
            continue
        ms_ts, price = by_day[day_str]
        rows.append(
            {
                "asset_id": "XAU",
                "observed_at_utc": date_to_daily_close_utc(day_str),
                "granularity": "1d",
                "price": price,
                "currency": "USD",
                "source_id": PAX_GOLD_SOURCE_ID,
                "source_native_ts": str(ms_ts),
                "ingested_at_utc": ingested_at_utc,
            }
        )
    return rows


def ingest_pax_gold_fallback(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    start_d: date,
    end_d: date,
    yahoo_error: str,
    coingecko_api_key: str | None = None,
    min_delay_sec: float = 3.0,
) -> dict[str, Any]:
    """Fallback Gold feed: CoinGecko pax-gold daily prices (gold-backed proxy).

    Used only when Yahoo Finance GC=F fails on a live refresh and no cached Yahoo
    response or stored yahoo_finance_gc_f XAU rows are available.
    """
    window_key = f"pax_gold_{start_d.isoformat()}_{end_d.isoformat()}"
    repo.set_checkpoint(
        conn, source=PAX_GOLD_SOURCE_ID, cursor_or_window_utc=window_key, status="running"
    )
    conn.commit()
    cache_path = cache_dir / PAX_GOLD_SOURCE_ID / f"pax_gold_usd_market_chart_{window_key}.json"
    headers = {"Accept": "application/json"}
    if coingecko_api_key:
        headers["x-cg-demo-api-key"] = coingecko_api_key
    try:
        days = min(max((end_d - start_d).days + 1, 1), 365)
        resp = client.get_cached(
            source_key="coingecko",
            url=COINGECKO_PAX_GOLD_URL,
            params={"vs_currency": "usd", "days": str(days), "interval": "daily"},
            headers=headers,
            cache_path=cache_path,
            min_delay_sec=min_delay_sec,
        )
        payload = json.loads(resp.body)
        ingested_at = now_utc()
        repo.upsert_source(
            conn,
            source_id=PAX_GOLD_SOURCE_ID,
            source_type="price_provider",
            publisher="CoinGecko (PAX Gold, PAXG/USD)",
            title="CoinGecko Demo API (PAX Gold market_chart, gold-backed proxy)",
            url="https://www.coingecko.com/en/coins/pax-gold",
            retrieved_at_utc=resp.retrieved_at_utc,
            licence_note=(
                "Fallback only: PAX Gold (PAXG) is a gold-backed token used as a proxy for XAU "
                "when Yahoo Finance GC=F returns HTTP 429 or fails on a live refresh without cache. "
                "CoinGecko Public/Demo API (attribution required; educational prototype)."
            ),
        )
        rows = parse_pax_gold_daily(
            payload, ingested_at_utc=ingested_at, from_date=start_d, to_date=end_d
        )
        count = repo.upsert_prices(conn, rows)
        repo.set_checkpoint(
            conn, source=PAX_GOLD_SOURCE_ID, cursor_or_window_utc=window_key, status="done"
        )
        conn.commit()
        return {
            "status": "fallback_done",
            "primary_source": YAHOO_GOLD_SOURCE_ID,
            "fallback_source": PAX_GOLD_SOURCE_ID,
            "yahoo_error": yahoo_error[:300],
            "window": window_key,
            "rows_upserted": count,
            "from_cache": resp.from_cache,
        }
    except Exception as exc:
        repo.set_checkpoint(
            conn,
            source=PAX_GOLD_SOURCE_ID,
            cursor_or_window_utc=window_key,
            status="failed",
            error_note=str(exc)[:500],
        )
        conn.commit()
        return {
            "status": "fallback_failed",
            "yahoo_error": yahoo_error[:300],
            "fallback_error": str(exc)[:300],
        }


def ingest_xau_daily(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    from_date: date | None = None,
    to_date: date | None = None,
    horizon_days: int = 365,
    min_delay_sec: float = 1.0,
    enable_fallback: bool = True,
    coingecko_api_key: str | None = None,
    coingecko_min_delay_sec: float = 3.0,
) -> dict[str, Any]:
    """Ingest Gold (XAU/USD via GC=F) daily prices from Yahoo Finance with cache and checkpoints.

    Yahoo Finance GC=F is the primary source. If it fails (e.g. HTTP 429) and there is no cached
    Yahoo response and no stored yahoo_finance_gc_f XAU rows, the CoinGecko pax-gold fallback
    is used automatically (source_id src_coingecko_pax_gold).
    """
    end_d = to_date or datetime.now(UTC).date()
    start_d = from_date or (end_d - timedelta(days=horizon_days))
    window_key = f"gc_f_1y_1d_{start_d.isoformat()}_{end_d.isoformat()}"

    if repo.get_checkpoint_status(conn, YAHOO_GOLD_SOURCE_ID, window_key) == "done":
        return {
            "status": "cached_done",
            "window": window_key,
            "rows_upserted": 0,
            "primary_source": YAHOO_GOLD_SOURCE_ID,
            "fallback_used": False,
        }

    repo.set_checkpoint(
        conn, source=YAHOO_GOLD_SOURCE_ID, cursor_or_window_utc=window_key, status="running"
    )
    conn.commit()

    cache_path = cache_dir / YAHOO_GOLD_SOURCE_ID / f"gc_f_1y_1d_{end_d.isoformat()}.json"
    try:
        resp = client.get_cached(
            source_key=YAHOO_GOLD_SOURCE_ID,
            url=YAHOO_GC_F_URL,
            params={"range": "1y", "interval": "1d"},
            headers={"User-Agent": STANDARD_USER_AGENT, "Accept": "application/json"},
            cache_path=cache_path,
            min_delay_sec=min_delay_sec,
        )
        payload = json.loads(resp.body)
        ingested_at = now_utc()
        repo.upsert_source(
            conn,
            source_id=YAHOO_GOLD_SOURCE_ID,
            source_type="price_provider",
            publisher="Yahoo Finance (GC=F Gold Futures)",
            title="Yahoo Finance Chart API v8 — Gold Futures (GC=F, 1y daily OHLCV)",
            url=f"{YAHOO_GC_F_URL}?range=1y&interval=1d",
            retrieved_at_utc=resp.retrieved_at_utc,
            licence_note=(
                "Keyless unofficial public chart endpoint cached locally for educational MVP prototype "
                "(Decision 7; replaces stale FreeGoldAPI)."
            ),
        )
        rows, meta = parse_yahoo_chart_daily(
            payload,
            ingested_at_utc=ingested_at,
            from_date=start_d,
            to_date=end_d,
        )
        count = repo.upsert_prices(conn, rows)
        repo.set_checkpoint(
            conn, source=YAHOO_GOLD_SOURCE_ID, cursor_or_window_utc=window_key, status="done"
        )
        conn.commit()
        return {
            "status": "done",
            "window": window_key,
            "rows_upserted": count,
            "primary_source": YAHOO_GOLD_SOURCE_ID,
            "from_cache": resp.from_cache,
            "fallback_used": False,
            "meta": meta,
        }
    except Exception as exc:
        repo.set_checkpoint(
            conn,
            source=YAHOO_GOLD_SOURCE_ID,
            cursor_or_window_utc=window_key,
            status="failed",
            error_note=str(exc)[:500],
        )
        conn.commit()
        failure: dict[str, Any] = {
            "status": "failed",
            "window": window_key,
            "error": str(exc),
            "fallback_used": False,
        }
        if not enable_fallback:
            return failure
        if _cached_yahoo_response_usable(cache_path):
            failure["fallback_skipped_reason"] = "cached Yahoo Finance response available"
            return failure
        stored_yahoo = conn.execute(
            "SELECT COUNT(*) FROM prices WHERE asset_id = 'XAU' AND source_id = ?",
            (YAHOO_GOLD_SOURCE_ID,),
        ).fetchone()[0]
        if int(stored_yahoo) > 0:
            failure["fallback_skipped_reason"] = (
                f"{int(stored_yahoo)} stored yahoo_finance_gc_f XAU rows kept as primary"
            )
            return failure
        failure["fallback"] = ingest_pax_gold_fallback(
            conn,
            client,
            cache_dir,
            start_d=start_d,
            end_d=end_d,
            yahoo_error=str(exc),
            coingecko_api_key=coingecko_api_key,
            min_delay_sec=coingecko_min_delay_sec,
        )
        failure["fallback_used"] = failure["fallback"].get("status") == "fallback_done"
        return failure
