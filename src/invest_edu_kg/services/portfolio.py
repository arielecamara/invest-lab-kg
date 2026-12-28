"""Simulated Paper Portfolio service stored in a separate SQLite DB (zero contention with invest_edu.db)."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from invest_edu_kg.compliance import EDUCATIONAL_DISCLAIMER
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository
from invest_edu_kg.timeutil import date_to_daily_close_utc, is_canonical_utc, now_utc

PAPER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS paper_accounts (
  account_id      TEXT PRIMARY KEY,
  initial_balance REAL NOT NULL CHECK (initial_balance > 0),
  cash_balance    REAL NOT NULL CHECK (cash_balance >= 0),
  realized_pnl    REAL NOT NULL DEFAULT 0.0,
  currency        TEXT NOT NULL DEFAULT 'USD',
  created_at_utc  TEXT NOT NULL,
  reset_at_utc    TEXT
);

CREATE TABLE IF NOT EXISTS paper_positions (
  account_id TEXT NOT NULL REFERENCES paper_accounts(account_id) ON DELETE CASCADE,
  asset_id   TEXT NOT NULL,
  quantity   REAL NOT NULL CHECK (quantity >= 0),
  avg_cost   REAL NOT NULL CHECK (avg_cost >= 0),
  PRIMARY KEY (account_id, asset_id)
);

CREATE TABLE IF NOT EXISTS paper_trades (
  trade_id              INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id            TEXT NOT NULL REFERENCES paper_accounts(account_id) ON DELETE CASCADE,
  asset_id              TEXT NOT NULL,
  side                  TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
  quantity              REAL NOT NULL CHECK (quantity > 0),
  price                 REAL NOT NULL CHECK (price > 0),
  price_observed_at_utc TEXT NOT NULL,
  notional              REAL NOT NULL,
  realized_pnl          REAL NOT NULL DEFAULT 0.0,
  cash_after            REAL NOT NULL,
  executed_at_utc       TEXT NOT NULL,
  origin                TEXT NOT NULL DEFAULT 'manual'
);

CREATE TABLE IF NOT EXISTS backtest_history (
  run_id         TEXT PRIMARY KEY,
  asset_id       TEXT NOT NULL,
  created_at_utc TEXT NOT NULL,
  payload_json   TEXT NOT NULL
);
"""


