"""Strict read-only SQLite repository for market prices, movements, news, and macro data.

CRITICAL CONCURRENCY SAFETY:
  Always opens invest_edu.db with SQLite URI mode=ro and PRAGMA query_only=ON
  so concurrent ingestion/backfill writers (WAL mode) are never blocked or mutated.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def connect_readonly(db_path: Path, timeout: float = 10.0) -> sqlite3.Connection:
    """Open an existing SQLite database in strict read-only URI mode."""
    resolved = db_path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Market SQLite database not found: {resolved}")
    uri = f"file:{resolved.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)};")
    return conn


@contextmanager
def readonly_session(db_path: Path, timeout: float = 10.0) -> Iterator[sqlite3.Connection]:
    conn = connect_readonly(db_path, timeout=timeout)
    try:
        yield conn
    finally:
        conn.close()


class ReadOnlyMarketRepository:
    """Read-only queries over invest_edu.db and kg.json."""

    def __init__(self, db_path: Path, graph_path: Path | None = None) -> None:
        self.db_path = db_path.resolve()
        self.graph_path = graph_path.resolve() if graph_path else None

    def db_health(self) -> dict[str, Any]:
        if not self.db_path.exists():
            return {"db_ready": False, "counts": {}}
        try:
            with readonly_session(self.db_path) as conn:
                counts: dict[str, int] = {}
                for tbl in (
                    "assets",
                    "prices",
                    "price_movements",
                    "news_articles",
                    "article_categories",
                    "article_movement_links",
                    "macro_observations",
                    "macro_movement_links",
                    "sources",
                ):
                    row = conn.execute(f'SELECT COUNT(*) AS c FROM "{tbl}"').fetchone()
                    counts[tbl] = int(row["c"]) if row else 0
                return {"db_ready": True, "counts": counts}
        except sqlite3.Error:
            return {"db_ready": False, "counts": {}}

    def graph_health(self) -> dict[str, Any]:
        if not self.graph_path or not self.graph_path.exists():
            return {"graph_ready": False, "node_count": 0, "edge_count": 0}
        try:
            with self.graph_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            nodes = data.get("nodes") or []
            links = data.get("links") or data.get("edges") or []
            return {
                "graph_ready": True,
                "node_count": len(nodes),
                "edge_count": len(links),
            }
        except (OSError, json.JSONDecodeError):
            return {"graph_ready": False, "node_count": 0, "edge_count": 0}

    def list_assets(self) -> list[dict[str, Any]]:
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT a.asset_id, a.name, a.asset_class, a.quote_currency, a.price_source, a.description,
                       COUNT(p.price_id) AS n_prices,
                       MIN(p.observed_at_utc) AS first_utc,
                       MAX(p.observed_at_utc) AS last_utc
                FROM assets a
                LEFT JOIN prices p ON p.asset_id = a.asset_id AND p.granularity = '1d'
                GROUP BY a.asset_id
                ORDER BY a.asset_id ASC
                """
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                aid = str(r["asset_id"])
                latest = conn.execute(
                    """
                    SELECT price, observed_at_utc
                    FROM prices
                    WHERE asset_id = ? AND granularity = '1d'
                    ORDER BY observed_at_utc DESC
                    LIMIT 1
                    """,
                    (aid,),
                ).fetchone()
                mv_cnt = conn.execute(
                    "SELECT COUNT(*) AS c FROM price_movements WHERE asset_id = ?",
                    (aid,),
                ).fetchone()
                out.append(
                    {
                        "asset_id": aid,
                        "name": str(r["name"]),
                        "asset_class": str(r["asset_class"]),
                        "quote_currency": str(r["quote_currency"]),
                        "price_source": str(r["price_source"]),
                        "description": r["description"],
                        "latest_price": float(latest["price"]) if latest else None,
                        "latest_price_at_utc": str(latest["observed_at_utc"]) if latest else None,
                        "n_movements": int(mv_cnt["c"]) if mv_cnt else 0,
                        "coverage": {
                            "first_utc": r["first_utc"],
                            "last_utc": r["last_utc"],
                            "n_prices": int(r["n_prices"]),
                        },
                    }
                )
            return out

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        aid = asset_id.strip().upper()
        for item in self.list_assets():
            if item["asset_id"] == aid:
                return item
        return None

    def get_prices(
        self,
        asset_id: str,
        *,
        from_utc: str | None = None,
        to_utc: str | None = None,
        granularity: str = "1d",
    ) -> list[dict[str, Any]]:
        aid = asset_id.strip().upper()
        clauses = ["asset_id = ?", "granularity = ?"]
        params: list[Any] = [aid, granularity]
        if from_utc:
            clauses.append("observed_at_utc >= ?")
            params.append(from_utc)
        if to_utc:
            clauses.append("observed_at_utc <= ?")
            params.append(to_utc)
        sql = f"""
            SELECT observed_at_utc, price, currency, source_id
            FROM prices
            WHERE {' AND '.join(clauses)}
            ORDER BY observed_at_utc ASC
        """
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
            return [
                {
                    "observed_at_utc": str(r["observed_at_utc"]),
                    "price": float(r["price"]),
                    "currency": str(r["currency"]),
                    "source_id": str(r["source_id"]),
                }
                for r in rows
            ]

    def get_latest_price(self, asset_id: str, granularity: str = "1d") -> dict[str, Any] | None:
        aid = asset_id.strip().upper()
        with readonly_session(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT observed_at_utc, price, currency, source_id
                FROM prices
                WHERE asset_id = ? AND granularity = ?
                ORDER BY observed_at_utc DESC
                LIMIT 1
                """,
                (aid, granularity),
            ).fetchone()
            if not row:
                return None
            return {
                "observed_at_utc": str(row["observed_at_utc"]),
                "price": float(row["price"]),
                "currency": str(row["currency"]),
                "source_id": str(row["source_id"]),
            }

    def get_price_on_or_before(
        self, asset_id: str, at_utc: str, granularity: str = "1d"
    ) -> dict[str, Any] | None:
        aid = asset_id.strip().upper()
        with readonly_session(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT observed_at_utc, price, currency, source_id
                FROM prices
                WHERE asset_id = ? AND granularity = ? AND observed_at_utc <= ?
                ORDER BY observed_at_utc DESC
                LIMIT 1
                """,
                (aid, granularity, at_utc),
            ).fetchone()
            if not row:
                return None
            return {
                "observed_at_utc": str(row["observed_at_utc"]),
                "price": float(row["price"]),
                "currency": str(row["currency"]),
                "source_id": str(row["source_id"]),
            }

    def list_movements(
        self,
        *,
        asset_id: str | None = None,
        from_utc: str | None = None,
        to_utc: str | None = None,
        direction: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = ["1 = 1"]
        params: list[Any] = []
        if asset_id:
            clauses.append("pm.asset_id = ?")
            params.append(asset_id.strip().upper())
        if from_utc:
            clauses.append("pm.window_end_utc >= ?")
            params.append(from_utc)
        if to_utc:
            clauses.append("pm.window_end_utc <= ?")
            params.append(to_utc)
        if direction in ("up", "down"):
            clauses.append("pm.direction = ?")
            params.append(direction)

        sql = f"""
            SELECT pm.movement_id, pm.asset_id, a.name AS asset_name,
                   pm.window_start_utc, pm.window_end_utc,
                   pm.start_price, pm.end_price, pm.return_pct,
                   pm.direction, pm.threshold_pct, pm.detection_rule,
                   (SELECT COUNT(*) FROM article_movement_links aml
                    JOIN news_articles na ON na.article_id = aml.article_id
                    WHERE aml.movement_id = pm.movement_id
                      AND na.published_at_utc <= pm.window_end_utc) AS linked_articles_count,
                   (SELECT COUNT(*) FROM macro_movement_links mml
                    JOIN macro_observations mo ON mo.macro_id = mml.macro_id
                    WHERE mml.movement_id = pm.movement_id
                      AND mo.released_at_utc <= pm.window_end_utc) AS linked_macros_count
            FROM price_movements pm
            JOIN assets a ON a.asset_id = pm.asset_id
            WHERE {' AND '.join(clauses)}
            ORDER BY pm.window_end_utc DESC
        """
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
            return [
                {
                    "movement_id": str(r["movement_id"]),
                    "asset_id": str(r["asset_id"]),
                    "asset_name": str(r["asset_name"]),
                    "window_start_utc": str(r["window_start_utc"]),
                    "window_end_utc": str(r["window_end_utc"]),
                    "start_price": float(r["start_price"]),
                    "end_price": float(r["end_price"]),
                    "return_pct": float(r["return_pct"]),
                    "direction": str(r["direction"]),
                    "threshold_pct": float(r["threshold_pct"]),
                    "detection_rule": str(r["detection_rule"]),
                    "linked_articles_count": int(r["linked_articles_count"]),
                    "linked_macros_count": int(r["linked_macros_count"]),
                }
                for r in rows
            ]

    def get_movement(self, movement_id: str) -> dict[str, Any] | None:
        with readonly_session(self.db_path) as conn:
            r = conn.execute(
                """
                SELECT pm.movement_id, pm.asset_id, a.name AS asset_name,
                       pm.window_start_utc, pm.window_end_utc,
                       pm.start_price, pm.end_price, pm.return_pct,
                       pm.direction, pm.threshold_pct, pm.detection_rule
                FROM price_movements pm
                JOIN assets a ON a.asset_id = pm.asset_id
                WHERE pm.movement_id = ?
                """,
                (movement_id,),
            ).fetchone()
            if not r:
                return None
            return {
                "movement_id": str(r["movement_id"]),
                "asset_id": str(r["asset_id"]),
                "asset_name": str(r["asset_name"]),
                "window_start_utc": str(r["window_start_utc"]),
                "window_end_utc": str(r["window_end_utc"]),
                "start_price": float(r["start_price"]),
                "end_price": float(r["end_price"]),
                "return_pct": float(r["return_pct"]),
                "direction": str(r["direction"]),
                "threshold_pct": float(r["threshold_pct"]),
                "detection_rule": str(r["detection_rule"]),
            }

    def resolve_movement_at(self, asset_id: str, at_utc: str) -> dict[str, Any] | None:
        aid = asset_id.strip().upper()
        with readonly_session(self.db_path) as conn:
            # First try movement whose window contains at_utc
            r = conn.execute(
                """
                SELECT movement_id FROM price_movements
                WHERE asset_id = ? AND window_start_utc <= ? AND window_end_utc >= ?
                ORDER BY window_end_utc DESC
                LIMIT 1
                """,
                (aid, at_utc, at_utc),
            ).fetchone()
            if not r:
                # Fallback: nearest movement ending at or before at_utc
                r = conn.execute(
                    """
                    SELECT movement_id FROM price_movements
                    WHERE asset_id = ? AND window_end_utc <= ?
                    ORDER BY window_end_utc DESC
                    LIMIT 1
                    """,
                    (aid, at_utc),
                ).fetchone()
            if not r:
                return None
            return self.get_movement(str(r["movement_id"]))

    def get_movement_linked_articles(
        self, movement_id: str
    ) -> tuple[list[dict[str, Any]], int]:
        """Return (articles, filtered_future_count) for a movement, with multi-category and sources."""
        with readonly_session(self.db_path) as conn:
            mv = conn.execute(
                "SELECT window_start_utc, window_end_utc FROM price_movements WHERE movement_id = ?",
                (movement_id,),
            ).fetchone()
            if not mv:
                return [], 0
            win_end = str(mv["window_end_utc"])

            rows = conn.execute(
                """
                SELECT na.article_id, na.title, na.primary_category, na.published_at_utc,
                       na.occurred_at_utc, na.language, na.source_country, na.url,
                       aml.lag_hours, aml.in_window, aml.category_match, aml.link_rule
                FROM article_movement_links aml
                JOIN news_articles na ON na.article_id = aml.article_id
                WHERE aml.movement_id = ?
                ORDER BY aml.in_window DESC, aml.category_match DESC, aml.lag_hours ASC, na.article_id ASC
                """,
                (movement_id,),
            ).fetchall()

            articles: list[dict[str, Any]] = []
            filtered_future = 0
            for r in rows:
                pub_utc = str(r["published_at_utc"])
                if pub_utc > win_end:
                    filtered_future += 1
                    continue
                art_id = str(r["article_id"])
                cat_rows = conn.execute(
                    "SELECT category FROM article_categories WHERE article_id = ? ORDER BY category ASC",
                    (art_id,),
                ).fetchall()
                categories = [str(c["category"]) for c in cat_rows] or [str(r["primary_category"])]

                src_rows = conn.execute(
                    """
                    SELECT s.source_id, s.publisher, s.trust_tier, s.title, s.url, s.published_at_utc
                    FROM article_sources asrc
                    JOIN sources s ON s.source_id = asrc.source_id
                    WHERE asrc.article_id = ?
                    ORDER BY s.source_id ASC
                    """,
                    (art_id,),
                ).fetchall()
                citations = [
                    {
                        "source_id": str(s["source_id"]),
                        "publisher": s["publisher"] or "Unknown publisher",
                        "trust_tier": int(s["trust_tier"]) if s["trust_tier"] is not None else None,
                        "url": str(s["url"]),
                        "published_at_utc": s["published_at_utc"] or pub_utc,
                    }
                    for s in src_rows
                    if s["url"]
                ]
                # Architecture 6.3: an event without a source citation is not returned
                if not citations:
                    continue

                articles.append(
                    {
                        "article_id": art_id,
                        "title": str(r["title"]),
                        "primary_category": str(r["primary_category"]),
                        "categories": categories,
                        "published_at_utc": pub_utc,
                        "lag_hours": float(r["lag_hours"]),
                        "in_window": bool(r["in_window"]),
                        "category_match": bool(r["category_match"]),
                        "link_rule": str(r["link_rule"]),
                        "trust_tier": citations[0]["trust_tier"],
                        "publisher": citations[0]["publisher"],
                        "url": str(r["url"]),
                        "citations": citations,
                    }
                )
            return articles, filtered_future

    def get_movement_linked_macros(
        self, movement_id: str
    ) -> tuple[list[dict[str, Any]], int]:
        """Return (macro_observations, filtered_future_count) with ALFRED vintage dates."""
        with readonly_session(self.db_path) as conn:
            mv = conn.execute(
                "SELECT window_end_utc FROM price_movements WHERE movement_id = ?",
                (movement_id,),
            ).fetchone()
            if not mv:
                return [], 0
            win_end = str(mv["window_end_utc"])

            rows = conn.execute(
                """
                SELECT mo.macro_id, mo.series_id, mo.name, mo.observation_date,
                       mo.realtime_start, mo.realtime_end, mo.observed_at_utc,
                       mo.released_at_utc, mo.release_estimated, mo.value, mo.unit,
                       mo.previous_value, mo.change_value,
                       mml.lag_hours, mml.link_rule,
                       s.source_id, s.publisher, s.url AS source_url
                FROM macro_movement_links mml
                JOIN macro_observations mo ON mo.macro_id = mml.macro_id
                JOIN sources s ON s.source_id = mo.source_id
                WHERE mml.movement_id = ?
                ORDER BY mml.lag_hours ASC, mo.macro_id ASC
                """,
                (movement_id,),
            ).fetchall()

            macros: list[dict[str, Any]] = []
            filtered_future = 0
            for r in rows:
                rel_utc = str(r["released_at_utc"])
                if rel_utc > win_end:
                    filtered_future += 1
                    continue
                series_id = str(r["series_id"])
                series_url = f"https://fred.stlouisfed.org/series/{series_id}"
                macros.append(
                    {
                        "macro_id": str(r["macro_id"]),
                        "series_id": series_id,
                        "name": str(r["name"]),
                        "observation_date": str(r["observation_date"]),
                        "realtime_start": str(r["realtime_start"]),
                        "realtime_end": str(r["realtime_end"]),
                        "observed_at_utc": str(r["observed_at_utc"]),
                        "released_at_utc": rel_utc,
                        "release_estimated": bool(r["release_estimated"]),
                        "value": float(r["value"]) if r["value"] is not None else None,
                        "unit": r["unit"] or "",
                        "previous_value": (
                            float(r["previous_value"]) if r["previous_value"] is not None else None
                        ),
                        "change_value": (
                            float(r["change_value"]) if r["change_value"] is not None else None
                        ),
                        "lag_hours": float(r["lag_hours"]),
                        "link_rule": str(r["link_rule"]),
                        "citation": {
                            "source_id": str(r["source_id"]),
                            "publisher": r["publisher"] or "FRED (Federal Reserve Bank of St. Louis)",
                            "url": series_url,
                        },
                    }
                )
            return macros, filtered_future

    def list_category_counts(self) -> dict[str, int]:
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT category, COUNT(DISTINCT article_id) AS c
                FROM article_categories
                GROUP BY category
                ORDER BY c DESC, category ASC
                """
            ).fetchall()
            return {str(r["category"]): int(r["c"]) for r in rows}

    def get_ingestion_status(self) -> list[dict[str, Any]]:
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT source, cursor_or_window_utc, status, updated_at_utc, error_note
                FROM ingestion_checkpoints
                ORDER BY source ASC, updated_at_utc DESC
                """
            ).fetchall()
            return [
                {
                    "source": str(r["source"]),
                    "cursor_or_window_utc": str(r["cursor_or_window_utc"]),
                    "status": str(r["status"]),
                    "updated_at_utc": str(r["updated_at_utc"]),
                    "error_note": r["error_note"],
                }
                for r in rows
            ]
