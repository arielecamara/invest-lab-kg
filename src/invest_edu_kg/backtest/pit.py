"""Strict point-in-time (PIT) read-only views over invest_edu.db.

At decision close t (canonical UTC), ONLY data with availability <= t is visible:
  - prices:          observed_at_utc <= t
  - news_articles:   published_at_utc <= t (and within lookback window)
  - macro_obs:       released_at_utc <= t
  - price_movements: window_end_utc <= t
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.storage.readonly import readonly_session
from invest_edu_kg.timeutil import format_utc, parse_utc


class PointInTimeView:
    """Read-only point-in-time data access for leak-free backtesting."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.resolve()

    def prices_as_of(
        self, asset_id: str, as_of_utc: str, *, granularity: str = "1d"
    ) -> list[dict[str, Any]]:
        aid = asset_id.strip().upper()
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT observed_at_utc, price
                FROM prices
                WHERE asset_id = ? AND granularity = ? AND observed_at_utc <= ?
                ORDER BY observed_at_utc ASC
                """,
                (aid, granularity, as_of_utc),
            ).fetchall()
            return [
                {"observed_at_utc": str(r["observed_at_utc"]), "price": float(r["price"])}
                for r in rows
            ]

    def articles_as_of(
        self,
        category: str,
        as_of_utc: str,
        *,
        lookback_hours: float = 24.0,
    ) -> list[dict[str, Any]]:
        """Return articles in 'category' strictly published in (as_of_utc - lookback_hours, as_of_utc]."""
        window_start_utc = format_utc(parse_utc(as_of_utc) - timedelta(hours=lookback_hours))
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT na.article_id, na.title, na.primary_category, na.published_at_utc, na.url
                FROM news_articles na
                JOIN article_categories ac ON ac.article_id = na.article_id
                WHERE ac.category = ?
                  AND na.published_at_utc > ?
                  AND na.published_at_utc <= ?
                ORDER BY na.published_at_utc ASC, na.article_id ASC
                """,
                (category, window_start_utc, as_of_utc),
            ).fetchall()
            return [
                {
                    "article_id": str(r["article_id"]),
                    "title": str(r["title"]),
                    "primary_category": str(r["primary_category"]),
                    "published_at_utc": str(r["published_at_utc"]),
                    "url": str(r["url"]),
                }
                for r in rows
            ]

    def macros_as_of(
        self, as_of_utc: str, *, lookback_hours: float = 72.0
    ) -> list[dict[str, Any]]:
        """Return macro observations strictly released in (as_of_utc - lookback_hours, as_of_utc]."""
        window_start_utc = format_utc(parse_utc(as_of_utc) - timedelta(hours=lookback_hours))
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT macro_id, series_id, name, observation_date, realtime_start, realtime_end,
                       released_at_utc, value, unit
                FROM macro_observations
                WHERE released_at_utc > ? AND released_at_utc <= ?
                ORDER BY released_at_utc ASC, macro_id ASC
                """,
                (window_start_utc, as_of_utc),
            ).fetchall()
            return [
                {
                    "macro_id": str(r["macro_id"]),
                    "series_id": str(r["series_id"]),
                    "name": str(r["name"]),
                    "observation_date": str(r["observation_date"]),
                    "realtime_start": str(r["realtime_start"]),
                    "realtime_end": str(r["realtime_end"]),
                    "released_at_utc": str(r["released_at_utc"]),
                    "value": float(r["value"]) if r["value"] is not None else None,
                    "unit": r["unit"] or "",
                }
                for r in rows
            ]

    def movements_as_of(self, asset_id: str, as_of_utc: str) -> list[dict[str, Any]]:
        aid = asset_id.strip().upper()
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT movement_id, asset_id, window_start_utc, window_end_utc, return_pct, direction
                FROM price_movements
                WHERE asset_id = ? AND window_end_utc <= ?
                ORDER BY window_end_utc ASC
                """,
                (aid, as_of_utc),
            ).fetchall()
            return [
                {
                    "movement_id": str(r["movement_id"]),
                    "asset_id": str(r["asset_id"]),
                    "window_start_utc": str(r["window_start_utc"]),
                    "window_end_utc": str(r["window_end_utc"]),
                    "return_pct": float(r["return_pct"]),
                    "direction": str(r["direction"]),
                }
                for r in rows
            ]