def build_learning_coach(
    portfolio: dict[str, Any],
    *,
    has_sell_trade: bool,
) -> dict[str, Any]:
    """Build the educational Learning Coach panel for the current simulated portfolio state.

    Strictly educational: the notes explain concepts and never advise what to buy, sell, or hold.
    """
    trade_count = int(portfolio.get("trade_count") or 0)
    positions = [p for p in portfolio.get("positions") or [] if float(p.get("quantity") or 0) > 0]
    held = {str(p["asset_id"]) for p in positions}
    holdings_value = float(portfolio.get("holdings_value") or 0.0)
    total_value = float(portfolio.get("total_value") or 0.0)
    cash = float(portfolio.get("cash_balance") or 0.0)

    notes: list[dict[str, Any]] = []

    if trade_count == 0:
        notes.append(
            {
                "state_id": "before_first_trade",
                "title": "Getting started with your simulated balance",
                "text": (
                    "You have not placed any simulated trades yet, so your fictional balance is entirely in cash. "
                    "A good first exercise is to pick an asset (Gold XAU or Bitcoin BTC), look at its 12-month price "
                    "history in the comparison chart below, and try a small simulated BUY to see how quantity, "
                    "price, and cash interact. Nothing here uses real money."
                ),
            }
        )
    else:
        buy_positions = positions
        if buy_positions:
            entries = ", ".join(
                f"{p['asset_id']} average entry price {float(p['avg_cost']):,.2f}" for p in buy_positions
            )
            notes.append(
                {
                    "state_id": "first_buy_average_entry",
                    "title": "Cost basis and average entry price",
                    "text": (
                        f"Your current holdings: {entries}. The average entry price (cost basis per unit) is the "
                        "total simulated amount paid for an asset divided by the units held. Each additional BUY "
                        "recalculates it as a weighted average. Unrealized profit or loss compares the latest price "
                        "with this average entry price."
                    ),
                }
            )
        elif has_sell_trade:
            notes.append(
                {
                    "state_id": "first_buy_average_entry",
                    "title": "Cost basis and average entry price",
                    "text": (
                        "You currently hold no assets. When you hold an asset, its average entry price (cost basis "
                        "per unit) is the total simulated amount paid divided by the units held, recalculated as a "
                        "weighted average after each additional BUY."
                    ),
                }
            )

        concentrated: list[str] = []
        for pos in positions:
            mv = float(pos.get("market_value") or 0.0)
            share_holdings = (mv / holdings_value) if holdings_value > 0 else 0.0
            share_total = (mv / total_value) if total_value > 0 else 0.0
            if share_holdings > 0.70 or share_total > 0.70:
                concentrated.append(
                    f"{pos['asset_id']} ({share_holdings * 100.0:.1f}% of invested holdings, "
                    f"{share_total * 100.0:.1f}% of total portfolio value)"
                )
        if concentrated:
            notes.append(
                {
                    "state_id": "concentration_risk",
                    "title": "Concentration risk vs. diversification",
                    "text": (
                        "One asset makes up more than 70% of your simulated holdings: "
                        + "; ".join(concentrated)
                        + ". Concentration means a large share of value depends on a single asset, so its price "
                        "swings strongly affect the whole portfolio. Diversification spreads value across different "
                        "assets so that a fall in one has a smaller effect. Diversification reduces concentration "
                        "risk but does not remove market risk."
                    ),
                }
            )

        if "BTC" in held and "XAU" in held:
            notes.append(
                {
                    "state_id": "both_assets_volatility_contrast",
                    "title": "Volatility contrast: Gold (XAU) and Bitcoin (BTC)",
                    "text": (
                        "You currently hold both Gold (XAU) and Bitcoin (BTC). Gold is a commodity that has "
                        "historically shown lower daily volatility, while Bitcoin is a crypto asset that has "
                        "historically shown much larger daily swings. Holding both in a simulation illustrates how "
                        "assets with different volatility profiles contribute differently to overall portfolio swings."
                    ),
                }
            )

        if has_sell_trade:
            notes.append(
                {
                    "state_id": "sell_realized_vs_unrealized",
                    "title": "Realized vs. unrealized profit and loss",
                    "text": (
                        f"You have placed at least one simulated SELL. Realized profit or loss is locked in when "
                        f"units are sold: it is the difference between the sell price and the average entry price, "
                        f"times the units sold (total realized so far: {float(portfolio.get('realized_pnl') or 0.0):,.2f}). "
                        f"Unrealized profit or loss is a paper figure for units still held, based on the latest price "
                        f"(currently {float(portfolio.get('unrealized_pnl') or 0.0):,.2f}); it changes as prices move "
                        "and only becomes realized when those units are sold."
                    ),
                }
            )

        invested_share = (holdings_value / total_value) if total_value > 0 else 0.0
        cash_share = (cash / total_value) if total_value > 0 else 0.0
        if invested_share > 0.90 and cash_share < 0.10:
            notes.append(
                {
                    "state_id": "high_deployment_cash_buffer",
                    "title": "Liquidity and the cash buffer",
                    "text": (
                        f"About {invested_share * 100.0:.1f}% of your simulated portfolio value is invested and only "
                        f"{cash_share * 100.0:.1f}% remains in cash. A cash buffer is money kept uninvested that stays "
                        "liquid and is not exposed to price swings. Keeping very little cash means most of the "
                        "portfolio moves with asset prices, while keeping a larger buffer reduces exposure but also "
                        "leaves more money outside the market."
                    ),
                }
            )

    primary = notes[0]["state_id"] if notes else None
    if trade_count > 0:
        for candidate in (
            "high_deployment_cash_buffer",
            "concentration_risk",
            "sell_realized_vs_unrealized",
            "both_assets_volatility_contrast",
            "first_buy_average_entry",
        ):
            if any(n["state_id"] == candidate for n in notes):
                primary = candidate
                break

    return {
        "title": "Learning Coach",
        "primary_state": primary,
        "active_states": [n["state_id"] for n in notes],
        "notes": notes,
        "educational_note": (
            "Educational explanations only. The Learning Coach never advises what to buy, sell, or hold."
        ),
    }


