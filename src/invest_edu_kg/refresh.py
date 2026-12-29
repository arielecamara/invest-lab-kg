"""Phase 5A: data freshness reporting and on-demand incremental refresh (Option A).

Public API for Phase 5B (API + FastMCP):
  - get_data_freshness(...)
  - refresh_incremental(...)
  - invest_edu_kg.narrative_buildup.get_narrative_buildup(...)
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.config import (
    Settings,
    load_event_categories,
    load_macro_series,
    load_pipeline_config,
    load_rss_feeds,
    load_settings,
    load_trusted_sources,
)
from invest_edu_kg.graph.build import build_and_save_graph
from invest_edu_kg.graph.neo4j_export import export_neo4j
from invest_edu_kg.ingestion.base import CachedHttpClient
from invest_edu_kg.ingestion.coingecko import ingest_btc_daily
from invest_edu_kg.ingestion.fred import ingest_fred_macro
from invest_edu_kg.ingestion.gdelt import ingest_gdelt_events
from invest_edu_kg.ingestion.linking import link_events_and_macro
from invest_edu_kg.ingestion.movements import detect_movements
from invest_edu_kg.ingestion.pipeline import seed_assets
from invest_edu_kg.ingestion.rss import ingest_rss_feeds
from invest_edu_kg.ingestion.yahoo_gold import ingest_xau_daily
from invest_edu_kg.storage.db import init_db, session
from invest_edu_kg.timeutil import format_utc

PRICE_ASSETS = ("XAU", "BTC")


def _as_utc(now_utc: datetime | None) -> datetime:
    if now_utc is None:
        return datetime.now(UTC)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=UTC)
    return now_utc.astimezone(UTC)


def _resolve_settings(
    settings: Settings | None,
    sqlite_path: str | Path | None,
    graph_path: str | Path | None,
) -> Settings:
    s = settings or load_settings()
    changes: dict[str, Any] = {}
    if sqlite_path is not None:
        changes["sqlite_path"] = Path(sqlite_path).resolve()
    if graph_path is not None:
        changes["graph_path"] = Path(graph_path).resolve()
    return replace(s, **changes) if changes else s


def _ro_connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> Any:
    try:
        row = conn.execute(sql, params).fetchone()
    except sqlite3.Error:
        return None
    return None if row is None else row[0]


def _days_behind(latest: str | None, today: date) -> int | None:
    if not latest:
        return None
    return max((today - date.fromisoformat(str(latest)[:10])).days, 0)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _market_close(asset: str, day: date) -> datetime | None:
    """When the daily close becomes available. Gold closes at 17:00 New York time on weekdays.

    US daylight-saving rules are computed here so this also works on Windows without tzdata.
    """
    if asset == "BTC":
        return datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC)
    if day.weekday() >= 5:
        return None
    dst_start = _nth_weekday(day.year, 3, 6, 2)   # second Sunday of March
    dst_end = _nth_weekday(day.year, 11, 6, 1)    # first Sunday of November
    hour = 21 if dst_start < day < dst_end else 22
    return datetime.combine(day, time(hour), tzinfo=UTC)


def _amsterdam_label(instant: datetime) -> str:
    def last_sunday(year: int, month: int) -> date:
        first_next = date(year, month + 1, 1)
        last = first_next - timedelta(days=1)
        return last - timedelta(days=(last.weekday() - 6) % 7)

    start = datetime.combine(last_sunday(instant.year, 3), time(1), tzinfo=UTC)
    end = datetime.combine(last_sunday(instant.year, 10), time(1), tzinfo=UTC)
    summer = start <= instant < end
    local = instant + timedelta(hours=2 if summer else 1)
    return local.strftime("%H:%M") + (" CEST" if summer else " CET")


def _price_close_status(prices: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Count only completed daily closes that are missing; future closes and gold weekends do not count."""
    now = _as_utc(now)
    today = now.date()
    assets: dict[str, Any] = {}
    missing_dates: set[date] = set()
    upcoming: list[tuple[datetime, str]] = []
    complete = True

    for asset in PRICE_ASSETS:
        latest_raw = prices[asset]["latest_date"]
        latest = date.fromisoformat(str(latest_raw)[:10]) if latest_raw else None
        expected: date | None = None
        for offset in range(0, 10):
            day = today - timedelta(days=offset)
            close = _market_close(asset, day)
            if close is not None and close <= now:
                expected = day
                break
        assert expected is not None

        for offset in range(-1, 10):
            day = today + timedelta(days=offset)
            close = _market_close(asset, day)
            if close is not None and close > now and (latest is None or day > latest):
                upcoming.append((close, asset))
                break

        if latest is None:
            complete = False
            assets[asset] = {"expected_date": expected.isoformat(), "days_behind": None}
            continue

        missing: list[date] = []
        day = latest + timedelta(days=1)
        while day <= expected:
            if asset != "XAU" or day.weekday() < 5:
                missing.append(day)
            day += timedelta(days=1)
        missing_dates.update(missing)
        assets[asset] = {"expected_date": expected.isoformat(), "days_behind": len(missing)}

    upcoming.sort()
    next_close = upcoming[0][0] if upcoming else None
    return {
        "days_behind": len(missing_dates) if complete else None,
        "is_stale": (not complete) or bool(missing_dates),
        "assets": assets,
        "next_close_utc": format_utc(next_close) if next_close else None,
        "next_close_asset": upcoming[0][1] if upcoming else None,
        "next_close_label": _amsterdam_label(next_close) if next_close else None,
    }


