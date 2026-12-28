"""Ordered batched ingestion, movement detection, linking, KG build, and Neo4j export pipeline."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Any

from invest_edu_kg.config import (
    Settings,
    load_event_categories,
    load_macro_series,
    load_pipeline_config,
    load_rss_feeds,
    load_trusted_sources,
)
from invest_edu_kg.graph.build import build_and_save_graph
from invest_edu_kg.graph.neo4j_export import export_neo4j
from invest_edu_kg.ingestion.base import CachedHttpClient
from invest_edu_kg.ingestion.coingecko import ingest_btc_daily
from invest_edu_kg.ingestion.fred import ingest_fred_macro
from invest_edu_kg.ingestion.yahoo_gold import ingest_xau_daily
from invest_edu_kg.ingestion.gdelt import ingest_gdelt_events
from invest_edu_kg.ingestion.linking import link_events_and_macro
from invest_edu_kg.ingestion.movements import detect_movements
from invest_edu_kg.ingestion.rss import ingest_rss_feeds
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session


def seed_assets(conn: sqlite3.Connection, pipeline_config: dict[str, Any]) -> None:
    for asset_id, spec in (pipeline_config.get("assets") or {}).items():
        repo.upsert_asset(
            conn,
            asset_id=asset_id,
            name=spec["name"],
            asset_class=spec["asset_class"],
            quote_currency=spec.get("quote_currency", "USD"),
            price_source=spec["price_source"],
            description=spec.get("description"),
        )


def run_pipeline(
    settings: Settings,
    *,
    source: str = "all",
    from_date: date | None = None,
    to_date: date | None = None,
    rebuild_movements: bool = False,
    run_export: bool = False,
) -> dict[str, Any]:
    """Execute the ordered batch pipeline."""
    settings.ensure_data_dirs()
    init_db(settings.sqlite_path)

    pipeline_cfg = load_pipeline_config(settings.config_dir)
    trusted_cfg = load_trusted_sources(settings.config_dir)
    categories_cfg = load_event_categories(settings.config_dir)
    macro_cfg = load_macro_series(settings.config_dir)

    rate_cfg = pipeline_cfg.get("rate_limits") or {}
    gdelt_cfg = pipeline_cfg.get("gdelt") or {}
    horizon_months = int((pipeline_cfg.get("horizon") or {}).get("initial_months", 12))
    horizon_days = horizon_months * 30 + 5  # ~365 days

    end_d = to_date or datetime.now(UTC).date()
    start_d = from_date or (end_d - timedelta(days=horizon_days))

    summary: dict[str, Any] = {
        "from_date": start_d.isoformat(),
        "to_date": end_d.isoformat(),
        "steps": {},
    }

    with session(settings.sqlite_path) as conn:
        seed_assets(conn, pipeline_cfg)
        conn.commit()

        with CachedHttpClient(
            connect_timeout=float(rate_cfg.get("connect_timeout_sec", 10.0)),
            read_timeout=float(rate_cfg.get("read_timeout_sec", 30.0)),
            max_retries=int(rate_cfg.get("max_retries", 5)),
            backoff_base_sec=float(rate_cfg.get("backoff_base_sec", 2.0)),
        ) as client:
            if source in ("all", "coingecko"):
                summary["steps"]["coingecko"] = ingest_btc_daily(
                    conn,
                    client,
                    settings.cache_dir,
                    from_date=start_d,
                    to_date=end_d,
                    days=horizon_days,
                    api_key=settings.coingecko_demo_api_key,
                    min_delay_sec=float(rate_cfg.get("coingecko_min_delay_sec", 3.0)),
                )

            if source in ("all", "yahoo_finance_gc_f"):
                summary["steps"]["yahoo_finance_gc_f"] = ingest_xau_daily(
                    conn,
                    client,
                    settings.cache_dir,
                    from_date=start_d,
                    to_date=end_d,
                    horizon_days=horizon_days,
                    min_delay_sec=float(rate_cfg.get("yahoo_finance_min_delay_sec", 1.0)),
                    coingecko_api_key=settings.coingecko_demo_api_key,
                    coingecko_min_delay_sec=float(rate_cfg.get("coingecko_min_delay_sec", 3.0)),
                )

            if source in ("all", "gdelt"):
                gdelt_start = datetime(start_d.year, start_d.month, start_d.day, 0, 0, 0, tzinfo=UTC)
                gdelt_end = datetime(end_d.year, end_d.month, end_d.day, 23, 59, 59, tzinfo=UTC)
                summary["steps"]["gdelt"] = ingest_gdelt_events(
                    conn,
                    client,
                    settings.cache_dir,
                    trusted_config=trusted_cfg,
                    categories_config=categories_cfg,
                    start_dt=gdelt_start,
                    end_dt=gdelt_end,
                    slice_days=int(gdelt_cfg.get("slice_days", 15)),
                    max_records=int(gdelt_cfg.get("max_records_per_slice", 100)),
                    min_delay_sec=float(rate_cfg.get("gdelt_min_delay_sec", 6.0)),
                )

            if source in ("all", "rss"):
                summary["steps"]["rss"] = ingest_rss_feeds(
                    conn,
                    client,
                    settings.cache_dir,
                    rss_config=load_rss_feeds(settings.config_dir),
                    trusted_config=trusted_cfg,
                    categories_config=categories_cfg,
                )

            if source in ("all", "fred"):
                summary["steps"]["fred"] = ingest_fred_macro(
                    conn,
                    client,
                    settings.cache_dir,
                    macro_config=macro_cfg,
                    api_key=settings.fred_api_key,
                    from_date=start_d,
                    to_date=end_d,
                    min_delay_sec=float(rate_cfg.get("fred_min_delay_sec", 1.0)),
                )

        if source in ("all", "movements", "coingecko", "yahoo_finance_gc_f"):
            summary["steps"]["movements"] = detect_movements(
                conn, pipeline_cfg, rebuild=rebuild_movements
            )

        if source in ("all", "linking", "movements", "gdelt", "fred", "rss"):
            summary["steps"]["linking"] = link_events_and_macro(
                conn, pipeline_cfg, categories_cfg, macro_cfg, rebuild=True
            )

        summary["steps"]["graph"] = build_and_save_graph(
            conn, settings.graph_path, macro_config=macro_cfg
        )

        if run_export:
            summary["steps"]["neo4j_export"] = export_neo4j(
                settings.neo4j_export_dir, graph_path=settings.graph_path
            )

    return summary
