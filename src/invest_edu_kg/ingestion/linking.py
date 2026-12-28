"""Strict anti-leakage UTC temporal linking between NewsArticles/MacroObservations and PriceMovements."""

from __future__ import annotations

import sqlite3
from typing import Any

from invest_edu_kg.narrative_buildup import link_narrative_buildup
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.timeutil import hours_between, now_utc


def link_events_and_macro(
    conn: sqlite3.Connection,
    pipeline_config: dict[str, Any],
    categories_config: dict[str, Any],
    macro_config: dict[str, Any],
    *,
    rebuild: bool = True,
) -> dict[str, int]:
    """Link news articles and macro observations to movements with strict published_at_utc <= window_end_utc.

    Anti-leakage invariant (Decision 5 & Decision 6):
      - NewsArticle: published_at_utc <= window_end_utc AND published_at_utc >= window_start_utc - lookback_hours (24h).
      - in_window = 1 if published inside [window_start_utc, window_end_utc],
        in_window = 0 if published in the 24h lookback strictly before window_start_utc.
      - No article published after window_end_utc (lag_hours < 0) can ever be linked.
      - category_match = 1 if ANY of the article's assigned categories is relevant to movement.asset_id.
    """
    link_cfg = pipeline_config.get("linking") or {}
    event_lookback_h = float(link_cfg.get("event_lookback_hours", 24))
    macro_lookback_h = float(link_cfg.get("macro_lookback_hours", 72))
    event_rule = link_cfg.get("event_link_rule", "strict_utc_lookback_24h_v1")
    macro_rule = link_cfg.get("macro_link_rule", "strict_utc_macro_lookback_72h_v1")

    cat_specs = categories_config.get("categories") or {}
    macro_specs = macro_config.get("series") or {}

    if rebuild:
        conn.execute("DELETE FROM article_movement_links")
        conn.execute("DELETE FROM macro_movement_links")

    movements = conn.execute(
        """
        SELECT movement_id, asset_id, window_start_utc, window_end_utc
        FROM price_movements
        ORDER BY window_end_utc ASC
        """
    ).fetchall()

    articles = conn.execute(
        """
        SELECT article_id, primary_category, published_at_utc
        FROM news_articles
        ORDER BY published_at_utc ASC
        """
    ).fetchall()

    # Map article_id -> set of assigned categories
    art_cats: dict[str, set[str]] = {}
    for row in conn.execute("SELECT article_id, category FROM article_categories"):
        art_cats.setdefault(str(row["article_id"]), set()).add(str(row["category"]))

    article_links = 0
    for mv in movements:
        mv_id = str(mv["movement_id"])
        asset_id = str(mv["asset_id"])
        win_start = str(mv["window_start_utc"])
        win_end = str(mv["window_end_utc"])

        for art in articles:
            art_id = str(art["article_id"])
            pub_utc = str(art["published_at_utc"])
            # Strict anti-leakage guard: reject any future article (pub_utc > win_end)
            if pub_utc > win_end:
                continue
            lag_h = hours_between(pub_utc, win_end)
            if lag_h < 0.0:
                continue

            # Must fall inside [window_start_utc - event_lookback_h, window_end_utc]
            pre_window_h = hours_between(pub_utc, win_start)
            if pre_window_h > event_lookback_h:
                continue

            cats = art_cats.get(art_id) or {str(art["primary_category"])}
            category_match = 1 if any(
                asset_id in ((cat_specs.get(c) or {}).get("relevant_assets") or [])
                for c in cats
            ) else 0
            if category_match == 0:
                continue

            in_window = 1 if (win_start <= pub_utc <= win_end) else 0
            repo.upsert_article_movement_link(
                conn,
                article_id=art_id,
                movement_id=mv_id,
                lag_hours=round(lag_h, 4),
                in_window=in_window,
                category_match=category_match,
                link_rule=event_rule,
            )
            article_links += 1

    macros = conn.execute(
        """
        SELECT macro_id, series_id, released_at_utc
        FROM macro_observations
        ORDER BY released_at_utc ASC
        """
    ).fetchall()

    macro_links = 0
    for mv in movements:
        mv_id = str(mv["movement_id"])
        asset_id = str(mv["asset_id"])
        win_start = str(mv["window_start_utc"])
        win_end = str(mv["window_end_utc"])

        for mi in macros:
            rel_utc = str(mi["released_at_utc"])
            if rel_utc > win_end:
                continue
            lag_h = hours_between(rel_utc, win_end)
            if lag_h < 0.0:
                continue
            pre_window_h = hours_between(rel_utc, win_start)
            if pre_window_h > macro_lookback_h:
                continue
            relevant_assets = (macro_specs.get(str(mi["series_id"])) or {}).get("relevant_assets") or []
            if relevant_assets and asset_id not in relevant_assets:
                continue
            repo.upsert_macro_movement_link(
                conn,
                macro_id=str(mi["macro_id"]),
                movement_id=mv_id,
                lag_hours=round(lag_h, 4),
                link_rule=macro_rule,
            )
            macro_links += 1

    buildup = link_narrative_buildup(conn, pipeline_config, categories_config, rebuild=True)

    repo.set_checkpoint(
        conn,
        source="linking",
        cursor_or_window_utc=event_rule,
        status="done",
        updated_at_utc=now_utc(),
    )
    conn.commit()
    return {
        "article_movement_links": article_links,
        "macro_movement_links": macro_links,
        "buildup_links": buildup["buildup_links"],
        "movements_with_buildup": buildup["movements_with_buildup"],
        "triggered_movement_categories": buildup["triggered_movement_categories"],
    }
