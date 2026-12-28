"""Phase 3.1: strict anti-leakage boundary tests (24h lookback, ALFRED vintages,
walk-forward D+1 execution, no overlapping positions, honest 0-trade handling)."""

from __future__ import annotations

import json
import math
from pathlib import Path


from invest_edu_kg.backtest.engine import run_walk_forward_backtest
from invest_edu_kg.backtest.pit import PointInTimeView
from invest_edu_kg.config import (
    find_project_root,
    load_event_categories,
    load_macro_series,
    load_pipeline_config,
)
from invest_edu_kg.ingestion.linking import link_events_and_macro
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session

CFG_DIR = find_project_root() / "config"

# Movement under test: window 2026-02-09T23:59:59Z -> 2026-02-10T23:59:59Z.
MV_ID = "pm_XAU_20260210T235959Z"
WIN_START = "2026-02-09T23:59:59Z"
WIN_END = "2026-02-10T23:59:59Z"


def _add_article(conn, article_id: str, published_at_utc: str, category: str = "central_banks_rates") -> None:
    repo.upsert_news_article(
        conn,
        article_id=article_id,
        title=f"Federal Reserve test article {article_id}",
        primary_category=category,
        categories=[category],
        published_at_utc=published_at_utc,
        url=f"https://www.reuters.com/{article_id}",
        classifier="test",
        ingested_at_utc="2026-02-12T00:00:00Z",
    )


def _add_macro(conn, macro_id: str, rt_start: str, released_at_utc: str, series_id: str = "DFF") -> None:
    repo.upsert_macro_observation(
        conn,
        {
            "macro_id": macro_id,
            "series_id": series_id,
            "name": "Federal Funds Effective Rate",
            "observation_date": "2026-02-01",
            "realtime_start": rt_start,
            "realtime_end": "9999-12-31",
            "observed_at_utc": "2026-02-01T00:00:00Z",
            "released_at_utc": released_at_utc,
            "release_estimated": 0,
            "value": 3.75,
            "unit": "percent",
            "source_id": "src_fred",
            "ingested_at_utc": "2026-02-12T00:00:00Z",
        },
    )


def _seed_linking_db(db_path: Path) -> None:
    init_db(db_path)
    with session(db_path) as conn:
        repo.upsert_asset(
            conn, asset_id="XAU", name="Gold", asset_class="commodity",
            quote_currency="USD", price_source="yahoo_finance_gc_f",
        )
        repo.upsert_source(
            conn, source_id="src_fred", source_type="macro_provider", publisher="FRED / ALFRED",
            url="https://fred.stlouisfed.org/", retrieved_at_utc="2026-02-12T00:00:00Z",
        )
        repo.upsert_price_movement(
            conn,
            {
                "movement_id": MV_ID,
                "asset_id": "XAU",
                "window_start_utc": WIN_START,
                "window_end_utc": WIN_END,
                "start_price": 2800.0,
                "end_price": 2860.0,
                "return_pct": 2.142857,
                "direction": "up",
                "threshold_pct": 1.5,
                "detection_rule": "daily_close_to_close_abs_return_v1",
                "detected_at_utc": "2026-02-11T00:00:00Z",
            },
        )


def _link(conn) -> dict[str, int]:
    return link_events_and_macro(
        conn,
        load_pipeline_config(CFG_DIR),
        load_event_categories(CFG_DIR),
        load_macro_series(CFG_DIR),
        rebuild=True,
    )


# ---------------------------------------------------------------------------
# 24h lookback window strictly before the movement (linking layer)
# ---------------------------------------------------------------------------