def get_data_freshness(
    settings: Settings | None = None,
    *,
    now_utc: datetime | None = None,
    sqlite_path: str | Path | None = None,
    graph_path: str | Path | None = None,
    stale_after_days: int | None = None,
) -> dict[str, Any]:
    """Report how current the local data and knowledge graph are (read-only).

    days_behind = today (UTC) minus the latest recorded UTC date, never negative.
    is_stale = days_behind >= stale_after_days (default from config/pipeline.yaml
    freshness.stale_after_days, else 1). A missing source counts as stale.
    overall days_behind = max over prices (XAU, BTC), news and macro; overall is_stale
    is true when any of those is stale. Gold trades on weekdays only, so weekends can
    make XAU look 1-2 days behind without missing data.
    price_close_status counts only completed market closes that are missing (used by the UI).
    """
    s = _resolve_settings(settings, sqlite_path, graph_path)
    now = _as_utc(now_utc)
    today = now.date()
    if stale_after_days is None:
        try:
            stale_after_days = int((load_pipeline_config(s.config_dir).get("freshness") or {}).get("stale_after_days", 1))
        except Exception:
            stale_after_days = 1
    stale_after_days = max(int(stale_after_days), 0)

    def entry(latest: str | None, **extra: Any) -> dict[str, Any]:
        db = _days_behind(latest, today)
        return {
            "latest": latest,
            "latest_date": str(latest)[:10] if latest else None,
            "days_behind": db,
            "is_stale": True if db is None else db >= stale_after_days,
            **extra,
        }

    prices: dict[str, Any] = {}
    news: dict[str, Any] = entry(None, count=0)
    macro: dict[str, Any] = entry(None, count=0, latest_realtime_start=None, latest_released_at_utc=None)
    db_exists = s.sqlite_path.exists()
    if db_exists:
        conn = _ro_connect(s.sqlite_path)
        try:
            for asset in PRICE_ASSETS:
                latest = _scalar(
                    conn,
                    "SELECT MAX(observed_at_utc) FROM prices WHERE asset_id = ? AND granularity = '1d'",
                    (asset,),
                )
                count = _scalar(conn, "SELECT COUNT(*) FROM prices WHERE asset_id = ?", (asset,)) or 0
                prices[asset] = entry(latest, count=int(count))
            news_latest = _scalar(conn, "SELECT MAX(published_at_utc) FROM news_articles")
            news = entry(news_latest, count=int(_scalar(conn, "SELECT COUNT(*) FROM news_articles") or 0))
            macro_latest_obs = _scalar(conn, "SELECT MAX(observation_date) FROM macro_observations")
            macro = entry(
                macro_latest_obs,
                count=int(_scalar(conn, "SELECT COUNT(*) FROM macro_observations") or 0),
                latest_observation_date=macro_latest_obs,
                latest_realtime_start=_scalar(conn, "SELECT MAX(realtime_start) FROM macro_observations"),
                latest_released_at_utc=_scalar(conn, "SELECT MAX(released_at_utc) FROM macro_observations"),
            )
            kg_built = _scalar(
                conn,
                "SELECT MAX(updated_at_utc) FROM ingestion_checkpoints WHERE source = 'graph' AND status = 'done'",
            )
        finally:
            conn.close()
    else:
        for asset in PRICE_ASSETS:
            prices[asset] = entry(None, count=0)
        kg_built = None

    kg: dict[str, Any] = {
        "path": str(s.graph_path),
        "present": s.graph_path.exists(),
        "schema_version": None,
        "built_at_utc": kg_built,
        "total_nodes": None,
        "total_edges": None,
        "nodes_by_label": {},
        "edges_by_type": {},
    }
    if s.graph_path.exists():
        try:
            data = json.loads(s.graph_path.read_text(encoding="utf-8"))
            nodes = data.get("nodes") or []
            links = data.get("links") or data.get("edges") or []
            by_label: dict[str, int] = {}
            for n in nodes:
                lbl = str(n.get("label", "Unknown"))
                by_label[lbl] = by_label.get(lbl, 0) + 1
            by_type: dict[str, int] = {}
            for e in links:
                t = str(e.get("type", "Unknown"))
                by_type[t] = by_type.get(t, 0) + 1
            kg.update(
                schema_version=(data.get("graph") or {}).get("schema_version"),
                total_nodes=len(nodes),
                total_edges=len(links),
                nodes_by_label=by_label,
                edges_by_type=by_type,
            )
            if not kg["built_at_utc"]:
                kg["built_at_utc"] = format_utc(datetime.fromtimestamp(s.graph_path.stat().st_mtime, tz=UTC))
        except Exception as exc:  # corrupt graph file: report, do not fail
            kg["error"] = str(exc)[:200]

    tracked = [prices[a]["days_behind"] for a in PRICE_ASSETS] + [news["days_behind"], macro["days_behind"]]
    known = [d for d in tracked if d is not None]
    overall_days = max(known) if known and len(known) == len(tracked) else None
    overall_stale = any(
        x["is_stale"] for x in [prices[a] for a in PRICE_ASSETS] + [news, macro]
    )
    price_days = [prices[a]["days_behind"] for a in PRICE_ASSETS if prices[a]["days_behind"] is not None]
    return {
        "as_of_utc": format_utc(now),
        "as_of_date": today.isoformat(),
        "stale_after_days": stale_after_days,
        "sqlite_path": str(s.sqlite_path),
        "database_present": db_exists,
        "prices": prices,
        "news_articles": news,
        "macro_observations": macro,
        "knowledge_graph": kg,
        "price_days_behind": max(price_days) if len(price_days) == len(PRICE_ASSETS) else None,
        "price_close_status": _price_close_status(prices, now),
        "days_behind": overall_days,
        "is_stale": bool(overall_stale),
    }


