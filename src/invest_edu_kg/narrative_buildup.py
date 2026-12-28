"""Phase 5A (KG schema v1.2): 7-day narrative buildup detection and per-movement summary.

For each PriceMovement, and for each event category relevant to its asset, compare the
daily article volume in the buildup window (days -7..-2 before the movement date) with the
30-day baseline (days -37..-8). When a category is elevated, link its Tier 1/Tier 2 articles
from the buildup window to the movement as ASSOCIATED_WITH edges with window = '7d_buildup'.

Anti-leakage rules (all deterministic, UTC):
  - movement date D = UTC calendar date of window_end_utc.
  - buildup article: date(published_at_utc) in [D-7, D-2].
  - published_at_utc <= window_end_utc (never after the movement).
  - published_at_utc < window_start_utc - event_lookback_hours, i.e. strictly before the
    24h immediate lookback starts, so a 7d_buildup link never duplicates a 24h_immediate link.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.timeutil import format_utc, hours_between, now_utc, parse_utc

WINDOW_IMMEDIATE = "24h_immediate"
WINDOW_BUILDUP = "7d_buildup"
WINDOW_MACRO = "72h_macro"

DEFAULTS: dict[str, Any] = {
    "buildup_start_days": 7,
    "buildup_end_days": 2,
    "baseline_start_days": 37,
    "baseline_end_days": 8,
    "buildup_min_ratio": 1.5,
    "buildup_min_days_elevated": 2,
    "buildup_min_articles": 2,
    "buildup_max_trust_tier": 2,
    "buildup_baseline_floor": 0.0333,
    "buildup_link_rule": "strict_utc_buildup_7d_v1",
    "event_lookback_hours": 24,
}


def buildup_params(pipeline_config: dict[str, Any] | None) -> dict[str, Any]:
    """Merge linking config with documented defaults."""
    cfg = (pipeline_config or {}).get("linking") or {}
    out = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in cfg and cfg[key] is not None:
            out[key] = cfg[key]
    for key in (
        "buildup_start_days",
        "buildup_end_days",
        "baseline_start_days",
        "baseline_end_days",
        "buildup_min_days_elevated",
        "buildup_min_articles",
        "buildup_max_trust_tier",
    ):
        out[key] = int(out[key])
    for key in ("buildup_min_ratio", "buildup_baseline_floor", "event_lookback_hours"):
        out[key] = float(out[key])
    out["buildup_link_rule"] = str(out["buildup_link_rule"])
    return out


def _finite(value: float, fallback: float = 0.0) -> float:
    value = float(value)
    return value if math.isfinite(value) else fallback


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _article_tiers(conn: sqlite3.Connection) -> dict[str, int | None]:
    """Best (lowest) trust tier per article across its sources."""
    tiers: dict[str, int | None] = {}
    for row in conn.execute(
        """
        SELECT ars.article_id, MIN(s.trust_tier) AS tier
        FROM article_sources ars
        JOIN sources s ON s.source_id = ars.source_id
        GROUP BY ars.article_id
        """
    ):
        tiers[str(row["article_id"])] = None if row["tier"] is None else int(row["tier"])
    return tiers


def compute_category_buildup(
    daily_counts: dict[date, int],
    movement_date: date,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Compute deterministic buildup statistics for one category of one movement."""
    b_start = movement_date - timedelta(days=params["buildup_start_days"])
    b_end = movement_date - timedelta(days=params["buildup_end_days"])
    base_start = movement_date - timedelta(days=params["baseline_start_days"])
    base_end = movement_date - timedelta(days=params["baseline_end_days"])
    buildup_days = (b_end - b_start).days + 1
    baseline_days = (base_end - base_start).days + 1

    buildup_by_day = {
        b_start + timedelta(days=i): int(daily_counts.get(b_start + timedelta(days=i), 0))
        for i in range(buildup_days)
    }
    buildup_count = sum(buildup_by_day.values())
    baseline_total = sum(
        int(daily_counts.get(base_start + timedelta(days=i), 0)) for i in range(baseline_days)
    )
    baseline_avg = baseline_total / float(baseline_days) if baseline_days else 0.0
    floor = max(float(params["buildup_baseline_floor"]), 1e-9)
    effective = max(baseline_avg, floor)
    buildup_daily_avg = buildup_count / float(buildup_days) if buildup_days else 0.0
    ratio = round(_finite(buildup_daily_avg / effective), 4)
    days_elevated = sum(
        1 for c in buildup_by_day.values() if c >= 1 and c > baseline_avg
    )
    triggered = (
        ratio >= params["buildup_min_ratio"]
        and days_elevated >= params["buildup_min_days_elevated"]
        and buildup_count >= params["buildup_min_articles"]
    )
    return {
        "buildup_window": {"start_date": b_start.isoformat(), "end_date": b_end.isoformat(), "days": buildup_days},
        "baseline_window": {"start_date": base_start.isoformat(), "end_date": base_end.isoformat(), "days": baseline_days},
        "buildup_count": buildup_count,
        "baseline_total": baseline_total,
        "baseline_30d_avg": round(_finite(baseline_avg), 4),
        "effective_baseline": round(_finite(effective, floor), 4),
        "buildup_daily_avg": round(_finite(buildup_daily_avg), 4),
        "buildup_ratio": ratio,
        "days_elevated": days_elevated,
        "baseline_sparse": baseline_total == 0,
        "triggered": bool(triggered),
    }


