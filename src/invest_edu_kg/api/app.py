"""FastAPI application factory for invest-edu-kg Phase 2."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from invest_edu_kg.api.schemas import (
    BacktestRequest,
    AskRequest,
    ExplainRequest,
    NewsScenariosRequest,
    RefreshRequest,
    WalletResetRequest,
    WalletTradeRequest,
)
from invest_edu_kg.backtest.engine import run_walk_forward_backtest
from invest_edu_kg.compliance import compliance_payload
from invest_edu_kg.config import (
    Settings,
    load_backtest_config,
    load_event_categories,
    load_settings,
)
from invest_edu_kg.plugins import load_enabled_plugins
from invest_edu_kg.refresh import get_data_freshness, refresh_incremental
from invest_edu_kg.services.explainer import GraphRAGExplainer
from invest_edu_kg.services.holding_periods import HoldingPeriodsService
from invest_edu_kg.services.market_context import narrative_buildup_payload
from invest_edu_kg.services.invest_lab import (
    SUPPORTED_MACRO_SERIES,
    InvestLabService,
    is_valid_date,
)
from invest_edu_kg.services.onboarding import get_onboarding_payload
from invest_edu_kg.services.portfolio import PaperPortfolioService, PortfolioError
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository
from invest_edu_kg.timeutil import now_utc

APP_VERSION = "0.3.0"
WALK_FORWARD_ASSETS = ("ALL", "XAU", "BTC")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    categories_cfg = load_event_categories(cfg.config_dir)
    backtest_cfg = load_backtest_config(cfg.config_dir)

    paper_db_path = cfg.resolved_paper_db_path().resolve()
    if paper_db_path == cfg.sqlite_path.resolve():
        raise RuntimeError(
            "Refusing to start: INVEST_EDU_KG_PAPER_DB_PATH resolves to the market database "
            "(invest_edu.db). The paper portfolio must use a separate SQLite file."
        )

    market_repo = ReadOnlyMarketRepository(cfg.sqlite_path, cfg.graph_path)
    portfolio_service = PaperPortfolioService(
        paper_db_path,
        market_repo,
        default_initial_balance=cfg.wallet_initial_balance,
        default_currency=cfg.wallet_currency,
    )
    explainer = GraphRAGExplainer(market_repo, cfg, categories_config=categories_cfg)
    invest_lab = InvestLabService(market_repo, cfg, categories_config=categories_cfg)

    def _buildup(movement_id: str) -> dict[str, Any]:
        return narrative_buildup_payload(
            market_repo, movement_id, settings=cfg, categories_config=categories_cfg
        )

    # The repository and services open SQLite read-only and read kg.json on every call, so no
    # data is cached in memory. The reload helper records each refresh so callers can confirm
    # the app now serves the refreshed files, and clears any future in-memory caches here.
    reload_state: dict[str, Any] = {"reload_count": 0, "last_reload_utc": None}
    # Phase 6B: walk-forward lab results are deterministic for a given database snapshot, so they
    # are cached per normalized asset and evicted whenever a confirmed refresh reloads state.
    walk_forward_cache: dict[str, dict[str, Any]] = {}
    holding_periods_service = HoldingPeriodsService(cfg.sqlite_path)

    def reload_cached_state() -> dict[str, Any]:
        reload_state["reload_count"] += 1
        reload_state["last_reload_utc"] = now_utc()
        cleared = len(walk_forward_cache)
        walk_forward_cache.clear()
        holding_periods_service.clear()
        invest_lab.direction_reader.clear()
        return {
            "reloaded": True,
            "reload_count": reload_state["reload_count"],
            "last_reload_utc": reload_state["last_reload_utc"],
            "graph": market_repo.graph_health(),
            "walk_forward_cache_cleared": cleared,
        }

    app = FastAPI(
        title="invest-edu-kg API",
        version=APP_VERSION,
        description=(
            "Educational beginner investment Knowledge Graph, Paper Portfolio, "
            "Deterministic GraphRAG Explorer, and Anti-Leakage Walk-Forward Backtest API."
        ),
        docs_url="/docs",
        openapi_url="/openapi.json",
    )

    @app.exception_handler(PortfolioError)
    async def handle_portfolio_error(_request: Request, exc: PortfolioError) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(HTTPException)
    async def handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            return _error_response(exc.status_code, exc.detail["code"], exc.detail.get("message", ""))
        return _error_response(exc.status_code, f"HTTP_{exc.status_code}", str(exc.detail))

    # --- Health & Status ---

    @app.get("/api/v1/health", tags=["system"])
    def health() -> dict[str, Any]:
        db_info = market_repo.db_health()
        graph_info = market_repo.graph_health()
        return {
            "status": "ok" if db_info["db_ready"] else "degraded",
            "version": APP_VERSION,
            "db_ready": db_info["db_ready"],
            "db_mode": "read_only",
            "counts": db_info["counts"],
            "graph_ready": graph_info["graph_ready"],
            "graph_nodes": graph_info["node_count"],
            "graph_edges": graph_info["edge_count"],
            "features": {
                "phase2_tip_check": cfg.enable_phase2_tip_check,
                "llm_synthesis_enabled": cfg.llm_synthesis_enabled,
            },
            "compliance": compliance_payload(),
            "time_utc": now_utc(),
        }

    @app.get("/api/v1/ingestion/status", tags=["system"])
    def ingestion_status() -> dict[str, Any]:
        return {
            "checkpoints": market_repo.get_ingestion_status(),
            "assets": market_repo.list_assets(),
            "time_utc": now_utc(),
        }

    # --- Phase 5B: data freshness and confirmed incremental refresh ---

    @app.get("/api/v1/freshness", tags=["system"])
    def freshness() -> dict[str, Any]:
        return get_data_freshness(settings=cfg)

    @app.post("/api/v1/refresh", tags=["system"])
    def refresh(req: RefreshRequest | None = None) -> Any:
        if req is None or req.confirm is not True:
            return _error_response(
                400,
                "REFRESH_NOT_CONFIRMED",
                "Refresh was not started. Send {\"confirm\": true} to fetch the missing data, "
                "relink, and rebuild the knowledge graph.",
            )
        from invest_edu_kg.services import advice

        try:
            advice.prepare_incremental_cache(cfg)
        except Exception:  # advice caching must never prevent a confirmed refresh
            pass
        try:
            result = refresh_incremental(settings=cfg, export_neo4j_files=True, backup=True)
        except Exception as exc:  # report a clean error without leaking request details
            return _error_response(500, "REFRESH_FAILED", f"Incremental refresh failed: {type(exc).__name__}.")
        reload_info = reload_cached_state()
        try:
            # Start incremental advice computation without making the refresh wait for training.
            advice._start_background(cfg)
        except Exception:
            pass
        return {
            "status": "ok",
            "confirmed": True,
            "refresh": result,
            "freshness": get_data_freshness(settings=cfg),
            "reload": reload_info,
        }

    # --- Phase 6B: walk-forward lab benchmark (read-only, cached until refresh) ---

    @app.get("/api/v1/walk-forward", tags=["walk-forward"])
    def walk_forward_benchmark(asset: str = Query(default="ALL")) -> Any:
        """Expanding-window weekly walk-forward lab evaluation for ALL, XAU or BTC (educational)."""
        from invest_edu_kg.services.walk_forward_runner import run_walk_forward_safely as run_walk_forward

        key = (asset or "ALL").strip().upper() or "ALL"
        if key not in WALK_FORWARD_ASSETS:
            return _error_response(
                400,
                "INVALID_ASSET",
                f"Unknown asset '{asset}'. Choose ALL, XAU or BTC.",
            )
        if key not in walk_forward_cache:
            try:
                walk_forward_cache[key] = run_walk_forward(cfg, asset=key)
            except Exception as exc:
                return _error_response(
                    500,
                    "WALK_FORWARD_FAILED",
                    f"Walk-forward evaluation failed: {type(exc).__name__}.",
                )
        return walk_forward_cache[key]

    # --- Tab 1: Start & Learn ---

    @app.get("/api/v1/onboarding", tags=["onboarding"])
    def onboarding() -> dict[str, Any]:
        return get_onboarding_payload()

    # --- Market & Knowledge Graph Data (Read-Only) ---

    @app.get("/api/v1/assets", tags=["market"])
    def list_assets() -> dict[str, Any]:
        return {"assets": market_repo.list_assets()}

    @app.get("/api/v1/assets/compare/indexed", tags=["market"])
    def compare_indexed() -> dict[str, Any]:
        return portfolio_service.get_indexed_comparison()

    @app.get("/api/v1/assets/{asset_id}/prices", tags=["market"])
    def asset_prices(
        asset_id: str,
        from_utc: str | None = Query(default=None, alias="from"),
        to_utc: str | None = Query(default=None, alias="to"),
        granularity: str = Query(default="1d"),
    ) -> dict[str, Any]:
        aid = asset_id.strip().upper()
        if not market_repo.get_asset(aid):
            raise HTTPException(
                status_code=404,
                detail={"code": "ASSET_NOT_FOUND", "message": f"Asset '{aid}' not found."},
            )
        prices = market_repo.get_prices(
            aid, from_utc=from_utc, to_utc=to_utc, granularity=granularity
        )
        return {"asset_id": aid, "granularity": granularity, "prices": prices}

    @app.get("/api/v1/assets/{asset_id}/movements", tags=["market"])
    def asset_movements(
        asset_id: str,
        from_utc: str | None = Query(default=None, alias="from"),
        to_utc: str | None = Query(default=None, alias="to"),
        direction: str | None = Query(default=None),
    ) -> dict[str, Any]:
        aid = asset_id.strip().upper()
        if not market_repo.get_asset(aid):
            raise HTTPException(
                status_code=404,
                detail={"code": "ASSET_NOT_FOUND", "message": f"Asset '{aid}' not found."},
            )
        movements = market_repo.list_movements(
            asset_id=aid, from_utc=from_utc, to_utc=to_utc, direction=direction
        )
        return {"asset_id": aid, "movements": movements}

    @app.get("/api/v1/movements/{movement_id}", tags=["market"])
    def movement_detail(movement_id: str) -> dict[str, Any]:
        mv = market_repo.get_movement(movement_id)
        if not mv:
            raise HTTPException(
                status_code=404,
                detail={"code": "MOVEMENT_NOT_FOUND", "message": f"Movement '{movement_id}' not found."},
            )
        articles, _ = market_repo.get_movement_linked_articles(movement_id)
        macros, _ = market_repo.get_movement_linked_macros(movement_id)
        return {
            "movement": mv,
            "linked_articles_count": len(articles),
            "linked_macros_count": len(macros),
            "narrative_buildup": _buildup(movement_id),
        }

    @app.get("/api/v1/categories", tags=["market"])
    def list_categories() -> dict[str, Any]:
        counts = market_repo.list_category_counts()
        cats_cfg = categories_cfg.get("categories") or {}
        items = []
        for key, spec in cats_cfg.items():
            items.append(
                {
                    "category": key,
                    "label": str(spec.get("label") or key),
                    "relevant_assets": list(spec.get("relevant_assets") or []),
                    "article_count": counts.get(key, 0),
                }
            )
        return {"categories": items}

    # --- Tab 2: Paper Portfolio (Separate SQLite DB) ---

    @app.get("/api/v1/wallet", tags=["portfolio"])
    def get_wallet() -> dict[str, Any]:
        return portfolio_service.get_portfolio()

    @app.post("/api/v1/wallet/reset", tags=["portfolio"])
    def reset_wallet(req: WalletResetRequest) -> dict[str, Any]:
        return portfolio_service.reset_portfolio(initial_balance=req.initial_balance)

    @app.post("/api/v1/wallet/trades", tags=["portfolio"])
    def create_trade(req: WalletTradeRequest) -> dict[str, Any]:
        return portfolio_service.place_trade(
            asset_id=req.asset_id,
            side=req.side,
            quantity=req.quantity,
            notional_usd=req.notional_usd,
            price_date=req.price_date,
            origin=req.origin,
        )

    @app.get("/api/v1/wallet/trades", tags=["portfolio"])
    def list_wallet_trades(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        return {"trades": portfolio_service.list_trades(limit=limit)}

    # --- Tab 3: Why Did It Move? (GraphRAG Explorer) ---

    @app.post("/api/v1/explain", tags=["graphrag"])
    def explain_movement(req: ExplainRequest) -> dict[str, Any]:
        if not req.movement_id and not (req.asset_id and req.at_utc):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "INVALID_EXPLAIN_REQUEST",
                    "message": "Provide either movement_id or both asset_id and at_utc.",
                },
            )
        payload = explainer.explain(
            movement_id=req.movement_id,
            asset_id=req.asset_id,
            at_utc=req.at_utc,
            max_events=req.max_events,
            lookback_hours=req.lookback_hours,
        )
        mv = payload.get("movement")
        payload["narrative_buildup"] = _buildup(str(mv["movement_id"])) if mv else None
        return payload

    # --- Tab 4: Test an Idea (Anti-Leakage Walk-Forward Backtest) ---

    @app.get("/api/v1/backtests/config", tags=["backtest"])
    def backtest_config() -> dict[str, Any]:
        return {
            "defaults": backtest_cfg.get("defaults") or {},
            "constraints": backtest_cfg.get("constraints") or {},
            "categories": list_categories()["categories"],
        }

    @app.post("/api/v1/backtests", tags=["backtest"])
    def run_backtest(req: BacktestRequest) -> dict[str, Any]:
        aid = req.asset_id.strip().upper()
        if not market_repo.get_asset(aid):
            raise HTTPException(
                status_code=404,
                detail={"code": "ASSET_NOT_FOUND", "message": f"Asset '{aid}' not found."},
            )
        valid_cats = set((categories_cfg.get("categories") or {}).keys())
        if req.signal_category not in valid_cats:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "INVALID_CATEGORY",
                    "message": f"Unknown signal_category '{req.signal_category}'. Valid: {sorted(valid_cats)}",
                },
            )
        effective_cost = req.transaction_cost_pct if req.apply_transaction_cost else 0.0
        min_warn = int(
            (backtest_cfg.get("defaults") or {}).get("min_sample_warning_trades", 15)
        )
        try:
            payload = run_walk_forward_backtest(
                cfg.sqlite_path,
                asset_id=aid,
                signal_category=req.signal_category,
                holding_days=req.holding_days,
                lookback_hours=req.lookback_hours,
                transaction_cost_pct=effective_cost,
                initial_capital=req.initial_capital,
                min_sample_warning_trades=min_warn,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "BACKTEST_ERROR", "message": str(exc)},
            ) from exc

        portfolio_service.save_backtest_run(
            payload["run_id"], aid, json.dumps(payload, sort_keys=True)
        )
        return payload

    @app.get("/api/v1/backtests/{run_id}", tags=["backtest"])
    def get_backtest(run_id: str) -> dict[str, Any]:
        raw = portfolio_service.get_backtest_run(run_id)
        if not raw:
            raise HTTPException(
                status_code=404,
                detail={"code": "BACKTEST_NOT_FOUND", "message": f"Backtest run '{run_id}' not found."},
            )
        return json.loads(raw)


    # --- Invest Lab Stage 2: Ask, news scenarios, macro series (read-only, anti-leakage) ---

    def _check_day(value: str | None, name: str) -> None:
        if value is not None and not is_valid_date(value):
            raise HTTPException(
                status_code=422,
                detail={"code": "INVALID_DATE", "message": f"{name} must be a valid YYYY-MM-DD date."},
            )

    @app.post("/api/v1/ask", tags=["invest-lab"])
    def invest_lab_ask(req: AskRequest) -> dict[str, Any]:
        _check_day(req.as_of_date, "as_of_date")
        question = req.question.strip()
        if not question:
            raise HTTPException(
                status_code=422,
                detail={"code": "INVALID_QUESTION", "message": "question must not be empty."},
            )
        return invest_lab.ask(
            question=question,
            asset_id=req.asset_id,
            as_of_date=req.as_of_date,
            movement_id=req.movement_id,
            context=req.context.model_dump() if req.context else None,
        )

    @app.post("/api/v1/news/scenarios", tags=["invest-lab"])
    def invest_lab_scenarios(req: NewsScenariosRequest) -> dict[str, Any]:
        _check_day(req.as_of_date, "as_of_date")
        return invest_lab.scenarios(
            asset_id=req.asset_id,
            as_of_date=req.as_of_date,
            movement_id=req.movement_id,
            lookback_hours=req.lookback_hours,
            max_scenarios=req.max_scenarios,
        )

    def _macro_response(
        series_id: str | None,
        from_date: str | None,
        to_date: str | None,
        as_of: str | None,
    ) -> dict[str, Any]:
        if not series_id:
            raise HTTPException(
                status_code=422,
                detail={"code": "MISSING_SERIES", "message": "series_id is required."},
            )
        sid = series_id.strip().upper()
        if sid not in SUPPORTED_MACRO_SERIES:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "SERIES_NOT_FOUND",
                    "message": f"Unknown macro series '{sid}'. Supported: {', '.join(SUPPORTED_MACRO_SERIES)}.",
                },
            )
        _check_day(from_date, "from")
        _check_day(to_date, "to")
        _check_day(as_of, "as_of")
        if from_date and to_date and from_date > to_date:
            raise HTTPException(
                status_code=422,
                detail={"code": "INVALID_RANGE", "message": "from must be on or before to."},
            )
        return invest_lab.macro_series(sid, from_date=from_date, to_date=to_date, as_of=as_of)

    @app.get("/api/v1/macro", tags=["invest-lab"])
    def macro_series_query(
        series_id: str | None = Query(default=None),
        from_date: str | None = Query(default=None, alias="from"),
        to_date: str | None = Query(default=None, alias="to"),
        as_of: str | None = Query(default=None),
    ) -> dict[str, Any]:
        return _macro_response(series_id, from_date, to_date, as_of)

    @app.get("/api/v1/macro/{series_id}", tags=["invest-lab"])
    def macro_series_path(
        series_id: str,
        from_date: str | None = Query(default=None, alias="from"),
        to_date: str | None = Query(default=None, alias="to"),
        as_of: str | None = Query(default=None),
    ) -> dict[str, Any]:
        return _macro_response(series_id, from_date, to_date, as_of)

    # --- Optional Phase 2 Plugins (disabled by default) ---
    for plugin in load_enabled_plugins(enable_tip_check=cfg.enable_phase2_tip_check):
        app.include_router(plugin.router(), prefix="/api/v1")

    # --- Daily agent advice and its track record (read-only, served from data/cache/advice) ---

    def _check_advice_day(value: str | None, name: str) -> str | None:
        if value is None or not str(value).strip():
            return None
        text = str(value).strip()
        if not is_valid_date(text):
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_DATE", "message": f"{name} must be a date in YYYY-MM-DD format."},
            )
        return text[:10]

    @app.get("/api/v1/advice/daily", tags=["advice"])
    def advice_daily(
        start: str | None = Query(default=None),
        end: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """Point-in-time daily advice (Buy / Sell / Wait) for BTC and Gold, per calendar day."""
        from datetime import date as _date

        from invest_edu_kg.services import advice

        s = _check_advice_day(start, "start")
        e = _check_advice_day(end, "end")
        if s and e:
            if s > e:
                return _error_response(400, "INVALID_RANGE", "start must not be after end.")
            if (_date.fromisoformat(e) - _date.fromisoformat(s)).days > 1500:
                return _error_response(400, "INVALID_RANGE", "The requested range is too long.")
        return advice.daily_advice(cfg, s, e)

    @app.get("/api/v1/advice/track-record", tags=["advice"])
    def advice_track_record(asset: str = Query(default="BTC")) -> Any:
        """How the daily advice would have worked: counts, hit rate, follow-advice vs buy & hold."""
        from invest_edu_kg.services import advice

        key = (asset or "BTC").strip().upper()
        if key not in advice.ADVICE_ASSETS:
            return _error_response(400, "INVALID_ASSET", f"Unknown asset '{asset}'. Choose BTC or XAU.")
        return advice.track_record(cfg, key)

    @app.get("/api/v1/learn/holding-periods", tags=["learn"])
    def learn_holding_periods() -> Any:
        """Read-only rolling holding-period statistics for Bitcoin and Gold."""
        try:
            return holding_periods_service.get()
        except (FileNotFoundError, sqlite3.Error):
            return _error_response(503, "PRICES_UNAVAILABLE", "Stored price data is not available.")

    # --- Static Web UI (mounted last) ---
    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")

    app.state.settings = cfg
    app.state.market_repo = market_repo
    app.state.reload_cached_state = reload_cached_state
    app.state.reload_state = reload_state
    app.state.walk_forward_cache = walk_forward_cache
    return app