def _backup_sqlite(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(dest))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _delta(latest: str | None, today: date, default_start: date) -> dict[str, Any]:
    """Delta = last recorded date + 1 day .. today. Empty source starts at default_start."""
    if latest:
        start = date.fromisoformat(str(latest)[:10]) + timedelta(days=1)
    else:
        start = default_start
    if start > today:
        return {"already_up_to_date": True, "delta_days": 0, "from_date": None, "to_date": today.isoformat(),
                "last_recorded_date": str(latest)[:10] if latest else None}
    return {
        "already_up_to_date": False,
        "delta_days": (today - start).days + 1,
        "from_date": start.isoformat(),
        "to_date": today.isoformat(),
        "last_recorded_date": str(latest)[:10] if latest else None,
    }


def refresh_incremental(
    settings: Settings | None = None,
    *,
    now_utc: datetime | None = None,
    export_neo4j_files: bool = True,
    sqlite_path: str | Path | None = None,
    graph_path: str | Path | None = None,
    http_client: Any | None = None,
    fred_api_key: str | None = None,
    backup: bool = True,
) -> dict[str, Any]:
    """Fetch only the missing delta per source, then relink, rebuild kg.json and export Neo4j.

    Steps: pre-write backups -> per-source delta (last recorded date + 1 .. today UTC) ->
    BTC (CoinGecko), XAU (Yahoo GC=F, pax-gold fallback), news (GDELT delta window + 5 RSS
    feeds, deduplicated by URL), FRED macro only when a FRED API key is available ->
    movement detection -> strict UTC linking (24h_immediate + 7d_buildup) -> kg.json v1.2 ->
    Neo4j export v1.2. Sources already up to date are skipped without any request.
    http_client lets tests inject a mocked client (must provide get_cached like CachedHttpClient).
    """
    s = _resolve_settings(settings, sqlite_path, graph_path)
    now = _as_utc(now_utc)
    today = now.date()
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    s.ensure_data_dirs()
    init_db(s.sqlite_path)

    pipeline_cfg = load_pipeline_config(s.config_dir)
    trusted_cfg = load_trusted_sources(s.config_dir)
    categories_cfg = load_event_categories(s.config_dir)
    macro_cfg = load_macro_series(s.config_dir)
    rate_cfg = pipeline_cfg.get("rate_limits") or {}
    gdelt_cfg = pipeline_cfg.get("gdelt") or {}
    horizon_days = int((pipeline_cfg.get("horizon") or {}).get("initial_months", 12)) * 30 + 5
    default_start = today - timedelta(days=horizon_days)

    freshness_before = get_data_freshness(s, now_utc=now)

    backups: dict[str, str | None] = {"sqlite": None, "graph": None}
    if backup:
        bdir = s.data_dir / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        db_backup = bdir / f"invest_edu_before_refresh_{stamp}.db"
        _backup_sqlite(s.sqlite_path, db_backup)
        backups["sqlite"] = str(db_backup)
        if s.graph_path.exists():
            kg_backup = bdir / f"kg_before_refresh_{stamp}.json"
            shutil.copy2(s.graph_path, kg_backup)
            backups["graph"] = str(kg_backup)

    key = fred_api_key if fred_api_key is not None else (s.fred_api_key or os.environ.get("FRED_API_KEY") or None)
    sources: dict[str, Any] = {}

    owns_client = http_client is None
    client = http_client or CachedHttpClient(
        connect_timeout=float(rate_cfg.get("connect_timeout_sec", 10.0)),
        read_timeout=float(rate_cfg.get("read_timeout_sec", 30.0)),
        max_retries=int(rate_cfg.get("max_retries", 5)),
        backoff_base_sec=float(rate_cfg.get("backoff_base_sec", 2.0)),
    )
    try:
        with session(s.sqlite_path) as conn:
            seed_assets(conn, pipeline_cfg)
            conn.commit()

            def latest(sql: str, params: tuple[Any, ...] = ()) -> str | None:
                return _scalar(conn, sql, params)

            # --- BTC prices (CoinGecko) ---
            d = _delta(latest("SELECT MAX(observed_at_utc) FROM prices WHERE asset_id = 'BTC'"), today, default_start)
            if not d["already_up_to_date"]:
                d["result"] = ingest_btc_daily(
                    conn, client, s.cache_dir,
                    from_date=date.fromisoformat(d["from_date"]), to_date=today,
                    days=d["delta_days"], api_key=s.coingecko_demo_api_key,
                    min_delay_sec=float(rate_cfg.get("coingecko_min_delay_sec", 3.0)),
                )
            sources["btc_prices"] = d

            # --- XAU prices (Yahoo GC=F, pax-gold fallback) ---
            d = _delta(latest("SELECT MAX(observed_at_utc) FROM prices WHERE asset_id = 'XAU'"), today, default_start)
            if not d["already_up_to_date"]:
                res = ingest_xau_daily(
                    conn, client, s.cache_dir,
                    from_date=date.fromisoformat(d["from_date"]), to_date=today,
                    horizon_days=d["delta_days"],
                    min_delay_sec=float(rate_cfg.get("yahoo_finance_min_delay_sec", 1.0)),
                    coingecko_api_key=s.coingecko_demo_api_key,
                    coingecko_min_delay_sec=float(rate_cfg.get("coingecko_min_delay_sec", 3.0)),
                )
                d["result"] = res
                d["fallback_used"] = bool(res.get("fallback_used"))
                if res.get("status") == "failed" and not res.get("fallback_used"):
                    fb = _pax_gold_delta_fallback(
                        conn, client, s, date.fromisoformat(d["from_date"]), today,
                        yahoo_error=str(res.get("error", "")),
                        api_key=s.coingecko_demo_api_key,
                        min_delay_sec=float(rate_cfg.get("coingecko_min_delay_sec", 3.0)),
                    )
                    d["fallback"] = fb
                    d["fallback_used"] = fb.get("status") == "fallback_done"
            sources["xau_prices"] = d

            # --- News: GDELT delta window + RSS feeds ---
            d = _delta(latest("SELECT MAX(published_at_utc) FROM news_articles"), today, default_start)
            if not d["already_up_to_date"]:
                start_d = date.fromisoformat(d["from_date"])
                before = int(latest("SELECT COUNT(*) FROM news_articles") or 0)
                d["gdelt"] = ingest_gdelt_events(
                    conn, client, s.cache_dir,
                    trusted_config=trusted_cfg, categories_config=categories_cfg,
                    start_dt=datetime(start_d.year, start_d.month, start_d.day, tzinfo=UTC),
                    end_dt=datetime(today.year, today.month, today.day, 23, 59, 59, tzinfo=UTC),
                    slice_days=int(gdelt_cfg.get("slice_days", 30)),
                    max_records=int(gdelt_cfg.get("max_records_per_slice", 250)),
                    min_delay_sec=float(rate_cfg.get("gdelt_min_delay_sec", 7.0)),
                )
                d["rss"] = ingest_rss_feeds(
                    conn, client, s.cache_dir,
                    rss_config=load_rss_feeds(s.config_dir),
                    trusted_config=trusted_cfg, categories_config=categories_cfg,
                    today=today,
                )
                d["articles_added"] = int(latest("SELECT COUNT(*) FROM news_articles") or 0) - before
            sources["news"] = d

            # --- FRED macro (only with key) ---
            macro_skipped_no_key = not bool(key)
            d = _delta(latest("SELECT MAX(realtime_start) FROM macro_observations"), today, default_start)
            d["delta_basis"] = "max(realtime_start)"
            if macro_skipped_no_key:
                d["status"] = "skipped_no_key"
            elif not d["already_up_to_date"]:
                before = int(latest("SELECT COUNT(*) FROM macro_observations") or 0)
                d["result"] = ingest_fred_macro(
                    conn, client, s.cache_dir, macro_config=macro_cfg, api_key=key,
                    from_date=date.fromisoformat(d["from_date"]), to_date=today,
                    min_delay_sec=float(rate_cfg.get("fred_min_delay_sec", 1.0)),
                )
                d["observations_added"] = int(latest("SELECT COUNT(*) FROM macro_observations") or 0) - before
            sources["macro"] = d

            any_fetch = any(not v["already_up_to_date"] for v in sources.values() if not (
                v is sources["macro"] and macro_skipped_no_key))

            movements = detect_movements(conn, pipeline_cfg, rebuild=False)
            linking = link_events_and_macro(conn, pipeline_cfg, categories_cfg, macro_cfg, rebuild=True)
            graph = build_and_save_graph(conn, s.graph_path, macro_config=macro_cfg)
            conn.commit()
    finally:
        if owns_client:
            client.close()

    export = export_neo4j(s.neo4j_export_dir, graph_path=s.graph_path) if export_neo4j_files else None
    freshness_after = get_data_freshness(s, now_utc=now)
    return {
        "as_of_utc": format_utc(now),
        "backups": backups,
        "sources": sources,
        "macro_skipped_no_key": macro_skipped_no_key,
        "any_source_fetched": bool(any_fetch),
        "movements": movements,
        "linking": linking,
        "graph": graph,
        "neo4j_export": export,
        "freshness_before": freshness_before,
        "freshness_after": freshness_after,
    }


