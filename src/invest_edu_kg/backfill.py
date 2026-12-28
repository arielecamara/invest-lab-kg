"""Phase 7: Local 3-year batched, checkpointed backfill for prices, macro, and GDELT news."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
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
from invest_edu_kg.ingestion.base import CachedHttpClient, normalize_url, sha1_hex
from invest_edu_kg.ingestion.classify import classify_article
from invest_edu_kg.ingestion.fred import ingest_fred_macro
from invest_edu_kg.ingestion.gdelt import (
    GDELT_DOC_ENDPOINT,
    build_tier_domain_batches,
    iter_time_slices,
)
from invest_edu_kg.ingestion.linking import link_events_and_macro
from invest_edu_kg.ingestion.movements import detect_movements
from invest_edu_kg.ingestion.pipeline import seed_assets
from invest_edu_kg.ingestion.rss import ingest_rss_feeds
from invest_edu_kg.ingestion.yahoo_prices import (
    ingest_btc_yahoo_daily,
    ingest_xau_yahoo_multiyear,
)
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session
from invest_edu_kg.timeutil import format_gdelt_datetime, now_utc, parse_gdelt_seendate

# 3 full years (2023-12-28..2026-12-28) plus 48-day lookback buffer so 30d/37d baselines
# and 20d price features are populated from day 1.
DEFAULT_BACKFILL_START = date(2023, 11, 10)
DEFAULT_FRED_OBSERVATION_START = date(2023, 10, 1)
DEFAULT_GDELT_GAP_END = date(2025, 12, 23)
DEFAULT_CHECKPOINT_REL = Path("checkpoints/backfill_3y.json")
DEFAULT_GDELT_DELAY_SEC = 16.0
DEFAULT_GDELT_429_COOLDOWN_SEC = 65.0

# Combined topic clause for efficient multi-year GDELT DOC 2.0 backfill.
# All terms are >= 4 chars (GDELT DOC 2.0 rule); classify_article assigns all 6 categories.
COMBINED_BACKFILL_TOPIC_QUERY = '(gold OR bitcoin OR inflation OR "Federal Reserve")'


def load_backfill_checkpoint(path: Path) -> dict[str, Any]:
    """Load on-disk backfill checkpoint JSON, or return an empty template."""
    if not path.exists():
        return {"schema_version": "1", "updated_at_utc": None, "batches": {}}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {"schema_version": "1", "updated_at_utc": None, "batches": {}}
    raw.setdefault("schema_version", "1")
    raw.setdefault("batches", {})
    return raw


def save_backfill_checkpoint(path: Path, state: dict[str, Any]) -> None:
    """Atomically persist backfill checkpoint JSON to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at_utc"] = now_utc()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _is_rate_limit_error(err_text: str) -> bool:
    return "429" in err_text or "limit requests" in err_text.lower()