def test_linking_24h_lookback_exact_boundaries(tmp_path: Path) -> None:
    db_path = tmp_path / "link.db"
    _seed_linking_db(db_path)
    with session(db_path) as conn:
        # Exactly 24h before window_start (inclusive lower bound of the lookback).
        _add_article(conn, "na_lb_exact", "2026-02-08T23:59:59Z")
        # 1 second older than 24h before window_start -> excluded.
        _add_article(conn, "na_lb_too_old", "2026-02-08T23:59:58Z")
        # 1 second inside the lookback -> included, in_window = 0.
        _add_article(conn, "na_lb_inside", "2026-02-09T00:00:00Z")
        # Exactly at window_start -> inside the movement window, in_window = 1.
        _add_article(conn, "na_at_start", WIN_START)
        # Exactly at window_end (movement close) -> included.
        _add_article(conn, "na_at_end", WIN_END)
        # 1 second after the movement close -> future, excluded.
        _add_article(conn, "na_after_end", "2026-02-11T00:00:00Z")

        _link(conn)
        linked = {
            r["article_id"]: dict(r)
            for r in conn.execute(
                "SELECT article_id, in_window, lag_hours FROM article_movement_links WHERE movement_id = ?",
                (MV_ID,),
            )
        }

    assert set(linked) == {"na_lb_exact", "na_lb_inside", "na_at_start", "na_at_end"}
    assert linked["na_lb_exact"]["in_window"] == 0
    assert linked["na_lb_inside"]["in_window"] == 0
    assert linked["na_at_start"]["in_window"] == 1
    assert linked["na_at_end"]["in_window"] == 1
    assert linked["na_at_end"]["lag_hours"] == 0.0
    assert all(v["lag_hours"] >= 0.0 for v in linked.values())


def test_macro_linking_never_links_future_release_or_future_vintage(tmp_path: Path) -> None:
    db_path = tmp_path / "link.db"
    _seed_linking_db(db_path)
    with session(db_path) as conn:
        # Released exactly at the movement close -> eligible.
        _add_macro(conn, "mo_at_close", "2026-02-09", WIN_END)
        # Released 1 second after the close -> future, excluded.
        _add_macro(conn, "mo_after_close", "2026-02-10", "2026-02-11T00:00:00Z")
        # ALFRED vintage whose realtime_start is AFTER the movement date -> excluded.
        _add_macro(conn, "mo_future_vintage", "2026-02-12", "2026-02-13T00:00:00Z")
        # Released well before the 72h macro lookback -> excluded.
        _add_macro(conn, "mo_stale", "2026-02-01", "2026-02-02T00:00:00Z")

        _link(conn)
        linked = {
            r["macro_id"]
            for r in conn.execute(
                "SELECT macro_id FROM macro_movement_links WHERE movement_id = ?", (MV_ID,)
            )
        }
    assert linked == {"mo_at_close"}


# ---------------------------------------------------------------------------
# Point-in-time view boundaries (backtest signal evaluation)
# ---------------------------------------------------------------------------

def _seed_pit_db(db_path: Path) -> None:
    init_db(db_path)
    with session(db_path) as conn:
        repo.upsert_source(
            conn, source_id="src_fred", source_type="macro_provider", publisher="FRED / ALFRED",
            url="https://fred.stlouisfed.org/", retrieved_at_utc="2026-02-12T00:00:00Z",
        )
        as_of = "2026-02-10T23:59:59Z"
        _add_article(conn, "na_at_asof", as_of)
        _add_article(conn, "na_after_asof", "2026-02-11T00:00:00Z")
        _add_article(conn, "na_lb_edge_open", "2026-02-09T23:59:59Z")  # exactly as_of - 24h
        _add_article(conn, "na_lb_edge_in", "2026-02-10T00:00:00Z")  # 1s after as_of - 24h


def test_pit_articles_window_is_open_at_lookback_start_closed_at_as_of(tmp_path: Path) -> None:
    db_path = tmp_path / "pit.db"
    _seed_pit_db(db_path)
    pit = PointInTimeView(db_path)
    ids = {
        a["article_id"]
        for a in pit.articles_as_of("central_banks_rates", "2026-02-10T23:59:59Z", lookback_hours=24)
    }
    assert "na_at_asof" in ids  # published exactly at as-of is visible
    assert "na_lb_edge_in" in ids  # inside the 24h lookback
    assert "na_after_asof" not in ids  # future article never visible
    assert "na_lb_edge_open" not in ids  # exactly 24h before as-of is outside (as_of - 24h, as_of]


