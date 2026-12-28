"""GDELT DOC 2.0 API batched ingestion filtered by trusted_sources.yaml (Decision 6: NewsArticle)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.ingestion.base import CachedHttpClient, normalize_url, sha1_hex
from invest_edu_kg.ingestion.classify import classify_article
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.timeutil import format_gdelt_datetime, now_utc, parse_gdelt_seendate

GDELT_DOC_ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"


def iter_time_slices(
    start_dt: datetime, end_dt: datetime, slice_days: int
) -> list[tuple[datetime, datetime]]:
    """Split [start_dt, end_dt] into contiguous non-overlapping UTC windows."""
    slices: list[tuple[datetime, datetime]] = []
    cur = start_dt
    step = timedelta(days=max(1, slice_days))
    while cur < end_dt:
        nxt = min(cur + step - timedelta(seconds=1), end_dt)
        slices.append((cur, nxt))
        cur = nxt + timedelta(seconds=1)
    return slices


def build_tier_domain_batches(
    trusted_config: dict[str, Any], *, max_domains_per_batch: int = 6
) -> list[tuple[str, str]]:
    """Build two compact GDELT domainis OR clauses covering Tiers 1, 2, and 3 (< 220 chars each)."""
    tiers = trusted_config.get("tiers", {})
    t1 = [d.strip().lower() for d in (tiers.get(1) or tiers.get("1") or {}).get("domains", []) if d.strip()]
    t2 = [d.strip().lower() for d in (tiers.get(2) or tiers.get("2") or {}).get("domains", []) if d.strip()]
    t3 = [d.strip().lower() for d in (tiers.get(3) or tiers.get("3") or {}).get("domains", []) if d.strip()]

    batches: list[tuple[str, str]] = []
    g_wires = t2[:5]
    if g_wires:
        batches.append(("tier2_wires", "(" + " OR ".join(f"domainis:{d}" for d in g_wires) + ")"))
    g_reg_spec = t1[:3] + t3[:3]
    if g_reg_spec:
        batches.append(("tier1_3_reg_spec", "(" + " OR ".join(f"domainis:{d}" for d in g_reg_spec) + ")"))
    return batches


def ingest_gdelt_events(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    trusted_config: dict[str, Any],
    categories_config: dict[str, Any],
    start_dt: datetime,
    end_dt: datetime,
    slice_days: int = 370,
    max_records: int = 250,
    min_delay_sec: float = 7.0,
) -> dict[str, Any]:
    """Ingest GDELT DOC 2.0 articles per category, tier batch, and resumable time slice."""
    slices = iter_time_slices(start_dt, end_dt, slice_days)
    categories = categories_config.get("categories", {})
    tier_batches = build_tier_domain_batches(trusted_config)

    stats: dict[str, Any] = {
        "slices_total": len(slices) * len(categories) * len(tier_batches),
        "slices_done": 0,
        "slices_cached_done": 0,
        "slices_failed": 0,
        "articles_fetched": 0,
        "articles_stored": 0,
        "articles_dropped_untrusted_or_unmatched": 0,
        "errors": [],
    }

    for cat_key, spec in categories.items():
        base_query = spec["gdelt_query"]
        for tier_tag, domain_clause in tier_batches:
            full_query = f"{base_query} {domain_clause} sourcelang:eng".strip()

            for win_start, win_end in slices:
                start_s = format_gdelt_datetime(win_start)
                end_s = format_gdelt_datetime(win_end)
                window_key = f"{cat_key}:{tier_tag}:{start_s}_{end_s}"

                if repo.get_checkpoint_status(conn, "gdelt", window_key) == "done":
                    stats["slices_cached_done"] += 1
                    continue

                repo.set_checkpoint(
                    conn, source="gdelt", cursor_or_window_utc=window_key, status="running"
                )
                conn.commit()

                cache_path = cache_dir / "gdelt" / cat_key / f"{tier_tag}_{start_s}_{end_s}.json"
                try:
                    resp = client.get_cached(
                        source_key="gdelt",
                        url=GDELT_DOC_ENDPOINT,
                        params={
                            "query": full_query,
                            "mode": "artlist",
                            "maxrecords": str(max_records),
                            "format": "json",
                            "startdatetime": start_s,
                            "enddatetime": end_s,
                            "sort": "DateDesc",
                        },
                        cache_path=cache_path,
                        min_delay_sec=min_delay_sec,
                    )
                    body_stripped = resp.body.strip()
                    if not body_stripped:
                        articles: list[dict[str, Any]] = []
                    elif body_stripped.startswith("{"):
                        payload = json.loads(body_stripped)
                        articles = payload.get("articles") or []
                    else:
                        raise ValueError(f"GDELT non-JSON response: {body_stripped[:160]}")

                    stats["articles_fetched"] += len(articles)
                    ingested_at = now_utc()

                    for art in articles:
                        url = (art.get("url") or "").strip()
                        title = (art.get("title") or "").strip()
                        domain = (art.get("domain") or "").strip()
                        seendate = (art.get("seendate") or "").strip()
                        if not url or not title or not seendate:
                            stats["articles_dropped_untrusted_or_unmatched"] += 1
                            continue

                        result = classify_article(
                            title=title,
                            url=url,
                            domain=domain,
                            trusted_config=trusted_config,
                            categories_config=categories_config,
                            preferred_category=cat_key,
                        )
                        if result is None:
                            stats["articles_dropped_untrusted_or_unmatched"] += 1
                            continue

                        try:
                            published_utc = parse_gdelt_seendate(seendate)
                        except Exception:
                            stats["articles_dropped_untrusted_or_unmatched"] += 1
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
                            classifier="gdelt_query+trusted_sources+multi_keywords_v2",
                            classifier_terms=result.matched_terms,
                            terms_by_category=result.terms_by_category,
                            ingested_at_utc=ingested_at,
                        )
                        repo.link_article_source(conn, article_id, source_id)
                        stats["articles_stored"] += 1

                    repo.set_checkpoint(
                        conn, source="gdelt", cursor_or_window_utc=window_key, status="done"
                    )
                    conn.commit()
                    stats["slices_done"] += 1
                except Exception as exc:
                    repo.set_checkpoint(
                        conn,
                        source="gdelt",
                        cursor_or_window_utc=window_key,
                        status="failed",
                        error_note=str(exc)[:500],
                    )
                    conn.commit()
                    stats["slices_failed"] += 1
                    stats["errors"].append(f"{window_key}: {exc}")

    return stats
