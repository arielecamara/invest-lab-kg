"""Deterministic PriceMovement detection from daily close prices."""

from __future__ import annotations

import sqlite3
from typing import Any

from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.timeutil import compact_utc, now_utc


def detect_movements(
    conn: sqlite3.Connection,
    pipeline_config: dict[str, Any],
    *,
    rebuild: bool = False,
) -> dict[str, int]:
    """Detect daily PriceMovement rows per asset using configured percentage thresholds."""
    det_cfg = pipeline_config.get("movement_detection") or {}
    rule_id = det_cfg.get("rule_id", "daily_close_to_close_abs_return_v1")
    granularity = det_cfg.get("granularity", "1d")
    assets_cfg = pipeline_config.get("assets") or {}

    if rebuild:
        conn.execute("DELETE FROM price_movements WHERE detection_rule = ?", (rule_id,))

    detected_at = now_utc()
    counts: dict[str, int] = {}

    for asset_id, spec in assets_cfg.items():
        threshold_pct = float(spec["movement_threshold_pct"])
        rows = conn.execute(
            """
            SELECT observed_at_utc, price
            FROM prices
            WHERE asset_id = ? AND granularity = ?
            ORDER BY observed_at_utc ASC
            """,
            (asset_id, granularity),
        ).fetchall()

        detected = 0
        for i in range(1, len(rows)):
            prev_ts = str(rows[i - 1]["observed_at_utc"])
            prev_price = float(rows[i - 1]["price"])
            curr_ts = str(rows[i]["observed_at_utc"])
            curr_price = float(rows[i]["price"])
            if prev_price <= 0:
                continue
            return_pct = ((curr_price / prev_price) - 1.0) * 100.0
            if abs(return_pct) >= threshold_pct:
                direction = "up" if return_pct > 0 else "down"
                movement_id = f"pm_{asset_id}_{compact_utc(curr_ts)}"
                repo.upsert_price_movement(
                    conn,
                    {
                        "movement_id": movement_id,
                        "asset_id": asset_id,
                        "window_start_utc": prev_ts,
                        "window_end_utc": curr_ts,
                        "start_price": prev_price,
                        "end_price": curr_price,
                        "return_pct": round(return_pct, 6),
                        "direction": direction,
                        "threshold_pct": threshold_pct,
                        "detection_rule": rule_id,
                        "detected_at_utc": detected_at,
                    },
                )
                detected += 1
        counts[asset_id] = detected

    repo.set_checkpoint(
        conn,
        source="movements",
        cursor_or_window_utc=rule_id,
        status="done",
        updated_at_utc=detected_at,
    )
    conn.commit()
    return counts
