"""Local stdio MCP server for Invest Lab (Phase 5B).

Start with:
    invest-lab-mcp
    python -m invest_edu_kg.mcp_server

Seven tools are exposed. All market/KG reads are read-only against invest_edu.db and kg.json.
The practice portfolio writes only to the separate paper_portfolio.db. No external API is
called unless refresh_data(confirm=True) is explicitly requested.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from typing import Any

from mcp.server.fastmcp import FastMCP

from invest_edu_kg.config import Settings, load_event_categories, load_settings
from invest_edu_kg.refresh import get_data_freshness, refresh_incremental
from invest_edu_kg.services.invest_lab import InvestLabService, is_valid_date
from invest_edu_kg.services.market_context import get_day_context, get_temporal_subgraph
from invest_edu_kg.services.portfolio import PaperPortfolioService, PortfolioError
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository

SERVER_NAME = "invest-lab"
TOOL_NAMES = (
    "get_data_freshness",
    "refresh_data",
    "get_day_context",
    "get_temporal_subgraph",
    "ask_market_context",
    "practice_portfolio",
    "get_walk_forward_benchmark",
)
WALK_FORWARD_ASSETS = ("ALL", "XAU", "BTC")
PORTFOLIO_ACTIONS = ("summary", "buy", "sell", "reset")

CONFIRM_MESSAGE = (
    "Refresh was not started and nothing was fetched. Call refresh_data with confirm=true "
    "to fetch the missing data, relink, and rebuild the knowledge graph."
)


def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"status": "error", "code": code, "message": message, **extra}


class InvestLabTools:
    """Service wiring shared by the MCP tools (injectable Settings for tests)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        cfg = self.settings
        paper = cfg.resolved_paper_db_path().resolve()
        if paper == cfg.sqlite_path.resolve():
            raise RuntimeError(
                "Refusing to start: the paper portfolio database resolves to the market database "
                "(invest_edu.db). Set INVEST_EDU_KG_PAPER_DB_PATH to a separate file."
            )
        try:
            self.categories_config: dict[str, Any] | None = load_event_categories(cfg.config_dir)
        except Exception:
            self.categories_config = None
        self.repo = ReadOnlyMarketRepository(cfg.sqlite_path, cfg.graph_path)
        # Deterministic GraphRAG only: the MCP Q&A never calls an external LLM.
        self.invest_lab = InvestLabService(
            self.repo, replace(cfg, llm_synthesis_enabled=False), categories_config=self.categories_config
        )
        self._portfolio: PaperPortfolioService | None = None
        # Walk-forward results are deterministic for one database snapshot: cache per normalized
        # asset and drop the cache after a successful confirmed refresh.
        self._walk_forward_cache: dict[str, dict[str, Any]] = {}

    @property
    def portfolio(self) -> PaperPortfolioService:
        if self._portfolio is None:
            cfg = self.settings
            self._portfolio = PaperPortfolioService(
                cfg.resolved_paper_db_path().resolve(),
                self.repo,
                default_initial_balance=cfg.wallet_initial_balance,
                default_currency=cfg.wallet_currency,
            )
        return self._portfolio

    # --- tools ---

    def get_data_freshness(self) -> dict[str, Any]:
        return get_data_freshness(settings=self.settings)

    def refresh_data(self, confirm: bool = False) -> dict[str, Any]:
        if confirm is not True:
            return {
                "status": "confirmation_required",
                "confirmed": False,
                "refreshed": False,
                "message": CONFIRM_MESSAGE,
                "freshness": get_data_freshness(settings=self.settings),
            }
        try:
            result = refresh_incremental(settings=self.settings, export_neo4j_files=True, backup=True)
        except Exception as exc:
            return _error("REFRESH_FAILED", f"Incremental refresh failed: {type(exc).__name__}.")
        self._walk_forward_cache.clear()
        return {
            "status": "ok",
            "confirmed": True,
            "refreshed": True,
            "refresh": result,
            "freshness": get_data_freshness(settings=self.settings),
        }

    def get_day_context(self, asset_id: str, date: str) -> dict[str, Any]:
        try:
            return get_day_context(
                self.repo, self.invest_lab, self.settings,
                asset_id=asset_id, day=date, categories_config=self.categories_config,
            )
        except Exception as exc:
            return _error("DAY_CONTEXT_FAILED", f"Could not build the day context: {type(exc).__name__}.")

    def get_temporal_subgraph(self, movement_id: str) -> dict[str, Any]:
        mid = (movement_id or "").strip()
        if not mid:
            return _error("INVALID_MOVEMENT_ID", "movement_id must not be empty.")
        try:
            return get_temporal_subgraph(
                self.repo, self.settings, movement_id=mid, categories_config=self.categories_config
            )
        except Exception as exc:
            return _error("SUBGRAPH_FAILED", f"Could not build the subgraph: {type(exc).__name__}.")

    def ask_market_context(self, asset_id: str, date: str, question: str) -> dict[str, Any]:
        aid = (asset_id or "").strip().upper()
        if aid not in ("BTC", "XAU"):
            return _error("ASSET_NOT_FOUND", f"Unsupported asset '{asset_id}'. Choose BTC or XAU.")
        if not is_valid_date(date):
            return _error("INVALID_DATE", "date must be a valid YYYY-MM-DD date.")
        q = (question or "").strip()
        if not q:
            return _error("INVALID_QUESTION", "question must not be empty.")
        if len(q) > 1000:
            return _error("INVALID_QUESTION", "question must be at most 1000 characters.")
        try:
            return self.invest_lab.ask(question=q, asset_id=aid, as_of_date=date)
        except Exception as exc:
            return _error("ASK_FAILED", f"Could not answer: {type(exc).__name__}.")

    def practice_portfolio(
        self,
        action: str = "summary",
        asset_id: str | None = None,
        amount_usd: float | None = None,
        date: str | None = None,
    ) -> dict[str, Any]:
        act = (action or "summary").strip().lower()
        if act not in PORTFOLIO_ACTIONS:
            return _error(
                "INVALID_ACTION",
                f"Unknown action '{action}'. Use one of: {', '.join(PORTFOLIO_ACTIONS)}.",
                portfolio=None,
            )
        if date is not None and str(date).strip() and not is_valid_date(str(date).strip()):
            return _error("INVALID_DATE", "date must be a valid YYYY-MM-DD date.")
        try:
            if act == "summary":
                portfolio = self.portfolio.get_portfolio()
            elif act == "reset":
                portfolio = self.portfolio.reset_portfolio(initial_balance=amount_usd)
            else:
                if not asset_id:
                    return _error("MISSING_ASSET", f"asset_id (BTC or XAU) is required for '{act}'.")
                if amount_usd is None:
                    return _error("MISSING_AMOUNT", f"amount_usd (USD notional) is required for '{act}'.")
                try:
                    amount = float(amount_usd)
                except (TypeError, ValueError):
                    return _error("INVALID_AMOUNT", "amount_usd must be a positive number.")
                if not amount > 0:
                    return _error("INVALID_AMOUNT", "amount_usd must be a positive number.")
                result = self.portfolio.place_trade(
                    asset_id=asset_id,
                    side=act,
                    notional_usd=amount,
                    price_date=(str(date).strip() if date and str(date).strip() else None),
                )
                return {"status": "ok", "action": act, "simulated": True, **(
                    result if isinstance(result, dict) else {"result": result}
                )}
        except PortfolioError as exc:
            return _error(exc.code, exc.message)
        except Exception as exc:
            return _error("PORTFOLIO_FAILED", f"Practice portfolio action failed: {type(exc).__name__}.")
        return {"status": "ok", "action": act, "simulated": True, "portfolio": portfolio}


    def get_walk_forward_benchmark(self, asset: str = "ALL") -> dict[str, Any]:
        from invest_edu_kg.services.walk_forward_runner import run_walk_forward_safely as run_walk_forward

        key = (asset or "ALL").strip().upper() or "ALL"
        if key not in WALK_FORWARD_ASSETS:
            return _error("INVALID_ASSET", f"Unknown asset '{asset}'. Choose ALL, XAU or BTC.")
        cached = self._walk_forward_cache.get(key)
        if cached is not None:
            return cached
        try:
            result = run_walk_forward(self.settings, asset=key)
        except Exception as exc:
            return _error(
                "WALK_FORWARD_FAILED",
                f"Walk-forward evaluation failed: {type(exc).__name__}.",
            )
        self._walk_forward_cache[key] = result
        return result

