"""Yahoo Finance multi-asset daily OHLCV client (XAU GC=F and BTC-USD) for multi-year backfill."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.ingestion.base import CachedHttpClient
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.timeutil import date_to_daily_close_utc, now_utc

YAHOO_CHART_HOSTS = (
    "https://query2.finance.yahoo.com/v8/finance/chart",
    "https://query1.finance.yahoo.com/v8/finance/chart",
)
YAHOO_GOLD_SOURCE_ID = "yahoo_finance_gc_f"
YAHOO_BTC_SOURCE_ID = "yahoo_finance_btc_usd"
STANDARD_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

YAHOO_ASSET_SPECS: dict[str, dict[str, str]] = {
    "XAU": {
        "symbol": "GC=F",
        "source_id": YAHOO_GOLD_SOURCE_ID,
        "publisher": "Yahoo Finance (GC=F Gold Futures)",
        "title": "Yahoo Finance Chart API v8 — Gold Futures (GC=F, multi-year daily OHLCV)",
        "licence_note": (
            "Keyless unofficial public chart endpoint cached locally for educational MVP prototype "
            "(Decision 7; multi-year backfill)."
        ),
    },
    "BTC": {
        "symbol": "BTC-USD",
        "source_id": YAHOO_BTC_SOURCE_ID,
        "publisher": "Yahoo Finance (BTC-USD Daily Spot)",
        "title": "Yahoo Finance Chart API v8 — Bitcoin USD (BTC-USD, multi-year daily OHLCV)",
        "licence_note": (
            "Keyless unofficial public chart endpoint cached locally for educational multi-year "
            "BTC backfill beyond CoinGecko's 365-day free market_chart cap."
        ),
    },
}


def parse_yahoo_asset_daily(
    payload: dict[str, Any],
    *,
    asset_id: str,
    source_id: str,
    ingested_at_utc: str,
    from_date: date | None = None,
    to_date: date | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse Yahoo Finance v8 chart JSON into canonical daily close rows for any supported asset."""
    chart = payload.get("chart") or {}
    results = chart.get("result") or []
    if not results:
        return [], {"asset_id": asset_id, "symbol": None, "raw_points": 0, "null_closes_skipped": 0}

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
                "asset_id": asset_id,
                "observed_at_utc": date_to_daily_close_utc(day_str),
                "granularity": "1d",
                "price": close_val,
                "currency": meta_raw.get("currency", "USD"),
                "source_id": source_id,
                "source_native_ts": f"{ts_int}|o={ohlcv['o']}|h={ohlcv['h']}|l={ohlcv['l']}|v={ohlcv['v']}",
                "ingested_at_utc": ingested_at_utc,
            }
        )

    meta = {
        "asset_id": asset_id,
        "symbol": meta_raw.get("symbol"),
        "currency": meta_raw.get("currency", "USD"),
        "raw_points": len(timestamps),
        "null_closes_skipped": null_skipped,
        "effective_from": rows[0]["observed_at_utc"][:10] if rows else None,
        "effective_to": rows[-1]["observed_at_utc"][:10] if rows else None,
    }
    return rows, meta


def _existing_preserved_timestamps(
    conn: sqlite3.Connection,
    asset_id: str,
    preserve_sources: set[str],
) -> set[str]:
    if not preserve_sources:
        return set()
    placeholders = ",".join("?" for _ in preserve_sources)
    rows = conn.execute(
        f"""
        SELECT observed_at_utc
        FROM prices
        WHERE asset_id = ? AND granularity = '1d' AND source_id IN ({placeholders})
        """,
        (asset_id, *sorted(preserve_sources)),
    ).fetchall()
    return {str(r[0]) for r in rows}