def test_pit_alfred_vintage_realtime_start_filter(tmp_path: Path) -> None:
    """ALFRED vintages: released_at_utc is realtime_start + 1 day at 00:00Z (conservative)."""
    db_path = tmp_path / "pit.db"
    init_db(db_path)
    with session(db_path) as conn:
        repo.upsert_source(
            conn, source_id="src_fred", source_type="macro_provider", publisher="FRED / ALFRED",
            url="https://fred.stlouisfed.org/", retrieved_at_utc="2026-02-12T00:00:00Z",
        )
        # First vintage published on 2026-02-09 -> available from 2026-02-10T00:00:00Z.
        _add_macro(conn, "mo_v1", "2026-02-09", "2026-02-10T00:00:00Z", series_id="CPIAUCSL")
        # Revision vintage published on 2026-02-11 -> available from 2026-02-12T00:00:00Z.
        _add_macro(conn, "mo_v2", "2026-02-11", "2026-02-12T00:00:00Z", series_id="CPIAUCSL")

    pit = PointInTimeView(db_path)

    def ids(as_of: str) -> set[str]:
        return {m["macro_id"] for m in pit.macros_as_of(as_of, lookback_hours=24 * 30)}

    # Before the first vintage is available: nothing.
    assert ids("2026-02-09T23:59:59Z") == set()
    # After v1 became available, before v2: only v1 (revision must not leak backwards).
    assert ids("2026-02-10T23:59:59Z") == {"mo_v1"}
    assert ids("2026-02-11T23:59:59Z") == {"mo_v1"}
    # Once v2 is available: both vintages.
    assert ids("2026-02-12T00:00:00Z") == {"mo_v1", "mo_v2"}

    for m in pit.macros_as_of("2026-02-11T23:59:59Z", lookback_hours=24 * 30):
        assert m["realtime_start"] <= "2026-02-11"


# ---------------------------------------------------------------------------
# Walk-forward backtest: D+1 execution, no overlap, 0 trades
# ---------------------------------------------------------------------------

PRICES = [
    ("2026-01-01T23:59:59Z", 100.0),
    ("2026-01-02T23:59:59Z", 101.0),
    ("2026-01-03T23:59:59Z", 102.0),
    ("2026-01-04T23:59:59Z", 103.0),
    ("2026-01-05T23:59:59Z", 104.0),
    ("2026-01-06T23:59:59Z", 105.0),
    ("2026-01-07T23:59:59Z", 106.0),
    ("2026-01-08T23:59:59Z", 107.0),
    ("2026-01-09T23:59:59Z", 108.0),
    ("2026-01-10T23:59:59Z", 109.0),
    ("2026-01-11T23:59:59Z", 110.0),
    ("2026-01-12T23:59:59Z", 111.0),
]


def _seed_bt_db(db_path: Path, articles: list[tuple[str, str]], prices=PRICES) -> None:
    init_db(db_path)
    with session(db_path) as conn:
        conn.execute(
            "INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source) "
            "VALUES ('XAU', 'Gold', 'commodity', 'USD', 'test')"
        )
        conn.execute(
            "INSERT INTO sources (source_id, source_type, publisher, url, retrieved_at_utc) "
            "VALUES ('src_px', 'price_provider', 'test', 'https://example.com', '2026-01-01T00:00:00Z')"
        )
        for ts, px in prices:
            conn.execute(
                "INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc) "
                "VALUES ('XAU', ?, '1d', ?, 'USD', 'src_px', '2026-01-13T00:00:00Z')",
                (ts, px),
            )
        for aid, pub in articles:
            _add_article(conn, aid, pub)


def _idx(ts: str) -> int:
    return [p[0] for p in PRICES].index(ts)


def test_signal_executes_on_next_trading_day_never_same_day(tmp_path: Path) -> None:
    db_path = tmp_path / "bt.db"
    # Article published 1 second AFTER the Jan 02 close -> not visible at Jan 02 close,
    # first visible at Jan 03 close -> entry must be Jan 04 close (D+1), not Jan 03 or Jan 02.
    _seed_bt_db(db_path, [("na_late", "2026-01-03T00:00:00Z")])
    res = run_walk_forward_backtest(
        db_path, asset_id="XAU", signal_category="central_banks_rates", holding_days=2
    )
    assert len(res["trades"]) == 1
    t = res["trades"][0]
    assert t["signal_date_utc"] == "2026-01-03T23:59:59Z"
    assert t["entry_date_utc"] == "2026-01-04T23:59:59Z"
    assert t["entry_price"] == 103.0
    eq = dict(res["results"][0]["equity_curve"])
    # Still flat (in cash) on the signal day and before.
    assert eq["2026-01-02T23:59:59Z"] == 10000.0
    assert eq["2026-01-03T23:59:59Z"] == 10000.0