def create_mcp_server(settings: Settings | None = None) -> FastMCP:
    """Build the FastMCP server with the seven Invest Lab tools."""
    tools = InvestLabTools(settings)
    server = FastMCP(SERVER_NAME)

    @server.tool(name="get_data_freshness")
    def get_data_freshness_tool() -> dict[str, Any]:
        """Report how current the local prices, news, macro data and knowledge graph are
        (latest dates per source, days_behind, is_stale, KG schema version and counts). Read-only."""
        return tools.get_data_freshness()

    @server.tool(name="refresh_data")
    def refresh_data_tool(confirm: bool = False) -> dict[str, Any]:
        """Incrementally refresh local data. With confirm=false (default) nothing is fetched and
        the current freshness is returned with a request to confirm. With confirm=true the missing
        delta per source is fetched, relinked, and kg.json is rebuilt (with backups)."""
        return tools.refresh_data(confirm=confirm)

    @server.tool(name="get_day_context")
    def get_day_context_tool(asset_id: str, date: str) -> dict[str, Any]:
        """Educational context for BTC or XAU on a day (YYYY-MM-DD): prices up to that day,
        movements, asset-relevance ranked news (Tier A/B/C) with why_it_matters, the 7-day
        narrative buildup for movements on that day, and ALFRED macro values. Strictly no data
        after the given date."""
        return tools.get_day_context(asset_id, date)

    @server.tool(name="get_temporal_subgraph")
    def get_temporal_subgraph_tool(movement_id: str) -> dict[str, Any]:
        """Mini knowledge graph of one price movement: asset, movement, 24h_immediate news,
        7d_buildup news, macro observations, cited sources, and verifiable http/https source URLs."""
        return tools.get_temporal_subgraph(movement_id)

    @server.tool(name="ask_market_context")
    def ask_market_context_tool(asset_id: str, date: str, question: str) -> dict[str, Any]:
        """Answer a beginner question about BTC or XAU with deterministic, graph-grounded context
        as of a day (YYYY-MM-DD), including historical frequencies (not guarantees) and citations.
        Educational only; never investment advice."""
        return tools.ask_market_context(asset_id, date, question)

    @server.tool(name="practice_portfolio")
    def practice_portfolio_tool(
        action: str = "summary",
        asset_id: str | None = None,
        amount_usd: float | None = None,
        date: str | None = None,
    ) -> dict[str, Any]:
        """Simulated $10,000 practice portfolio. action: summary (wallet, positions, Learning
        Coach), buy or sell (asset_id BTC/XAU and amount_usd required; optional historical date),
        or reset (optional amount_usd as the new starting balance). Fictional money only."""
        return tools.practice_portfolio(action, asset_id, amount_usd, date)

    @server.tool(name="get_walk_forward_benchmark")
    def get_walk_forward_benchmark_tool(asset: str = "ALL") -> dict[str, Any]:
        """Expanding-window weekly walk-forward lab benchmark for ALL (default), XAU or BTC:
        out-of-sample metrics for the 7-day high-volatility and direction targets versus a naive
        baseline, the latest 7-day holdout fold, and feature importance. Read-only and
        deterministic. Educational benchmark only; never a forecast or trading signal."""
        return tools.get_walk_forward_benchmark(asset)

    server.invest_lab_tools = tools  # type: ignore[attr-defined]
    return server


mcp = create_mcp_server()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help") for a in args):
        print(
            "invest-lab-mcp: local stdio MCP server for Invest Lab.\n"
            "Usage: invest-lab-mcp   (or: python -m invest_edu_kg.mcp_server)\n"
            "Tools: " + ", ".join(TOOL_NAMES)
        )
        return 0
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
