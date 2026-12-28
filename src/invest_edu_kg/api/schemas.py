"""Pydantic v2 request schemas for /api/v1/* endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class WalletResetRequest(BaseModel):
    initial_balance: float | None = Field(
        default=None,
        gt=0,
        le=100_000_000,
        description="Optional fictional starting balance in USD.",
    )


class WalletTradeRequest(BaseModel):
    asset_id: str = Field(..., min_length=2, max_length=12, description="Asset ID (XAU or BTC).")
    side: Literal["buy", "sell"] = Field(..., description="Simulated trade side.")
    quantity: float | None = Field(default=None, gt=0, description="Asset quantity to buy/sell.")
    notional_usd: float | None = Field(
        default=None, gt=0, description="Alternative USD notional amount to buy/sell."
    )
    price_date: str | None = Field(
        default=None,
        description="Optional historical date (YYYY-MM-DD or canonical UTC). Defaults to latest stored daily close.",
    )
    origin: Literal["manual", "tip_check_prefill"] = Field(default="manual")


class ExplainRequest(BaseModel):
    movement_id: str | None = Field(default=None, description="Specific PriceMovement ID.")
    asset_id: str | None = Field(default=None, description="Asset ID when resolving by at_utc.")
    at_utc: str | None = Field(default=None, description="Canonical UTC timestamp.")
    max_events: int = Field(default=8, ge=1, le=25)
    lookback_hours: float = Field(default=24.0, ge=1.0, le=72.0)


class BacktestRequest(BaseModel):
    asset_id: str = Field(default="XAU", description="Asset ID (XAU or BTC).")
    signal_category: str = Field(
        default="central_banks_rates",
        description="News category signal from config/event_categories.yaml.",
    )
    holding_days: int = Field(default=5, ge=1, le=30, description="Holding window in trading days.")
    lookback_hours: float = Field(
        default=24.0, ge=1.0, le=72.0, description="Pre-close news lookback window in hours."
    )
    apply_transaction_cost: bool = Field(
        default=False, description="Toggle to apply transaction_cost_pct on entry and exit."
    )
    transaction_cost_pct: float = Field(
        default=0.10, ge=0.0, le=2.0, description="Per-leg transaction cost percentage when enabled."
    )
    initial_capital: float = Field(
        default=10000.0, ge=100.0, le=10_000_000.0, description="Starting fictional capital in USD."
    )


class PracticePortfolioContext(BaseModel):
    holdings_usd: float | None = Field(default=None, ge=0)
    cash_usd: float | None = Field(default=None, ge=0)


class AskContext(BaseModel):
    replay_day_index: int | None = Field(default=None, ge=0)
    practice_portfolio: PracticePortfolioContext | None = None


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    asset_id: Literal["BTC", "XAU"]
    as_of_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$", description="Replay day (YYYY-MM-DD).")
    movement_id: str | None = Field(default=None, max_length=80)
    context: AskContext | None = None


class NewsScenariosRequest(BaseModel):
    asset_id: Literal["BTC", "XAU"]
    as_of_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$", description="Replay day (YYYY-MM-DD).")
    movement_id: str | None = Field(default=None, max_length=80)
    lookback_hours: float = Field(default=72.0, ge=1.0, le=720.0)
    max_scenarios: int = Field(default=3, ge=1, le=5)


class RefreshRequest(BaseModel):
    confirm: bool = Field(
        default=False,
        description="Must be true to run the incremental refresh (which may fetch public data).",
    )