def ingest_yahoo_asset_daily(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    asset_id: str,
    from_date: date,
    to_date: date,
    range_param: str | None = None,
    use_period_params: bool = False,
    min_delay_sec: float = 1.5,
    preserve_existing_sources: set[str] | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Ingest multi-year daily closes from Yahoo Finance v8 chart API for XAU (GC=F) or BTC (BTC-USD).

    Tries query2.finance.yahoo.com first and falls back to query1.finance.yahoo.com if rate-limited.
    When preserve_existing_sources is provided (e.g. {'src_coingecko'} for BTC), dates already stored
    from those sources are kept untouched so there are no duplicate or overwritten CoinGecko rows.
    """
    asset_key = asset_id.upper()
    if asset_key not in YAHOO_ASSET_SPECS:
        raise ValueError(f"Unsupported Yahoo Finance asset_id: {asset_id!r}")

    spec = YAHOO_ASSET_SPECS[asset_key]
    symbol = spec["symbol"]
    source_id = spec["source_id"]

    span_days = max(1, (to_date - from_date).days + 1)
    chosen_range = range_param or ("5y" if span_days > 365 else "1y")
    window_key = f"{symbol.lower().replace('=', '_').replace('-', '_')}_{chosen_range}_1d_{from_date.isoformat()}_{to_date.isoformat()}"

    if not force_refresh and repo.get_checkpoint_status(conn, source_id, window_key) == "done":
        return {
            "status": "cached_done",
            "asset_id": asset_key,
            "source_id": source_id,
            "window": window_key,
            "rows_upserted": 0,
            "rows_skipped_preserved": 0,
        }

    repo.set_checkpoint(conn, source=source_id, cursor_or_window_utc=window_key, status="running")
    conn.commit()

    cache_path = cache_dir / source_id / f"{window_key}.json"
    if use_period_params:
        p1 = int(datetime(from_date.year, from_date.month, from_date.day, 0, 0, 0, tzinfo=UTC).timestamp())
        p2 = int(
            datetime(to_date.year, to_date.month, to_date.day, 23, 59, 59, tzinfo=UTC).timestamp()
        ) + 86400
        params: dict[str, Any] = {"period1": str(p1), "period2": str(p2), "interval": "1d"}
    else:
        params = {"range": chosen_range, "interval": "1d"}

    headers = {"User-Agent": STANDARD_USER_AGENT, "Accept": "*/*"}

    resp = None
    last_exc: Exception | None = None
    used_url = ""
    for base_url in YAHOO_CHART_HOSTS:
        url = f"{base_url}/{symbol}"
        try:
            resp = client.get_cached(
                source_key=source_id,
                url=url,
                params=params,
                headers=headers,
                cache_path=cache_path,
                min_delay_sec=min_delay_sec,
                force_refresh=force_refresh,
            )
            used_url = url
            break
        except Exception as exc:
            last_exc = exc

    if resp is None:
        err_msg = str(last_exc) if last_exc else "Unknown Yahoo Finance error"
        repo.set_checkpoint(
            conn,
            source=source_id,
            cursor_or_window_utc=window_key,
            status="failed",
            error_note=err_msg[:500],
        )
        conn.commit()
        return {
            "status": "failed",
            "asset_id": asset_key,
            "source_id": source_id,
            "window": window_key,
            "error": err_msg,
        }

    payload = json.loads(resp.body)
    ingested_at = now_utc()
    repo.upsert_source(
        conn,
        source_id=source_id,
        source_type="price_provider",
        publisher=spec["publisher"],
        title=spec["title"],
        url=f"{used_url}?range={chosen_range}&interval=1d",
        retrieved_at_utc=resp.retrieved_at_utc,
        licence_note=spec["licence_note"],
    )

    rows, meta = parse_yahoo_asset_daily(
        payload,
        asset_id=asset_key,
        source_id=source_id,
        ingested_at_utc=ingested_at,
        from_date=from_date,
        to_date=to_date,
    )

    skipped_preserved = 0
    if preserve_existing_sources:
        preserved_ts = _existing_preserved_timestamps(conn, asset_key, preserve_existing_sources)
        filtered_rows = [r for r in rows if r["observed_at_utc"] not in preserved_ts]
        skipped_preserved = len(rows) - len(filtered_rows)
        rows = filtered_rows

    count = repo.upsert_prices(conn, rows)
    repo.set_checkpoint(conn, source=source_id, cursor_or_window_utc=window_key, status="done")
    conn.commit()
    return {
        "status": "done",
        "asset_id": asset_key,
        "source_id": source_id,
        "window": window_key,
        "rows_upserted": count,
        "rows_skipped_preserved": skipped_preserved,
        "from_cache": resp.from_cache,
        "meta": meta,
    }


def ingest_btc_yahoo_daily(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    from_date: date,
    to_date: date,
    min_delay_sec: float = 1.5,
    preserve_coingecko: bool = True,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Convenience wrapper for multi-year BTC-USD daily close ingestion from Yahoo Finance."""
    return ingest_yahoo_asset_daily(
        conn,
        client,
        cache_dir,
        asset_id="BTC",
        from_date=from_date,
        to_date=to_date,
        min_delay_sec=min_delay_sec,
        preserve_existing_sources={"src_coingecko"} if preserve_coingecko else None,
        force_refresh=force_refresh,
    )


def ingest_xau_yahoo_multiyear(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    from_date: date,
    to_date: date,
    min_delay_sec: float = 1.5,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Convenience wrapper for multi-year XAU (GC=F) daily close ingestion from Yahoo Finance."""
    return ingest_yahoo_asset_daily(
        conn,
        client,
        cache_dir,
        asset_id="XAU",
        from_date=from_date,
        to_date=to_date,
        min_delay_sec=min_delay_sec,
        force_refresh=force_refresh,
    )