def _pax_gold_delta_fallback(
    conn: sqlite3.Connection,
    client: Any,
    s: Settings,
    start_d: date,
    end_d: date,
    *,
    yahoo_error: str,
    api_key: str | None,
    min_delay_sec: float,
) -> dict[str, Any]:
    """Fill only missing XAU delta dates from CoinGecko pax-gold; never overwrite stored rows."""
    from invest_edu_kg.ingestion.yahoo_gold import ingest_pax_gold_fallback

    existing = {
        str(r[0]): tuple(r)
        for r in conn.execute(
            "SELECT observed_at_utc, price, currency, source_id, source_native_ts, ingested_at_utc "
            "FROM prices WHERE asset_id = 'XAU'"
        )
    }
    fb = ingest_pax_gold_fallback(
        conn, client, s.cache_dir, start_d=start_d, end_d=end_d, yahoo_error=yahoo_error,
        coingecko_api_key=api_key, min_delay_sec=min_delay_sec,
    )
    restored = 0
    for ts, row in existing.items():
        cur = conn.execute(
            "SELECT source_id FROM prices WHERE asset_id = 'XAU' AND observed_at_utc = ?", (ts,)
        ).fetchone()
        if cur is not None and str(cur[0]) != str(row[3]):
            conn.execute(
                "UPDATE prices SET price = ?, currency = ?, source_id = ?, source_native_ts = ?, ingested_at_utc = ? "
                "WHERE asset_id = 'XAU' AND observed_at_utc = ?",
                (row[1], row[2], row[3], row[4], row[5], ts),
            )
            restored += 1
    conn.commit()
    fb = dict(fb)
    fb["existing_rows_restored"] = restored
    return fb