def test_signal_exactly_at_close_is_visible_and_executes_next_day(tmp_path: Path) -> None:
    db_path = tmp_path / "bt.db"
    _seed_bt_db(db_path, [("na_close", "2026-01-02T23:59:59Z")])
    res = run_walk_forward_backtest(
        db_path, asset_id="XAU", signal_category="central_banks_rates", holding_days=2
    )
    assert len(res["trades"]) == 1
    assert res["trades"][0]["signal_date_utc"] == "2026-01-02T23:59:59Z"
    assert res["trades"][0]["entry_date_utc"] == "2026-01-03T23:59:59Z"


def test_signal_on_last_day_cannot_execute(tmp_path: Path) -> None:
    db_path = tmp_path / "bt.db"
    _seed_bt_db(db_path, [("na_last", "2026-01-12T12:00:00Z")])
    res = run_walk_forward_backtest(
        db_path, asset_id="XAU", signal_category="central_banks_rates", holding_days=2
    )
    assert res["trades"] == []
    assert res["results"][0]["n_trades"] == 0


def test_no_overlapping_positions_with_dense_signals(tmp_path: Path) -> None:
    db_path = tmp_path / "bt.db"
    # One article every day -> a signal on every close.
    arts = [(f"na_d{d:02d}", f"2026-01-{d:02d}T12:00:00Z") for d in range(1, 13)]
    _seed_bt_db(db_path, arts)
    for holding in (1, 2, 3, 5):
        res = run_walk_forward_backtest(
            db_path, asset_id="XAU", signal_category="central_banks_rates", holding_days=holding
        )
        trades = res["trades"]
        assert trades, f"expected trades for holding_days={holding}"
        prev_exit = -1
        for t in trades:
            s, e, x = _idx(t["signal_date_utc"]), _idx(t["entry_date_utc"]), _idx(t["exit_date_utc"])
            assert e == s + 1, "entry must be exactly the next trading day after the signal"
            assert e > prev_exit, "a new position must not open before/at the previous exit"
            assert x >= e
            prev_exit = x
        assert res["anti_leakage"]["allow_overlapping_positions"] is False
        assert res["anti_leakage"]["execution_rule"] == "next_trading_day_D+1"


def _assert_finite(obj) -> None:
    if isinstance(obj, float):
        assert math.isfinite(obj), f"non-finite value {obj!r}"
    elif isinstance(obj, dict):
        for v in obj.values():
            _assert_finite(v)
    elif isinstance(obj, list):
        for v in obj:
            _assert_finite(v)


def test_zero_trades_summary_is_clean_and_json_safe(tmp_path: Path) -> None:
    db_path = tmp_path / "bt.db"
    _seed_bt_db(db_path, [])
    res = run_walk_forward_backtest(
        db_path, asset_id="XAU", signal_category="central_banks_rates", holding_days=5
    )
    sig = res["results"][0]
    assert res["trades"] == []
    assert sig["n_trades"] == 0
    assert sig["hit_rate"] is None
    assert sig["total_return_pct"] == 0.0
    assert sig["volatility_pct"] == 0.0
    assert sig["max_drawdown_pct"] == 0.0
    assert sig["final_equity"] == 10000.0
    assert all(pt[1] == 10000.0 for pt in sig["equity_curve"])
    assert "0 trades" in res["notice"]
    _assert_finite(res)
    json.dumps(res, allow_nan=False)


def test_zero_trades_with_minimal_two_day_history(tmp_path: Path) -> None:
    db_path = tmp_path / "bt.db"
    _seed_bt_db(db_path, [], prices=PRICES[:2])
    res = run_walk_forward_backtest(
        db_path, asset_id="XAU", signal_category="central_banks_rates", holding_days=5
    )
    assert res["results"][0]["n_trades"] == 0
    _assert_finite(res)
    json.dumps(res, allow_nan=False)


def test_signal_without_next_day_room_and_open_position_at_end(tmp_path: Path) -> None:
    """A trade entered on the last day cannot be closed later; engine must not crash."""
    db_path = tmp_path / "bt.db"
    _seed_bt_db(db_path, [("na_penult", "2026-01-11T12:00:00Z")])
    res = run_walk_forward_backtest(
        db_path, asset_id="XAU", signal_category="central_banks_rates", holding_days=5
    )
    _assert_finite(res)
    json.dumps(res, allow_nan=False)
    for t in res["trades"]:
        assert _idx(t["entry_date_utc"]) == _idx(t["signal_date_utc"]) + 1