def link_narrative_buildup(
    conn: sqlite3.Connection,
    pipeline_config: dict[str, Any],
    categories_config: dict[str, Any],
    *,
    rebuild: bool = True,
) -> dict[str, Any]:
    """Detect 7d_buildup per movement/category and store links plus statistics."""
    params = buildup_params(pipeline_config)
    rule = params["buildup_link_rule"]
    lookback_h = params["event_lookback_hours"]
    max_tier = params["buildup_max_trust_tier"]

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS article_movement_buildup_links (
          article_id TEXT NOT NULL, movement_id TEXT NOT NULL, buildup_category TEXT NOT NULL,
          lag_hours REAL NOT NULL, in_window INTEGER NOT NULL DEFAULT 0,
          category_match INTEGER NOT NULL DEFAULT 1, link_rule TEXT NOT NULL,
          window TEXT NOT NULL DEFAULT '7d_buildup', buildup_ratio REAL NOT NULL,
          days_elevated INTEGER NOT NULL, baseline_30d_avg REAL NOT NULL,
          trust_tier INTEGER NOT NULL, PRIMARY KEY (article_id, movement_id))
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS movement_narrative_buildup (
          movement_id TEXT NOT NULL, category TEXT NOT NULL, buildup_count INTEGER NOT NULL,
          baseline_total INTEGER NOT NULL, baseline_30d_avg REAL NOT NULL,
          effective_baseline REAL NOT NULL, buildup_daily_avg REAL NOT NULL,
          buildup_ratio REAL NOT NULL, days_elevated INTEGER NOT NULL,
          baseline_sparse INTEGER NOT NULL, triggered INTEGER NOT NULL,
          linked_articles INTEGER NOT NULL, link_rule TEXT NOT NULL,
          computed_at_utc TEXT NOT NULL, PRIMARY KEY (movement_id, category))
        """
    )
    if rebuild:
        conn.execute("DELETE FROM article_movement_buildup_links")
        conn.execute("DELETE FROM movement_narrative_buildup")

    cat_specs = categories_config.get("categories") or {}
    art_cats: dict[str, set[str]] = {}
    for row in conn.execute("SELECT article_id, category FROM article_categories"):
        art_cats.setdefault(str(row["article_id"]), set()).add(str(row["category"]))

    articles: list[dict[str, Any]] = []
    counts_by_cat: dict[str, dict[date, int]] = {}
    for row in conn.execute(
        "SELECT article_id, primary_category, published_at_utc FROM news_articles ORDER BY published_at_utc, article_id"
    ):
        art_id = str(row["article_id"])
        pub = str(row["published_at_utc"])
        cats = art_cats.get(art_id) or {str(row["primary_category"])}
        d = parse_utc(pub).date()
        articles.append({"article_id": art_id, "published_at_utc": pub, "date": d, "categories": cats})
        for c in cats:
            counts_by_cat.setdefault(c, {})
            counts_by_cat[c][d] = counts_by_cat[c].get(d, 0) + 1

    tiers = _article_tiers(conn)
    immediate_pairs = {
        (str(r["article_id"]), str(r["movement_id"]))
        for r in conn.execute("SELECT article_id, movement_id FROM article_movement_links")
    }

    movements = conn.execute(
        "SELECT movement_id, asset_id, window_start_utc, window_end_utc FROM price_movements ORDER BY window_end_utc, movement_id"
    ).fetchall()

    computed_at = now_utc()
    links_total = 0
    triggered_pairs = 0
    movements_with_buildup: set[str] = set()

    for mv in movements:
        mv_id = str(mv["movement_id"])
        asset_id = str(mv["asset_id"])
        win_start = str(mv["window_start_utc"])
        win_end = str(mv["window_end_utc"])
        mv_date = parse_utc(win_end).date()
        immediate_start = format_utc(parse_utc(win_start) - timedelta(hours=lookback_h))
        b_start = mv_date - timedelta(days=params["buildup_start_days"])
        b_end = mv_date - timedelta(days=params["buildup_end_days"])

        relevant = [
            c for c in sorted(cat_specs)
            if asset_id in ((cat_specs.get(c) or {}).get("relevant_assets") or [])
        ]
        # Best link per article: category with the highest buildup_ratio (tie: category name).
        best: dict[str, dict[str, Any]] = {}
        stats_rows: list[tuple[str, dict[str, Any]]] = []
        for cat in relevant:
            stats = compute_category_buildup(counts_by_cat.get(cat, {}), mv_date, params)
            stats_rows.append((cat, stats))
            if not stats["triggered"]:
                continue
            triggered_pairs += 1
            for art in articles:
                if cat not in art["categories"]:
                    continue
                if not (b_start <= art["date"] <= b_end):
                    continue
                pub = art["published_at_utc"]
                if pub > win_end or pub >= immediate_start:
                    continue
                if (art["article_id"], mv_id) in immediate_pairs:
                    continue
                tier = tiers.get(art["article_id"])
                if tier is None or tier > max_tier:
                    continue
                prev = best.get(art["article_id"])
                if prev is None or stats["buildup_ratio"] > prev["stats"]["buildup_ratio"]:
                    best[art["article_id"]] = {"stats": stats, "category": cat, "tier": tier, "pub": pub}

        linked_by_cat: dict[str, int] = {}
        for art_id, info in sorted(best.items()):
            lag_h = hours_between(info["pub"], win_end)
            if lag_h < 0:
                continue
            st = info["stats"]
            conn.execute(
                """
                INSERT INTO article_movement_buildup_links (
                  article_id, movement_id, buildup_category, lag_hours, in_window, category_match,
                  link_rule, window, buildup_ratio, days_elevated, baseline_30d_avg, trust_tier
                ) VALUES (?, ?, ?, ?, 0, 1, ?, '7d_buildup', ?, ?, ?, ?)
                ON CONFLICT(article_id, movement_id) DO UPDATE SET
                  buildup_category = excluded.buildup_category,
                  lag_hours = excluded.lag_hours,
                  buildup_ratio = excluded.buildup_ratio,
                  days_elevated = excluded.days_elevated,
                  baseline_30d_avg = excluded.baseline_30d_avg,
                  trust_tier = excluded.trust_tier,
                  link_rule = excluded.link_rule
                """,
                (
                    art_id, mv_id, info["category"], round(lag_h, 4), rule,
                    st["buildup_ratio"], st["days_elevated"], st["baseline_30d_avg"], int(info["tier"]),
                ),
            )
            links_total += 1
            linked_by_cat[info["category"]] = linked_by_cat.get(info["category"], 0) + 1
        if best:
            movements_with_buildup.add(mv_id)

        for cat, stats in stats_rows:
            conn.execute(
                """
                INSERT INTO movement_narrative_buildup (
                  movement_id, category, buildup_count, baseline_total, baseline_30d_avg,
                  effective_baseline, buildup_daily_avg, buildup_ratio, days_elevated,
                  baseline_sparse, triggered, linked_articles, link_rule, computed_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(movement_id, category) DO UPDATE SET
                  buildup_count = excluded.buildup_count,
                  baseline_total = excluded.baseline_total,
                  baseline_30d_avg = excluded.baseline_30d_avg,
                  effective_baseline = excluded.effective_baseline,
                  buildup_daily_avg = excluded.buildup_daily_avg,
                  buildup_ratio = excluded.buildup_ratio,
                  days_elevated = excluded.days_elevated,
                  baseline_sparse = excluded.baseline_sparse,
                  triggered = excluded.triggered,
                  linked_articles = excluded.linked_articles,
                  link_rule = excluded.link_rule,
                  computed_at_utc = excluded.computed_at_utc
                """,
                (
                    mv_id, cat, stats["buildup_count"], stats["baseline_total"], stats["baseline_30d_avg"],
                    stats["effective_baseline"], stats["buildup_daily_avg"], stats["buildup_ratio"],
                    stats["days_elevated"], int(stats["baseline_sparse"]), int(stats["triggered"]),
                    linked_by_cat.get(cat, 0) if stats["triggered"] else 0, rule, computed_at,
                ),
            )

    conn.commit()
    return {
        "buildup_links": links_total,
        "triggered_movement_categories": triggered_pairs,
        "movements_with_buildup": len(movements_with_buildup),
        "movements_evaluated": len(movements),
        "link_rule": rule,
    }


def _category_label(categories_config: dict[str, Any] | None, category: str) -> str:
    spec = ((categories_config or {}).get("categories") or {}).get(category) or {}
    return str(spec.get("label") or category)


def get_narrative_buildup(
    conn_or_path: sqlite3.Connection | str | Path,
    movement_id: str,
    *,
    categories_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the 7-day narrative buildup summary for one PriceMovement.

    Accepts an open sqlite3.Connection or a path to the SQLite database (opened read-only).
    JSON-serialisable; ratios are always finite numbers.
    """
    own = False
    if isinstance(conn_or_path, sqlite3.Connection):
        conn = conn_or_path
    else:
        path = Path(conn_or_path).resolve()
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        own = True
    prev_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        mv = conn.execute(
            """
            SELECT movement_id, asset_id, window_start_utc, window_end_utc, return_pct, direction
            FROM price_movements WHERE movement_id = ?
            """,
            (movement_id,),
        ).fetchone()
        if mv is None:
            return {
                "movement_id": movement_id,
                "found": False,
                "detected": False,
                "categories": [],
                "elevated_categories": [],
                "articles": [],
                "summary": f"No price movement with id {movement_id}.",
            }
        mv_date = parse_utc(str(mv["window_end_utc"])).date()
        params = DEFAULTS
        b_start = mv_date - timedelta(days=int(params["buildup_start_days"]))
        b_end = mv_date - timedelta(days=int(params["buildup_end_days"]))
        base_start = mv_date - timedelta(days=int(params["baseline_start_days"]))
        base_end = mv_date - timedelta(days=int(params["baseline_end_days"]))

        categories: list[dict[str, Any]] = []
        if _table_exists(conn, "movement_narrative_buildup"):
            for r in conn.execute(
                "SELECT * FROM movement_narrative_buildup WHERE movement_id = ? ORDER BY triggered DESC, buildup_ratio DESC, category ASC",
                (movement_id,),
            ):
                categories.append(
                    {
                        "category": str(r["category"]),
                        "label": _category_label(categories_config, str(r["category"])),
                        "buildup_count": int(r["buildup_count"]),
                        "baseline_total": int(r["baseline_total"]),
                        "baseline_30d_avg": _finite(r["baseline_30d_avg"]),
                        "effective_baseline": _finite(r["effective_baseline"]),
                        "buildup_daily_avg": _finite(r["buildup_daily_avg"]),
                        "buildup_ratio": _finite(r["buildup_ratio"]),
                        "days_elevated": int(r["days_elevated"]),
                        "baseline_sparse": bool(r["baseline_sparse"]),
                        "triggered": bool(r["triggered"]),
                        "linked_articles": int(r["linked_articles"]),
                    }
                )

        articles: list[dict[str, Any]] = []
        if _table_exists(conn, "article_movement_buildup_links"):
            for r in conn.execute(
                """
                SELECT b.article_id, b.buildup_category, b.lag_hours, b.buildup_ratio, b.days_elevated,
                       b.baseline_30d_avg, b.trust_tier, b.link_rule, b.window,
                       na.title, na.published_at_utc, na.url, na.primary_category,
                       (SELECT s.publisher FROM article_sources ars JOIN sources s ON s.source_id = ars.source_id
                         WHERE ars.article_id = na.article_id ORDER BY s.trust_tier ASC, s.source_id ASC LIMIT 1) AS publisher
                FROM article_movement_buildup_links b
                JOIN news_articles na ON na.article_id = b.article_id
                WHERE b.movement_id = ?
                ORDER BY na.published_at_utc ASC, b.article_id ASC
                """,
                (movement_id,),
            ):
                cats = [
                    str(c["category"])
                    for c in conn.execute(
                        "SELECT category FROM article_categories WHERE article_id = ? ORDER BY category",
                        (str(r["article_id"]),),
                    )
                ]
                articles.append(
                    {
                        "article_id": str(r["article_id"]),
                        "title": str(r["title"]),
                        "url": str(r["url"]),
                        "publisher": r["publisher"],
                        "trust_tier": int(r["trust_tier"]),
                        "published_at_utc": str(r["published_at_utc"]),
                        "primary_category": str(r["primary_category"]),
                        "categories": cats or [str(r["primary_category"])],
                        "buildup_category": str(r["buildup_category"]),
                        "lag_hours": _finite(r["lag_hours"]),
                        "window": str(r["window"]),
                        "buildup_ratio": _finite(r["buildup_ratio"]),
                        "days_elevated": int(r["days_elevated"]),
                        "baseline_30d_avg": _finite(r["baseline_30d_avg"]),
                        "link_rule": str(r["link_rule"]),
                    }
                )

        elevated = [c for c in categories if c["triggered"]]
        detected = bool(elevated)
        asset = str(mv["asset_id"])
        span = f"{b_start.isoformat()} to {b_end.isoformat()}"
        if detected:
            parts = [
                f"{c['label']} ({c['buildup_ratio']:.2f}x the 30-day baseline, elevated on {c['days_elevated']} days)"
                for c in elevated
            ]
            summary = (
                f"Before the {asset} movement on {mv_date.isoformat()}, news coverage rose in the "
                f"buildup window {span}: " + "; ".join(parts) + ". "
                f"{len(articles)} Tier 1/2 article(s) from that window are linked as narrative buildup. "
                "This describes timing only and does not imply causation."
            )
        else:
            summary = (
                f"No 7-day narrative buildup was detected for the {asset} movement on "
                f"{mv_date.isoformat()} (buildup window {span})."
            )
        return {
            "movement_id": str(mv["movement_id"]),
            "found": True,
            "asset_id": asset,
            "window_start_utc": str(mv["window_start_utc"]),
            "window_end_utc": str(mv["window_end_utc"]),
            "movement_date": mv_date.isoformat(),
            "return_pct": float(mv["return_pct"]),
            "direction": str(mv["direction"]),
            "window": WINDOW_BUILDUP,
            "buildup_window": {"start_date": b_start.isoformat(), "end_date": b_end.isoformat()},
            "baseline_window": {"start_date": base_start.isoformat(), "end_date": base_end.isoformat()},
            "detected": detected,
            "elevated_categories": elevated,
            "categories": categories,
            "articles": articles,
            "article_count": len(articles),
            "summary": summary,
        }
    finally:
        conn.row_factory = prev_factory
        if own:
            conn.close()