class PortfolioError(ValueError):
    """Domain validation error for simulated portfolio operations."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class PaperPortfolioService:
    """Manages fictional paper-trading state in its own SQLite file."""

    def __init__(
        self,
        paper_db_path: Path,
        market_repo: ReadOnlyMarketRepository,
        *,
        default_initial_balance: float = 10000.0,
        default_currency: str = "USD",
    ) -> None:
        self.paper_db_path = paper_db_path.resolve()
        self.market_repo = market_repo
        market_db_path = getattr(market_repo, "db_path", None)
        if market_db_path is not None and Path(market_db_path).resolve() == self.paper_db_path:
            raise ValueError(
                "Paper portfolio database path must be different from the read-only market "
                "database path (invest_edu.db). Set INVEST_EDU_KG_PAPER_DB_PATH to a separate file."
            )
        self.default_initial_balance = float(default_initial_balance)
        self.default_currency = default_currency
        self._init_schema()

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        self.paper_db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.paper_db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._session() as conn:
            conn.executescript(PAPER_SCHEMA_SQL)

    def _ensure_account(self, conn: sqlite3.Connection, account_id: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM paper_accounts WHERE account_id = ?", (account_id,)
        ).fetchone()
        if row is None:
            now = now_utc()
            conn.execute(
                """
                INSERT OR IGNORE INTO paper_accounts
                    (account_id, initial_balance, cash_balance, realized_pnl, currency, created_at_utc, reset_at_utc)
                VALUES (?, ?, ?, 0.0, ?, ?, NULL)
                """,
                (
                    account_id,
                    self.default_initial_balance,
                    self.default_initial_balance,
                    self.default_currency,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM paper_accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
        assert row is not None
        return row

    def reset_portfolio(
        self,
        *,
        initial_balance: float | None = None,
        account_id: str = "default",
    ) -> dict[str, Any]:
        balance = (
            float(initial_balance)
            if initial_balance is not None
            else self.default_initial_balance
        )
        if balance <= 0 or balance > 100_000_000:
            raise PortfolioError(
                "INVALID_INITIAL_BALANCE",
                "Initial balance must be greater than 0 and at most 100,000,000.",
                422,
            )
        now = now_utc()
        with self._session() as conn:
            existing = conn.execute(
                "SELECT created_at_utc FROM paper_accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            created = str(existing["created_at_utc"]) if existing else now
            conn.execute("DELETE FROM paper_positions WHERE account_id = ?", (account_id,))
            conn.execute("DELETE FROM paper_trades WHERE account_id = ?", (account_id,))
            conn.execute(
                """
                INSERT INTO paper_accounts
                    (account_id, initial_balance, cash_balance, realized_pnl, currency, created_at_utc, reset_at_utc)
                VALUES (?, ?, ?, 0.0, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    initial_balance = excluded.initial_balance,
                    cash_balance = excluded.cash_balance,
                    realized_pnl = 0.0,
                    reset_at_utc = excluded.reset_at_utc
                """,
                (account_id, balance, balance, self.default_currency, created, now),
            )
        return self.get_portfolio(account_id=account_id)

    def get_portfolio(self, *, account_id: str = "default") -> dict[str, Any]:
        with self._session() as conn:
            acct = self._ensure_account(conn, account_id)
            pos_rows = conn.execute(
                """
                SELECT asset_id, quantity, avg_cost
                FROM paper_positions
                WHERE account_id = ? AND quantity > 1e-12
                ORDER BY asset_id ASC
                """,
                (account_id,),
            ).fetchall()
            trade_cnt_row = conn.execute(
                "SELECT COUNT(*) AS c FROM paper_trades WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            trade_count = int(trade_cnt_row["c"]) if trade_cnt_row else 0

        cash = float(acct["cash_balance"])
        initial = float(acct["initial_balance"])
        realized_pnl = float(acct["realized_pnl"])

        positions: list[dict[str, Any]] = []
        holdings_value = 0.0
        unrealized_pnl_total = 0.0

        for p in pos_rows:
            aid = str(p["asset_id"])
            qty = float(p["quantity"])
            avg_cost = float(p["avg_cost"])
            latest = self.market_repo.get_latest_price(aid)
            latest_price = float(latest["price"]) if latest else avg_cost
            latest_at = str(latest["observed_at_utc"]) if latest else None
            mkt_val = qty * latest_price
            cost_basis = qty * avg_cost
            unrealized = mkt_val - cost_basis
            unrealized_pct = (unrealized / cost_basis * 100.0) if cost_basis > 0 else 0.0
            holdings_value += mkt_val
            unrealized_pnl_total += unrealized
            positions.append(
                {
                    "asset_id": aid,
                    "quantity": round(qty, 8),
                    "avg_cost": round(avg_cost, 4),
                    "latest_price": round(latest_price, 4),
                    "latest_price_at_utc": latest_at,
                    "cost_basis": round(cost_basis, 2),
                    "market_value": round(mkt_val, 2),
                    "unrealized_pnl": round(unrealized, 2),
                    "unrealized_pnl_pct": round(unrealized_pct, 2),
                }
            )

        total_value = cash + holdings_value
        total_pnl = total_value - initial
        total_return_pct = (total_pnl / initial * 100.0) if initial > 0 else 0.0

        allocation: list[dict[str, Any]] = [
            {
                "label": "Cash (USD)",
                "key": "CASH",
                "value": round(cash, 2),
                "pct": round((cash / total_value * 100.0) if total_value > 0 else 100.0, 2),
            }
        ]
        for pos in positions:
            allocation.append(
                {
                    "label": pos["asset_id"],
                    "key": pos["asset_id"],
                    "value": pos["market_value"],
                    "pct": round(
                        (pos["market_value"] / total_value * 100.0) if total_value > 0 else 0.0,
                        2,
                    ),
                }
            )

        result: dict[str, Any] = {
            "account_id": str(acct["account_id"]),
            "currency": str(acct["currency"]),
            "initial_balance": round(initial, 2),
            "cash_balance": round(cash, 2),
            "holdings_value": round(holdings_value, 2),
            "total_value": round(total_value, 2),
            "unrealized_pnl": round(unrealized_pnl_total, 2),
            "realized_pnl": round(realized_pnl, 2),
            "total_pnl": round(total_pnl, 2),
            "total_return_pct": round(total_return_pct, 2),
            "trade_count": trade_count,
            "positions": positions,
            "allocation": allocation,
            "created_at_utc": str(acct["created_at_utc"]),
            "reset_at_utc": acct["reset_at_utc"],
            "disclaimer": EDUCATIONAL_DISCLAIMER,
        }
        result["learning_coach"] = build_learning_coach(
            result, has_sell_trade=self._has_sell_trade(account_id)
        )
        return result

    def _has_sell_trade(self, account_id: str) -> bool:
        with self._session() as conn:
            row = conn.execute(
                "SELECT 1 FROM paper_trades WHERE account_id = ? AND side = 'sell' LIMIT 1",
                (account_id,),
            ).fetchone()
            return row is not None

    def place_trade(
        self,
        *,
        asset_id: str,
        side: str,
        quantity: float | None = None,
        notional_usd: float | None = None,
        price_date: str | None = None,
        origin: str = "manual",
        account_id: str = "default",
    ) -> dict[str, Any]:
        aid = asset_id.strip().upper()
        side_norm = side.strip().lower()
        if side_norm not in ("buy", "sell"):
            raise PortfolioError("INVALID_SIDE", "Trade side must be 'buy' or 'sell'.", 422)

        asset = self.market_repo.get_asset(aid)
        if not asset:
            raise PortfolioError(
                "ASSET_NOT_FOUND", f"Unsupported asset '{aid}'. Choose XAU or BTC.", 404
            )

        if price_date and price_date.strip():
            raw_date = price_date.strip()
            try:
                target_utc = raw_date if is_canonical_utc(raw_date) else date_to_daily_close_utc(raw_date)
            except ValueError as exc:
                raise PortfolioError(
                    "INVALID_PRICE_DATE",
                    "price_date must be YYYY-MM-DD or canonical UTC YYYY-MM-DDTHH:MM:SSZ.",
                    422,
                ) from exc
            price_row = self.market_repo.get_price_on_or_before(aid, target_utc)
            if not price_row:
                raise PortfolioError(
                    "PRICE_NOT_AVAILABLE",
                    f"No historical price available for {aid} on or before {raw_date}.",
                    404,
                )
        else:
            price_row = self.market_repo.get_latest_price(aid)
            if not price_row:
                raise PortfolioError(
                    "PRICE_NOT_AVAILABLE",
                    f"No price data available for {aid}.",
                    404,
                )

        exec_price = float(price_row["price"])
        price_observed_at = str(price_row["observed_at_utc"])

        if quantity is None and notional_usd is None:
            raise PortfolioError(
                "MISSING_AMOUNT",
                "Provide either quantity or notional_usd to place a simulated trade.",
                422,
            )

        if quantity is not None:
            qty = float(quantity)
            if qty <= 0:
                raise PortfolioError("INVALID_QUANTITY", "Quantity must be greater than 0.", 422)
            notional = qty * exec_price
        else:
            assert notional_usd is not None
            notional = float(notional_usd)
            if notional <= 0:
                raise PortfolioError("INVALID_NOTIONAL", "USD amount must be greater than 0.", 422)
            qty = notional / exec_price

        executed_at = now_utc()

        with self._session() as conn:
            acct = self._ensure_account(conn, account_id)
            cash = float(acct["cash_balance"])
            acct_realized = float(acct["realized_pnl"])
            pos_row = conn.execute(
                "SELECT quantity, avg_cost FROM paper_positions WHERE account_id = ? AND asset_id = ?",
                (account_id, aid),
            ).fetchone()
            cur_qty = float(pos_row["quantity"]) if pos_row else 0.0
            cur_avg = float(pos_row["avg_cost"]) if pos_row else 0.0

            trade_realized = 0.0
            if side_norm == "buy":
                if notional > cash + 1e-6:
                    raise PortfolioError(
                        "INSUFFICIENT_FUNDS",
                        f"Insufficient simulated cash: need ${notional:,.2f}, have ${cash:,.2f}.",
                        400,
                    )
                new_cash = max(0.0, cash - notional)
                new_qty = cur_qty + qty
                new_avg = ((cur_qty * cur_avg) + notional) / new_qty if new_qty > 0 else exec_price
                conn.execute(
                    """
                    INSERT INTO paper_positions (account_id, asset_id, quantity, avg_cost)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(account_id, asset_id) DO UPDATE SET
                        quantity = excluded.quantity,
                        avg_cost = excluded.avg_cost
                    """,
                    (account_id, aid, new_qty, new_avg),
                )
            else:
                if qty > cur_qty + 1e-9:
                    raise PortfolioError(
                        "INSUFFICIENT_POSITION",
                        f"Insufficient {aid} holdings: tried to sell {qty:.6f}, hold {cur_qty:.6f}.",
                        400,
                    )
                sell_qty = min(qty, cur_qty)
                notional = sell_qty * exec_price
                qty = sell_qty
                trade_realized = (exec_price - cur_avg) * sell_qty
                new_cash = cash + notional
                new_qty = max(0.0, cur_qty - sell_qty)
                if new_qty <= 1e-12:
                    conn.execute(
                        "DELETE FROM paper_positions WHERE account_id = ? AND asset_id = ?",
                        (account_id, aid),
                    )
                else:
                    conn.execute(
                        "UPDATE paper_positions SET quantity = ? WHERE account_id = ? AND asset_id = ?",
                        (new_qty, account_id, aid),
                    )

            new_realized_total = acct_realized + trade_realized
            conn.execute(
                "UPDATE paper_accounts SET cash_balance = ?, realized_pnl = ? WHERE account_id = ?",
                (new_cash, new_realized_total, account_id),
            )
            cur = conn.execute(
                """
                INSERT INTO paper_trades
                    (account_id, asset_id, side, quantity, price, price_observed_at_utc,
                     notional, realized_pnl, cash_after, executed_at_utc, origin)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    aid,
                    side_norm,
                    qty,
                    exec_price,
                    price_observed_at,
                    notional,
                    trade_realized,
                    new_cash,
                    executed_at,
                    origin,
                ),
            )
            trade_id = int(cur.lastrowid or 0)

        trade_record = {
            "trade_id": trade_id,
            "account_id": account_id,
            "asset_id": aid,
            "side": side_norm,
            "quantity": round(qty, 8),
            "price": round(exec_price, 4),
            "price_observed_at_utc": price_observed_at,
            "notional": round(notional, 2),
            "realized_pnl": round(trade_realized, 2),
            "cash_after": round(new_cash, 2),
            "executed_at_utc": executed_at,
            "origin": origin,
        }
        return {
            "trade": trade_record,
            "portfolio": self.get_portfolio(account_id=account_id),
            "disclaimer": EDUCATIONAL_DISCLAIMER,
        }

    def list_trades(self, *, account_id: str = "default", limit: int = 100) -> list[dict[str, Any]]:
        with self._session() as conn:
            self._ensure_account(conn, account_id)
            rows = conn.execute(
                """
                SELECT trade_id, account_id, asset_id, side, quantity, price,
                       price_observed_at_utc, notional, realized_pnl, cash_after,
                       executed_at_utc, origin
                FROM paper_trades
                WHERE account_id = ?
                ORDER BY trade_id DESC
                LIMIT ?
                """,
                (account_id, limit),
            ).fetchall()
            return [
                {
                    "trade_id": int(r["trade_id"]),
                    "account_id": str(r["account_id"]),
                    "asset_id": str(r["asset_id"]),
                    "side": str(r["side"]),
                    "quantity": round(float(r["quantity"]), 8),
                    "price": round(float(r["price"]), 4),
                    "price_observed_at_utc": str(r["price_observed_at_utc"]),
                    "notional": round(float(r["notional"]), 2),
                    "realized_pnl": round(float(r["realized_pnl"]), 2),
                    "cash_after": round(float(r["cash_after"]), 2),
                    "executed_at_utc": str(r["executed_at_utc"]),
                    "origin": str(r["origin"]),
                }
                for r in rows
            ]

    def get_indexed_comparison(self) -> dict[str, Any]:
        """Build 12-month indexed price comparison (base = 100) for XAU and BTC."""
        series: dict[str, list[dict[str, Any]]] = {}
        summary: dict[str, dict[str, Any]] = {}
        for aid in ("XAU", "BTC"):
            prices = self.market_repo.get_prices(aid, granularity="1d")
            if not prices:
                series[aid] = []
                continue
            base_price = prices[0]["price"]
            pts = [
                {
                    "date": p["observed_at_utc"][:10],
                    "observed_at_utc": p["observed_at_utc"],
                    "price": round(p["price"], 2),
                    "indexed": round((p["price"] / base_price) * 100.0, 2),
                }
                for p in prices
            ]
            series[aid] = pts
            summary[aid] = {
                "start_date": pts[0]["date"],
                "end_date": pts[-1]["date"],
                "start_price": pts[0]["price"],
                "end_price": pts[-1]["price"],
                "return_pct": round(((pts[-1]["price"] / base_price) - 1.0) * 100.0, 2),
                "n_points": len(pts),
            }
        return {
            "base": 100.0,
            "series": series,
            "summary": summary,
            "disclaimer": EDUCATIONAL_DISCLAIMER,
        }

    def save_backtest_run(self, run_id: str, asset_id: str, payload_json: str) -> None:
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO backtest_history (run_id, asset_id, created_at_utc, payload_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET payload_json = excluded.payload_json
                """,
                (run_id, asset_id, now_utc(), payload_json),
            )

    def get_backtest_run(self, run_id: str) -> str | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT payload_json FROM backtest_history WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            return str(row["payload_json"]) if row else None
