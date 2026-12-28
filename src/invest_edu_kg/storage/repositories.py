"""Typed idempotent upsert and query helpers per SQLite table (Decision 6)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable

from invest_edu_kg.timeutil import now_utc


def upsert_asset(
    conn: sqlite3.Connection,
    *,
    asset_id: str,
    name: str,
    asset_class: str,
    quote_currency: str,
    price_source: str,
    description: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source, description)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(asset_id) DO UPDATE SET
            name = excluded.name,
            asset_class = excluded.asset_class,
            quote_currency = excluded.quote_currency,
            price_source = excluded.price_source,
            description = excluded.description
        """,
        (asset_id, name, asset_class, quote_currency, price_source, description),
    )


def upsert_source(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    source_type: str,
    publisher: str | None,
    url: str,
    retrieved_at_utc: str,
    trust_tier: int | None = None,
    title: str | None = None,
    published_at_utc: str | None = None,
    licence_note: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO sources (
            source_id, source_type, publisher, trust_tier, title, url,
            published_at_utc, retrieved_at_utc, licence_note
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_id) DO UPDATE SET
            source_type = excluded.source_type,
            publisher = excluded.publisher,
            trust_tier = excluded.trust_tier,
            title = COALESCE(excluded.title, sources.title),
            url = excluded.url,
            published_at_utc = COALESCE(excluded.published_at_utc, sources.published_at_utc),
            retrieved_at_utc = excluded.retrieved_at_utc,
            licence_note = COALESCE(excluded.licence_note, sources.licence_note)
        """,
        (
            source_id,
            source_type,
            publisher,
            trust_tier,
            title,
            url,
            published_at_utc,
            retrieved_at_utc,
            licence_note,
        ),
    )


def upsert_prices(conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]) -> int:
    count = 0
    for r in rows:
        conn.execute(
            """
            INSERT INTO prices (
                asset_id, observed_at_utc, granularity, price, currency,
                source_id, source_native_ts, ingested_at_utc
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(asset_id, granularity, observed_at_utc) DO UPDATE SET
                price = excluded.price,
                currency = excluded.currency,
                source_id = excluded.source_id,
                source_native_ts = excluded.source_native_ts,
                ingested_at_utc = excluded.ingested_at_utc
            """,
            (
                r["asset_id"],
                r["observed_at_utc"],
                r.get("granularity", "1d"),
                float(r["price"]),
                r.get("currency", "USD"),
                r["source_id"],
                r.get("source_native_ts"),
                r.get("ingested_at_utc") or now_utc(),
            ),
        )
        count += 1
    return count


def upsert_news_article(
    conn: sqlite3.Connection,
    *,
    article_id: str,
    title: str,
    primary_category: str,
    categories: list[str],
    published_at_utc: str,
    url: str,
    classifier: str,
    classifier_terms: list[str] | None = None,
    terms_by_category: dict[str, list[str]] | None = None,
    occurred_at_utc: str | None = None,
    language: str | None = None,
    source_country: str | None = None,
    ingested_at_utc: str | None = None,
) -> None:
    terms_json = json.dumps(classifier_terms or [], ensure_ascii=True)
    conn.execute(
        """
        INSERT INTO news_articles (
            article_id, title, primary_category, published_at_utc, occurred_at_utc,
            language, source_country, url, classifier, classifier_terms, ingested_at_utc
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(article_id) DO UPDATE SET
            title = excluded.title,
            primary_category = excluded.primary_category,
            published_at_utc = excluded.published_at_utc,
            occurred_at_utc = COALESCE(excluded.occurred_at_utc, news_articles.occurred_at_utc),
            language = COALESCE(excluded.language, news_articles.language),
            source_country = COALESCE(excluded.source_country, news_articles.source_country),
            url = excluded.url,
            classifier = excluded.classifier,
            classifier_terms = excluded.classifier_terms,
            ingested_at_utc = excluded.ingested_at_utc
        """,
        (
            article_id,
            title,
            primary_category,
            published_at_utc,
            occurred_at_utc,
            language,
            source_country,
            url,
            classifier,
            terms_json,
            ingested_at_utc or now_utc(),
        ),
    )
    tmap = terms_by_category or {}
    for cat in categories:
        cat_terms_json = json.dumps(tmap.get(cat, []), ensure_ascii=True)
        conn.execute(
            """
            INSERT INTO article_categories (article_id, category, matched_terms)
            VALUES (?, ?, ?)
            ON CONFLICT(article_id, category) DO UPDATE SET
                matched_terms = excluded.matched_terms
            """,
            (article_id, cat, cat_terms_json),
        )


def link_article_source(conn: sqlite3.Connection, article_id: str, source_id: str) -> None:
    conn.execute(
        """
        INSERT INTO article_sources (article_id, source_id)
        VALUES (?, ?)
        ON CONFLICT(article_id, source_id) DO NOTHING
        """,
        (article_id, source_id),
    )


def upsert_price_movement(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO price_movements (
            movement_id, asset_id, window_start_utc, window_end_utc,
            start_price, end_price, return_pct, direction,
            threshold_pct, detection_rule, detected_at_utc
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(asset_id, window_start_utc, window_end_utc, detection_rule) DO UPDATE SET
            start_price = excluded.start_price,
            end_price = excluded.end_price,
            return_pct = excluded.return_pct,
            direction = excluded.direction,
            threshold_pct = excluded.threshold_pct,
            detected_at_utc = excluded.detected_at_utc
        """,
        (
            row["movement_id"],
            row["asset_id"],
            row["window_start_utc"],
            row["window_end_utc"],
            float(row["start_price"]),
            float(row["end_price"]),
            float(row["return_pct"]),
            row["direction"],
            float(row["threshold_pct"]),
            row["detection_rule"],
            row.get("detected_at_utc") or now_utc(),
        ),
    )


def upsert_article_movement_link(
    conn: sqlite3.Connection,
    *,
    article_id: str,
    movement_id: str,
    lag_hours: float,
    in_window: int,
    category_match: int,
    link_rule: str,
) -> None:
    conn.execute(
        """
        INSERT INTO article_movement_links (
            article_id, movement_id, lag_hours, in_window, category_match, link_rule
        )
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(article_id, movement_id) DO UPDATE SET
            lag_hours = excluded.lag_hours,
            in_window = excluded.in_window,
            category_match = excluded.category_match,
            link_rule = excluded.link_rule
        """,
        (article_id, movement_id, float(lag_hours), int(in_window), int(category_match), link_rule),
    )


def upsert_macro_observation(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO macro_observations (
            macro_id, series_id, name, observation_date, realtime_start, realtime_end,
            observed_at_utc, released_at_utc, release_estimated, value, unit,
            previous_value, change_value, source_id, ingested_at_utc
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(series_id, observation_date, realtime_start) DO UPDATE SET
            name = excluded.name,
            realtime_end = excluded.realtime_end,
            observed_at_utc = excluded.observed_at_utc,
            released_at_utc = excluded.released_at_utc,
            release_estimated = excluded.release_estimated,
            value = excluded.value,
            unit = excluded.unit,
            previous_value = excluded.previous_value,
            change_value = excluded.change_value,
            source_id = excluded.source_id,
            ingested_at_utc = excluded.ingested_at_utc
        """,
        (
            row["macro_id"],
            row["series_id"],
            row["name"],
            row["observation_date"],
            row["realtime_start"],
            row["realtime_end"],
            row["observed_at_utc"],
            row["released_at_utc"],
            int(row.get("release_estimated", 0)),
            row.get("value"),
            row.get("unit"),
            row.get("previous_value"),
            row.get("change_value"),
            row["source_id"],
            row.get("ingested_at_utc") or now_utc(),
        ),
    )


def upsert_macro_movement_link(
    conn: sqlite3.Connection,
    *,
    macro_id: str,
    movement_id: str,
    lag_hours: float,
    link_rule: str,
) -> None:
    conn.execute(
        """
        INSERT INTO macro_movement_links (macro_id, movement_id, lag_hours, link_rule)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(macro_id, movement_id) DO UPDATE SET
            lag_hours = excluded.lag_hours,
            link_rule = excluded.link_rule
        """,
        (macro_id, movement_id, float(lag_hours), link_rule),
    )


def get_checkpoint_status(
    conn: sqlite3.Connection, source: str, cursor_or_window_utc: str
) -> str | None:
    row = conn.execute(
        """
        SELECT status FROM ingestion_checkpoints
        WHERE source = ? AND cursor_or_window_utc = ?
        """,
        (source, cursor_or_window_utc),
    ).fetchone()
    return str(row["status"]) if row else None


def set_checkpoint(
    conn: sqlite3.Connection,
    *,
    source: str,
    cursor_or_window_utc: str,
    status: str,
    error_note: str | None = None,
    updated_at_utc: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO ingestion_checkpoints (
            source, cursor_or_window_utc, status, updated_at_utc, error_note
        )
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(source, cursor_or_window_utc) DO UPDATE SET
            status = excluded.status,
            updated_at_utc = excluded.updated_at_utc,
            error_note = excluded.error_note
        """,
        (source, cursor_or_window_utc, status, updated_at_utc or now_utc(), error_note),
    )
