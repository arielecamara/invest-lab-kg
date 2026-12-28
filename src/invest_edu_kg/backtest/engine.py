"""Anti-Leakage Walk-Forward Backtest Engine (strict D+1 execution, no overlapping positions)."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from invest_edu_kg.backtest.pit import PointInTimeView
from invest_edu_kg.compliance import (
    BACKTEST_DISCLAIMER,
    FRED_ATTRIBUTION_TEXT,
    FRED_TERMS_URL,
)
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository


def _compute_metrics(
    equity_curve: list[list[Any]],
    initial_capital: float,
    trade_returns: list[float],
    n_signal_days: int,
    trading_days_per_year: int = 252,
) -> dict[str, Any]:
    if not equity_curve:
        return {
            "total_return_pct": 0.0,
            "volatility_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "hit_rate": None,
            "n_trades": len(trade_returns),
            "n_signal_days": n_signal_days,
            "final_equity": round(initial_capital, 2),
            "equity_curve": [],
        }

    equities = [float(pt[1]) for pt in equity_curve]
    final_equity = equities[-1]
    total_return_pct = ((final_equity / initial_capital) - 1.0) * 100.0 if initial_capital > 0 else 0.0

    daily_returns: list[float] = []
    for prev, curr in zip(equities, equities[1:]):
        if prev > 0:
            daily_returns.append((curr / prev) - 1.0)

    if len(daily_returns) >= 2:
        mean_r = sum(daily_returns) / len(daily_returns)
        var = sum((r - mean_r) ** 2 for r in daily_returns) / (len(daily_returns) - 1)
        vol_pct = math.sqrt(max(var, 0.0)) * math.sqrt(trading_days_per_year) * 100.0
    else:
        vol_pct = 0.0

    peak = equities[0]
    max_dd = 0.0
    for eq in equities:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = ((peak - eq) / peak) * 100.0
            if dd > max_dd:
                max_dd = dd

    if trade_returns:
        wins = sum(1 for r in trade_returns if r > 0)
        hit_rate: float | None = round((wins / len(trade_returns)) * 100.0, 2)
    else:
        hit_rate = None

    return {
        "total_return_pct": round(total_return_pct, 2),
        "volatility_pct": round(vol_pct, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "hit_rate": hit_rate,
        "n_trades": len(trade_returns),
        "n_signal_days": n_signal_days,
        "final_equity": round(final_equity, 2),
        "equity_curve": [[pt[0], round(float(pt[1]), 2)] for pt in equity_curve],
    }


def run_walk_forward_backtest(
    db_path: Path,
    *,
    asset_id: str,
    signal_category: str,
    holding_days: int = 5,
    lookback_hours: float = 24.0,
    transaction_cost_pct: float = 0.0,
    initial_capital: float = 10000.0,
    min_sample_warning_trades: int = 15,
) -> dict[str, Any]:
    """Run deterministic anti-leakage walk-forward backtest vs Buy & Hold.

    Strict anti-leakage invariants:
      1. Signal at trading-day close D uses ONLY articles with published_at_utc <= close D
         (and > close D - lookback_hours) via PointInTimeView.articles_as_of.
      2. Execution occurs strictly on the NEXT trading-day close D+1 (never at D).
      3. No overlapping positions: while holding a position from entry_idx to exit_idx,
         no new position can be opened until after exit_idx.
      4. Transaction cost (if > 0) is applied on both entry and exit legs.
    """
    aid = asset_id.strip().upper()
    repo = ReadOnlyMarketRepository(db_path)
    pit = PointInTimeView(db_path)

    all_prices = repo.get_prices(aid, granularity="1d")
    if len(all_prices) < 2:
        raise ValueError(f"Insufficient price history for {aid} (need at least 2 trading days).")

    n = len(all_prices)
    cost_rate = max(0.0, float(transaction_cost_pct)) / 100.0
    trading_days_per_year = 365 if aid == "BTC" else 252

    equity = float(initial_capital)
    in_position = False
    entry_idx: int | None = None
    entry_price: float = 0.0
    planned_exit_idx: int | None = None
    pending_entry_signal: dict[str, Any] | None = None
    active_signal: dict[str, Any] | None = None
    units: float = 0.0

    trades: list[dict[str, Any]] = []
    trade_returns: list[float] = []
    equity_curve: list[list[Any]] = []
    n_signal_days = 0

    for i in range(n):
        ts = all_prices[i]["observed_at_utc"]
        px = all_prices[i]["price"]

        # 1. Execute scheduled D+1 entry at today's close (signal came from day i-1)
        if pending_entry_signal is not None and not in_position:
            # Last-day edge case: a D+1 entry on the final trading day (or with no later
            # exit day) cannot complete a holding period, so skip entering instead of
            # emitting a completed holding_days=0, 0.0% trade.
            if i >= n - 1 or min(i + holding_days, n - 1) <= i:
                pending_entry_signal = None
        if pending_entry_signal is not None and not in_position:
            entry_idx = i
            entry_price = px
            planned_exit_idx = min(i + holding_days, n - 1)
            equity_after_cost = equity * (1.0 - cost_rate)
            units = equity_after_cost / entry_price
            in_position = True
            active_signal = pending_entry_signal
            pending_entry_signal = None

        # 2. Mark-to-market equity at close i
        if in_position:
            mtm_equity = units * px
        else:
            mtm_equity = equity

        # 3. Check if today is the scheduled exit close
        if in_position and planned_exit_idx is not None and i >= planned_exit_idx:
            exit_price = px
            gross_proceeds = units * exit_price
            net_proceeds = gross_proceeds * (1.0 - cost_rate)
            gross_ret_pct = ((exit_price / entry_price) - 1.0) * 100.0
            net_ret_pct = ((net_proceeds / equity) - 1.0) * 100.0
            pnl_usd = net_proceeds - equity
            equity = net_proceeds
            mtm_equity = equity
            trade_returns.append(net_ret_pct)
            assert entry_idx is not None and active_signal is not None
            trades.append(
                {
                    "trade_num": len(trades) + 1,
                    "signal_date_utc": active_signal["signal_date_utc"],
                    "signal_article_count": active_signal["article_count"],
                    "entry_date_utc": all_prices[entry_idx]["observed_at_utc"],
                    "entry_price": round(entry_price, 2),
                    "exit_date_utc": ts,
                    "exit_price": round(exit_price, 2),
                    "holding_days": i - entry_idx,
                    "gross_return_pct": round(gross_ret_pct, 2),
                    "net_return_pct": round(net_ret_pct, 2),
                    "pnl_usd": round(pnl_usd, 2),
                }
            )
            in_position = False
            entry_idx = None
            planned_exit_idx = None
            units = 0.0
            active_signal = None

        equity_curve.append([ts, mtm_equity])

        # 4. Evaluate point-in-time signal at close i for potential D+1 execution
        if not in_position and pending_entry_signal is None and (i + 1) < n:
            pit_articles = pit.articles_as_of(
                signal_category, ts, lookback_hours=lookback_hours
            )
            if pit_articles:
                n_signal_days += 1
                pending_entry_signal = {
                    "signal_date_utc": ts,
                    "article_count": len(pit_articles),
                }

    signal_metrics = _compute_metrics(
        equity_curve,
        initial_capital,
        trade_returns,
        n_signal_days=n_signal_days,
        trading_days_per_year=trading_days_per_year,
    )
    signal_metrics["strategy"] = "kg_news_signal"
    signal_metrics["label"] = f"KG Signal ({signal_category})"

    # Buy & Hold benchmark (same D+1 entry lag & cost rate)
    bh_curve: list[list[Any]] = [[all_prices[0]["observed_at_utc"], initial_capital]]
    bh_entry_price = all_prices[1]["price"]
    bh_units = (initial_capital * (1.0 - cost_rate)) / bh_entry_price
    for i in range(1, n):
        ts = all_prices[i]["observed_at_utc"]
        px = all_prices[i]["price"]
        eq = bh_units * px
        if i == n - 1:
            eq = eq * (1.0 - cost_rate)
        bh_curve.append([ts, eq])

    bh_ret_pct = ((bh_curve[-1][1] / initial_capital) - 1.0) * 100.0
    bh_metrics = _compute_metrics(
        bh_curve,
        initial_capital,
        [bh_ret_pct],
        n_signal_days=1,
        trading_days_per_year=trading_days_per_year,
    )
    bh_metrics["strategy"] = "buy_and_hold"
    bh_metrics["label"] = f"Buy & Hold ({aid})"

    params = {
        "asset_id": aid,
        "signal_category": signal_category,
        "holding_days": holding_days,
        "lookback_hours": lookback_hours,
        "transaction_cost_pct": round(float(transaction_cost_pct), 4),
        "initial_capital": round(float(initial_capital), 2),
    }
    digest = hashlib.sha256(
        json.dumps(
            {
                "params": params,
                "start": all_prices[0]["observed_at_utc"],
                "end": all_prices[-1]["observed_at_utc"],
                "n_prices": n,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:12]
    run_id = f"bt_{aid}_{signal_category}_{digest}"

    if len(trades) == 0:
        notice: str | None = (
            f"0 trades fired: no trusted-source '{signal_category}' articles were recorded "
            f"within a {int(lookback_hours)}h pre-close window across this period. "
            "Your strategy stayed 100% in cash."
        )
    elif len(trades) < min_sample_warning_trades:
        notice = (
            f"Small sample warning: only {len(trades)} simulated trade(s) fired in this 12-month "
            "window. Results are highly sensitive to individual dates and are for educational exploration only."
        )
    else:
        notice = None

    return {
        "run_id": run_id,
        "asset_id": aid,
        "status": "done",
        "params": params,
        "period": {
            "start_utc": all_prices[0]["observed_at_utc"],
            "end_utc": all_prices[-1]["observed_at_utc"],
            "n_trading_days": n,
        },
        "anti_leakage": {
            "execution_rule": "next_trading_day_D+1",
            "allow_overlapping_positions": False,
            "point_in_time_cutoff": "published_at_utc <= signal_close_utc",
            "lookback_hours": lookback_hours,
        },
        "results": [signal_metrics, bh_metrics],
        "trades": trades,
        "notice": notice,
        "disclaimer": BACKTEST_DISCLAIMER,
        "fred_attribution": {"text": FRED_ATTRIBUTION_TEXT, "url": FRED_TERMS_URL},
    }