def backfill_gdelt_batched(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    checkpoint_path: Path,
    *,
    trusted_config: dict[str, Any],
    categories_config: dict[str, Any],
    start_date: date,
    end_date: date,
    slice_days: int = 30,
    max_records: int = 250,
    min_delay_sec: float = DEFAULT_GDELT_DELAY_SEC,
    rate_limit_cooldown_sec: float = 0.0,
    max_batches: int | None = None,
    prioritize_unattempted: bool = True,
    topic_query: str = COMBINED_BACKFILL_TOPIC_QUERY,
    max_consecutive_rate_limits: int = 4,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run a resumable, batched GDELT DOC 2.0 historical backfill.

    Splits [start_date, end_date] into contiguous slice_days windows across tier domain batches.
    Persists progress to checkpoint_path after EVERY single batch so interrupted runs resume
    cleanly without re-fetching completed ('done' or 'empty') slices while retrying 'failed' ones.
    When prioritize_unattempted is True, unattempted slices are processed before previously
    failed slices. When rate_limit_cooldown_sec > 0, an HTTP 429 triggers a single cooldown
    sleep and retry for that batch before recording it as failed.
    """
    start_dt = datetime(start_date.year, start_date.month, start_date.day, 0, 0, 0, tzinfo=UTC)
    end_dt = datetime(end_date.year, end_date.month, end_date.day, 23, 59, 59, tzinfo=UTC)
    slices = iter_time_slices(start_dt, end_dt, slice_days)
    tier_batches = build_tier_domain_batches(trusted_config)

    state = load_backfill_checkpoint(checkpoint_path)
    batches_state: dict[str, dict[str, Any]] = state.setdefault("batches", {})

    stats: dict[str, Any] = {
        "checkpoint_path": str(checkpoint_path),
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "slice_days": slice_days,
        "min_delay_sec": min_delay_sec,
        "rate_limit_cooldown_sec": rate_limit_cooldown_sec,
        "max_batches": max_batches,
        "batches_total": len(slices) * len(tier_batches),
        "batches_skipped_completed": 0,
        "batches_attempted": 0,
        "batches_done": 0,
        "batches_empty": 0,
        "batches_failed": 0,
        "batches_remaining_after_run": 0,
        "cooldown_retries": 0,
        "articles_fetched": 0,
        "articles_stored": 0,
        "articles_dropped_untrusted_or_unmatched": 0,
        "circuit_breaker_tripped": False,
        "circuit_breaker_reason": None,
        "stopped_by_max_batches": False,
        "errors": [],
    }

    pending_unattempted: list[tuple[datetime, datetime, str, str, str, str, str]] = []
    pending_failed: list[tuple[datetime, datetime, str, str, str, str, str]] = []

    for win_start, win_end in slices:
        start_s = format_gdelt_datetime(win_start)
        end_s = format_gdelt_datetime(win_end)
        for tier_tag, domain_clause in tier_batches:
            slice_key = f"backfill3y:{tier_tag}:{start_s}_{end_s}"
            prev = batches_state.get(slice_key)
            if prev and prev.get("status") in ("done", "empty"):
                stats["batches_skipped_completed"] += 1
                continue
            if repo.get_checkpoint_status(conn, "gdelt_backfill_3y", slice_key) == "done":
                batches_state[slice_key] = {
                    "slice_key": slice_key,
                    "tier_tag": tier_tag,
                    "start_date": win_start.date().isoformat(),
                    "end_date": win_end.date().isoformat(),
                    "status": "done",
                    "articles_fetched": 0,
                    "articles_stored": 0,
                    "error": None,
                    "updated_at_utc": now_utc(),
                }
                save_backfill_checkpoint(checkpoint_path, state)
                stats["batches_skipped_completed"] += 1
                continue

            item = (win_start, win_end, start_s, end_s, tier_tag, domain_clause, slice_key)
            if prev and prev.get("status") == "failed":
                pending_failed.append(item)
            else:
                pending_unattempted.append(item)

    if prioritize_unattempted:
        work_queue = pending_unattempted + pending_failed
    else:
        work_queue = sorted(
            pending_unattempted + pending_failed,
            key=lambda x: (x[2], x[4]),
        )

    consecutive_rate_limits = 0

    for win_start, win_end, start_s, end_s, tier_tag, domain_clause, slice_key in work_queue:
        if max_batches is not None and stats["batches_attempted"] >= max_batches:
            stats["stopped_by_max_batches"] = True
            break

        stats["batches_attempted"] += 1
        full_query = f"{topic_query} {domain_clause} sourcelang:eng".strip()
        cache_path = cache_dir / "gdelt_backfill_3y" / f"{tier_tag}_{start_s}_{end_s}.json"
        repo.set_checkpoint(
            conn, source="gdelt_backfill_3y", cursor_or_window_utc=slice_key, status="running"
        )
        conn.commit()

        params = {
            "query": full_query,
            "mode": "artlist",
            "maxrecords": str(max_records),
            "format": "json",
            "startdatetime": start_s,
            "enddatetime": end_s,
            "sort": "DateDesc",
        }

        fetched = 0
        stored = 0
        dropped = 0
        try:
            try:
                resp = client.get_cached(
                    source_key="gdelt",
                    url=GDELT_DOC_ENDPOINT,
                    params=params,
                    cache_path=cache_path,
                    min_delay_sec=min_delay_sec,
                )
            except Exception as first_exc:
                if rate_limit_cooldown_sec > 0 and _is_rate_limit_error(str(first_exc)):
                    stats["cooldown_retries"] += 1
                    sleep_fn(rate_limit_cooldown_sec)
                    resp = client.get_cached(
                        source_key="gdelt",
                        url=GDELT_DOC_ENDPOINT,
                        params=params,
                        cache_path=cache_path,
                        min_delay_sec=min_delay_sec,
                    )
                else:
                    raise

            body_stripped = resp.body.strip()
            if not body_stripped:
                articles: list[dict[str, Any]] = []
            elif body_stripped.startswith("{"):
                payload = json.loads(body_stripped)
                articles = payload.get("articles") or []
            else:
                raise ValueError(f"GDELT non-JSON response: {body_stripped[:160]}")

            fetched = len(articles)
            stats["articles_fetched"] += fetched
            ingested_at = now_utc()

            for art in articles:
                url = (art.get("url") or "").strip()
                title = (art.get("title") or "").strip()
                domain = (art.get("domain") or "").strip()
                seendate = (art.get("seendate") or "").strip()
                if not url or not title or not seendate:
                    dropped += 1
                    continue

                result = classify_article(
                    title=title,
                    url=url,
                    domain=domain,
                    trusted_config=trusted_config,
                    categories_config=categories_config,
                )
                if result is None:
                    dropped += 1
                    continue

                try:
                    published_utc = parse_gdelt_seendate(seendate)
                except ValueError:
                    dropped += 1
                    continue

                norm_url = normalize_url(url)
                url_hash = sha1_hex(norm_url)[:16]
                article_id = f"na_{url_hash}"
                source_id = f"src_gdelt_{url_hash}"

                repo.upsert_source(
                    conn,
                    source_id=source_id,
                    source_type="news_article",
                    publisher=result.matched_domain,
                    trust_tier=result.trust_tier,
                    title=title,
                    url=url,
                    published_at_utc=published_utc,
                    retrieved_at_utc=resp.retrieved_at_utc,
                    licence_note="GDELT DOC 2.0 metadata index; article text belongs to publisher.",
                )
                repo.upsert_news_article(
                    conn,
                    article_id=article_id,
                    title=title,
                    primary_category=result.primary_category,
                    categories=result.categories,
                    published_at_utc=published_utc,
                    url=url,
                    language=(art.get("language") or "English").strip(),
                    source_country=(art.get("sourcecountry") or "").strip() or None,
                    classifier="gdelt_backfill_3y+trusted_sources+multi_keywords_v1",
                    classifier_terms=result.matched_terms,
                    terms_by_category=result.terms_by_category,
                    ingested_at_utc=ingested_at,
                )
                repo.link_article_source(conn, article_id, source_id)
                stored += 1

            stats["articles_stored"] += stored
            stats["articles_dropped_untrusted_or_unmatched"] += dropped
            batch_status = "done" if fetched > 0 else "empty"
            if batch_status == "done":
                stats["batches_done"] += 1
            else:
                stats["batches_empty"] += 1

            repo.set_checkpoint(
                conn, source="gdelt_backfill_3y", cursor_or_window_utc=slice_key, status="done"
            )
            conn.commit()

            batches_state[slice_key] = {
                "slice_key": slice_key,
                "tier_tag": tier_tag,
                "start_date": win_start.date().isoformat(),
                "end_date": win_end.date().isoformat(),
                "status": batch_status,
                "articles_fetched": fetched,
                "articles_stored": stored,
                "error": None,
                "updated_at_utc": now_utc(),
            }
            consecutive_rate_limits = 0
            state["circuit_breaker"] = None
            save_backfill_checkpoint(checkpoint_path, state)

        except Exception as exc:
            err_text = str(exc)[:300]
            stats["batches_failed"] += 1
            stats["errors"].append({"slice_key": slice_key, "error": err_text})
            repo.set_checkpoint(
                conn,
                source="gdelt_backfill_3y",
                cursor_or_window_utc=slice_key,
                status="failed",
                error_note=err_text,
            )
            conn.commit()
            batches_state[slice_key] = {
                "slice_key": slice_key,
                "tier_tag": tier_tag,
                "start_date": win_start.date().isoformat(),
                "end_date": win_end.date().isoformat(),
                "status": "failed",
                "articles_fetched": fetched,
                "articles_stored": stored,
                "error": err_text,
                "updated_at_utc": now_utc(),
            }
            if _is_rate_limit_error(err_text):
                consecutive_rate_limits += 1
            else:
                consecutive_rate_limits = 0

            stop_early = False
            if max_consecutive_rate_limits > 0 and consecutive_rate_limits >= max_consecutive_rate_limits:
                reason = (
                    f"Stopped GDELT backfill after {consecutive_rate_limits} consecutive "
                    f"rate-limit (HTTP 429) responses; checkpoint saved for resume."
                )
                stats["circuit_breaker_tripped"] = True
                stats["circuit_breaker_reason"] = reason
                state["circuit_breaker"] = {
                    "tripped": True,
                    "consecutive_rate_limits": consecutive_rate_limits,
                    "reason": reason,
                    "tripped_at_utc": now_utc(),
                }
                stop_early = True

            save_backfill_checkpoint(checkpoint_path, state)
            if stop_early:
                break

    completed_total = sum(
        1 for b in batches_state.values() if isinstance(b, dict) and b.get("status") in ("done", "empty")
    )
    stats["batches_remaining_after_run"] = max(0, stats["batches_total"] - completed_total)
    return stats


def run_backfill_3y(
    settings: Settings,
    *,
    start_date: date = DEFAULT_BACKFILL_START,
    end_date: date | None = None,
    gdelt_gap_end: date = DEFAULT_GDELT_GAP_END,
    fred_obs_start: date = DEFAULT_FRED_OBSERVATION_START,
    slice_days: int = 30,
    min_delay_sec: float = DEFAULT_GDELT_DELAY_SEC,
    rate_limit_cooldown_sec: float = DEFAULT_GDELT_429_COOLDOWN_SEC,
    max_batches: int | None = None,
    max_consecutive_rate_limits: int = 4,
    gdelt_only: bool = False,
    include_rss: bool = True,
    rebuild_graph: bool = True,
    export_neo4j_files: bool = True,
    checkpoint_path: Path | None = None,
) -> dict[str, Any]:
    """Execute the full Phase 7 3-year backfill, movement rebuild, temporal linking, and KG v1.2 export."""
    settings.ensure_data_dirs()
    init_db(settings.sqlite_path)

    pipeline_cfg = load_pipeline_config(settings.config_dir)
    trusted_cfg = load_trusted_sources(settings.config_dir)
    categories_cfg = load_event_categories(settings.config_dir)
    macro_cfg = load_macro_series(settings.config_dir)
    rate_cfg = pipeline_cfg.get("rate_limits") or {}

    end_d = end_date or datetime.now(UTC).date()
    ck_path = checkpoint_path or (settings.data_dir / DEFAULT_CHECKPOINT_REL)

    summary: dict[str, Any] = {
        "start_date": start_date.isoformat(),
        "end_date": end_d.isoformat(),
        "gdelt_gap_end": gdelt_gap_end.isoformat(),
        "fred_observation_start": fred_obs_start.isoformat(),
        "checkpoint_path": str(ck_path),
        "gdelt_only": gdelt_only,
        "steps": {},
    }

    with session(settings.sqlite_path) as conn:
        seed_assets(conn, pipeline_cfg)
        conn.commit()

        if not gdelt_only:
            with CachedHttpClient(
                connect_timeout=float(rate_cfg.get("connect_timeout_sec", 10.0)),
                read_timeout=float(rate_cfg.get("read_timeout_sec", 30.0)),
                max_retries=min(int(rate_cfg.get("max_retries", 5)), 2),
                backoff_base_sec=float(rate_cfg.get("backoff_base_sec", 2.0)),
            ) as client:
                summary["steps"]["xau_yahoo_multiyear"] = ingest_xau_yahoo_multiyear(
                    conn,
                    client,
                    settings.cache_dir,
                    from_date=start_date,
                    to_date=end_d,
                    min_delay_sec=float(rate_cfg.get("yahoo_finance_min_delay_sec", 1.5)),
                )

                summary["steps"]["btc_yahoo_multiyear"] = ingest_btc_yahoo_daily(
                    conn,
                    client,
                    settings.cache_dir,
                    from_date=start_date,
                    to_date=end_d,
                    min_delay_sec=float(rate_cfg.get("yahoo_finance_min_delay_sec", 1.5)),
                    preserve_coingecko=True,
                )

                if settings.fred_api_key:
                    summary["steps"]["fred"] = ingest_fred_macro(
                        conn,
                        client,
                        settings.cache_dir,
                        api_key=settings.fred_api_key,
                        macro_config=macro_cfg,
                        from_date=fred_obs_start,
                        to_date=end_d,
                        min_delay_sec=float(rate_cfg.get("fred_min_delay_sec", 1.0)),
                    )
                else:
                    summary["steps"]["fred"] = {
                        "status": "skipped_no_key",
                        "macro_skipped_no_key": True,
                    }

                if include_rss:
                    summary["steps"]["rss"] = ingest_rss_feeds(
                        conn,
                        client,
                        settings.cache_dir,
                        rss_config=load_rss_feeds(settings.config_dir),
                        trusted_config=trusted_cfg,
                        categories_config=categories_cfg,
                    )

        if start_date <= gdelt_gap_end:
            # Use max_retries=1 when rate_limit_cooldown_sec > 0 so GDELT 429s wait for
            # the polite cooldown rather than triggering an immediate 2s retry burst.
            gdelt_retries = 1 if rate_limit_cooldown_sec > 0 else min(int(rate_cfg.get("max_retries", 5)), 2)
            with CachedHttpClient(
                connect_timeout=float(rate_cfg.get("connect_timeout_sec", 10.0)),
                read_timeout=float(rate_cfg.get("read_timeout_sec", 30.0)),
                max_retries=gdelt_retries,
                backoff_base_sec=float(rate_cfg.get("backoff_base_sec", 2.0)),
            ) as gdelt_client:
                summary["steps"]["gdelt_backfill_3y"] = backfill_gdelt_batched(
                    conn,
                    gdelt_client,
                    settings.cache_dir,
                    ck_path,
                    trusted_config=trusted_cfg,
                    categories_config=categories_cfg,
                    start_date=start_date,
                    end_date=gdelt_gap_end,
                    slice_days=slice_days,
                    max_records=250,
                    min_delay_sec=min_delay_sec,
                    rate_limit_cooldown_sec=rate_limit_cooldown_sec,
                    max_batches=max_batches,
                    max_consecutive_rate_limits=max_consecutive_rate_limits,
                )

        if rebuild_graph:
            summary["steps"]["movements"] = detect_movements(conn, pipeline_cfg, rebuild=True)
            summary["steps"]["linking"] = link_events_and_macro(
                conn, pipeline_cfg, categories_cfg, macro_cfg, rebuild=True
            )
            summary["steps"]["graph"] = build_and_save_graph(
                conn, settings.graph_path, macro_config=macro_cfg
            )

    if rebuild_graph and export_neo4j_files:
        summary["steps"]["neo4j_export"] = export_neo4j(
            settings.neo4j_export_dir, graph_path=settings.graph_path
        )

    return summary
