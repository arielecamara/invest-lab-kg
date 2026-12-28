"""Phase 3 fixes and educational upgrade: redaction, last-day backtest skip, DB path guard,
LLM citation requirement, 5-step learning path, Learning Coach, and UI URL validation."""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.backtest.engine import run_walk_forward_backtest
from invest_edu_kg.config import Settings, find_project_root
from invest_edu_kg.ingestion.fred import ingest_fred_macro, redact_api_key
from invest_edu_kg.services.explainer import GraphRAGExplainer
from invest_edu_kg.services.portfolio import PaperPortfolioService, build_learning_coach
from invest_edu_kg.storage.db import init_db, session
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository

WEB = find_project_root() / "src" / "invest_edu_kg" / "web"
FAKE_KEY = "fake0test0key0not0real"


def _settings(tmp_path: Path, market_db: Path, paper_db: Path) -> Settings:
    root = find_project_root()
    graph = tmp_path / "kg.json"
    if not graph.exists():
        graph.write_text('{"nodes": [], "links": []}', encoding="utf-8")
    return Settings(
        project_root=root,
        config_dir=root / "config",
        data_dir=tmp_path,
        sqlite_path=market_db,
        paper_portfolio_db_path=paper_db,
        cache_dir=tmp_path / "cache",
        graph_path=graph,
        neo4j_export_dir=tmp_path / "neo4j",
        coingecko_demo_api_key=None,
        fred_api_key=None,
    )


def _seed_prices(db: Path, xau: list[float], btc: list[float] | None = None) -> None:
    init_db(db)
    btc = btc or [80000.0 + 100.0 * i for i in range(len(xau))]
    with session(db) as conn:
        conn.execute(
            """INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source, description)
               VALUES ('XAU', 'Gold', 'commodity', 'USD', 'test', 'Gold'),
                      ('BTC', 'Bitcoin', 'crypto', 'USD', 'test', 'Bitcoin')"""
        )
        conn.execute(
            """INSERT INTO sources (source_id, source_type, publisher, trust_tier, title, url, published_at_utc, retrieved_at_utc)
               VALUES ('src_px', 'price_provider', 'test', 1, 'Prices', 'https://example.org', NULL, '2026-01-01T00:00:00Z')"""
        )
        for i, (xp, bp) in enumerate(zip(xau, btc), start=1):
            ts = f"2026-01-{i:02d}T23:59:59Z"
            for aid, px in (("XAU", xp), ("BTC", bp)):
                conn.execute(
                    """INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc)
                       VALUES (?, ?, '1d', ?, 'USD', 'src_px', '2026-02-01T00:00:00Z')""",
                    (aid, ts, px),
                )


def _add_inflation_article(db: Path, day: int) -> None:
    with session(db) as conn:
        conn.execute(
            """INSERT INTO sources (source_id, source_type, publisher, trust_tier, title, url, published_at_utc, retrieved_at_utc)
               VALUES ('src_news', 'news_article', 'reuters.com', 1, 'CPI', 'https://www.reuters.com/cpi', NULL, '2026-02-01T00:00:00Z')"""
        )
        conn.execute(
            """INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc)
               VALUES ('na_cccc3333', 'CPI inflation data released', 'inflation', ?, 'https://www.reuters.com/cpi', 'test', '2026-02-01T00:00:00Z')""",
            (f"2026-01-{day:02d}T14:00:00Z",),
        )
        conn.execute(
            "INSERT INTO article_categories (article_id, category, matched_terms) VALUES ('na_cccc3333', 'inflation', '[\"cpi\"]')"
        )


# ---------------------------------------------------------------------------
# FRED api_key redaction
# ---------------------------------------------------------------------------
class _FailingClient:
    def get_cached(self, **kwargs):
        params = kwargs.get("params") or {}
        url = kwargs["url"] + "?" + "&".join(f"{k}={v}" for k, v in params.items())
        raise RuntimeError(f"Server error '500' for url '{url}'")


def test_redact_api_key_helper() -> None:
    text = f"GET https://api.stlouisfed.org/fred/series/observations?series_id=DFF&api_key={FAKE_KEY}&file_type=json failed"
    out = redact_api_key(text)
    assert FAKE_KEY not in out
    assert "api_key=[REDACTED]&file_type=json" in out
    assert redact_api_key("API_KEY=abc123") == "API_KEY=[REDACTED]"


def test_fred_error_note_and_result_redact_api_key(tmp_path: Path) -> None:
    db = tmp_path / "fred.db"
    init_db(db)
    macro_cfg = {"series": {"DFF": {"name": "Fed Funds"}}}
    with session(db) as conn:
        res = ingest_fred_macro(
            conn,
            _FailingClient(),
            tmp_path / "cache",
            macro_config=macro_cfg,
            api_key=FAKE_KEY,
            from_date=date(2026, 1, 1),
            to_date=date(2026, 1, 31),
        )
        notes = [r[0] for r in conn.execute("SELECT error_note FROM ingestion_checkpoints").fetchall()]
    assert res["status"] == "failed"
    assert FAKE_KEY not in res["error"]
    assert "api_key=[REDACTED]" in res["error"]
    assert notes and all(FAKE_KEY not in (n or "") for n in notes)
    assert any("api_key=[REDACTED]" in (n or "") for n in notes)


# ---------------------------------------------------------------------------
# Backtest last-day D+1 skip
# ---------------------------------------------------------------------------
def test_backtest_skips_entry_when_d_plus_1_is_final_day(tmp_path: Path) -> None:
    db = tmp_path / "bt.db"
    _seed_prices(db, [2000.0, 2010.0, 2020.0, 2030.0, 2040.0])
    _add_inflation_article(db, day=4)  # visible at close of day 4 -> D+1 entry would be day 5 (final)
    res = run_walk_forward_backtest(db, asset_id="XAU", signal_category="inflation", holding_days=3)
    assert res["trades"] == []
    assert all(t["holding_days"] > 0 for t in res["trades"])
    assert res["results"][0]["n_trades"] == 0


def test_backtest_still_trades_when_exit_day_exists(tmp_path: Path) -> None:
    db = tmp_path / "bt2.db"
    _seed_prices(db, [2000.0, 2010.0, 2020.0, 2030.0, 2040.0, 2050.0])
    _add_inflation_article(db, day=4)  # D+1 entry day 5, exit possible on day 6
    res = run_walk_forward_backtest(db, asset_id="XAU", signal_category="inflation", holding_days=3)
    assert len(res["trades"]) == 1
    assert res["trades"][0]["holding_days"] >= 1


# ---------------------------------------------------------------------------
# Paper DB == market DB guard
# ---------------------------------------------------------------------------
def test_paper_service_refuses_market_db_path(tmp_path: Path) -> None:
    db = tmp_path / "invest_edu.db"
    _seed_prices(db, [2000.0, 2010.0])
    with pytest.raises(ValueError):
        PaperPortfolioService(tmp_path / "." / "invest_edu.db", ReadOnlyMarketRepository(db))


def test_app_startup_refuses_paper_db_equal_market_db(tmp_path: Path) -> None:
    db = tmp_path / "invest_edu.db"
    _seed_prices(db, [2000.0, 2010.0])
    settings = _settings(tmp_path, db, db)
    with pytest.raises((ValueError, RuntimeError)):
        create_app(settings)


def test_app_starts_with_distinct_paper_db(tmp_path: Path) -> None:
    db = tmp_path / "invest_edu.db"
    _seed_prices(db, [2000.0, 2010.0])
    client = TestClient(create_app(_settings(tmp_path, db, tmp_path / "paper_portfolio.db")))
    assert client.get("/api/v1/health").status_code == 200


# ---------------------------------------------------------------------------
# LLM citation requirement
# ---------------------------------------------------------------------------
def test_llm_zero_citation_rejected_when_evidence_exists() -> None:
    ex = GraphRAGExplainer.__new__(GraphRAGExplainer)
    arts = {"na_aaaa1111"}
    macros = {"mo_CPIAUCSL_20260101_20260202"}
    assert ex._validate_citations("Prices rose after news.", arts, macros) is False
    assert ex._validate_citations("See na_aaaa1111 for context.", arts, macros) is True
    assert ex._validate_citations("See mo_CPIAUCSL_20260101_20260202.", arts, macros) is True
    assert ex._validate_citations("See na_deadbeef.", arts, macros) is False
    # No retrieved evidence: nothing to cite, text without IDs stays valid.
    assert ex._validate_citations("No evidence was recorded.", set(), set()) is True


def test_llm_synthesis_zero_citations_falls_back(monkeypatch, tmp_path: Path) -> None:
    import httpx

    db = tmp_path / "invest_edu.db"
    _seed_prices(db, [2000.0, 2010.0])
    settings = dataclasses.replace(
        _settings(tmp_path, db, tmp_path / "paper.db"),
        llm_synthesis_enabled=True,
        llm_provider="test",
        llm_model="test-model",
        llm_api_key="fake-llm-key",
        llm_api_base="http://127.0.0.1:9/v1",
    )

    class _Resp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": "An uncited rewrite with no IDs."}}]}

    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp())
    ex = GraphRAGExplainer(ReadOnlyMarketRepository(db), settings)
    payload = {
        "movement": {"movement_id": "pm_x"},
        "events": [{"article_id": "na_aaaa1111", "title": "t", "categories": [], "publisher": "p",
                     "published_at_utc": "2026-01-01T00:00:00Z", "lag_hours": 1.0}],
        "macro_context": [],
    }
    assert ex._try_llm_synthesis(payload) is None


# ---------------------------------------------------------------------------
# Onboarding 5-step path + Learning Coach + UI
# ---------------------------------------------------------------------------

def _client(tmp_path: Path) -> TestClient:
    db = tmp_path / "invest_edu.db"
    _seed_prices(db, [2000.0, 2100.0, 2200.0, 2300.0])
    return TestClient(create_app(_settings(tmp_path, db, tmp_path / "paper_portfolio.db")))


def test_onboarding_five_step_learning_path(tmp_path: Path) -> None:
    data = _client(tmp_path).get("/api/v1/onboarding").json()
    steps = data["steps"]
    assert len(steps) == 5
    titles = [s["title"] for s in steps]
    assert "What Is Investing?" in titles[0]
    assert "Why Invest?" in titles[1]
    assert "What Matters When Investing?" in titles[2]
    assert "How Investing Works" in titles[3]
    assert "Guided Practice" in titles[4]
    assert steps[4]["action_tab"] == "portfolio"
    blob = str(data)
    for token in ("CPIAUCSL", "DFF", "DTWEXBGS", "EUR/USD", "planned future extension", "liquidity",
                  "diversification", "spread", "not tax advice", "FOMO", "panic", "causation",
                  "Hypothetical mathematical illustration"):
        assert token.lower() in blob.lower(), token
    assert "influencer" not in blob.lower()
    assert len(data["glossary"]) == 5
    assert "educational_boundary" in data


def _states(wallet: dict) -> set[str]:
    return set(wallet["learning_coach"]["active_states"])


def test_learning_coach_states(tmp_path: Path) -> None:
    c = _client(tmp_path)
    w = c.post("/api/v1/wallet/reset", json={"initial_balance": 10000.0}).json()
    assert _states(w) == {"before_first_trade"}

    # Small BTC buy: first buy note, single asset -> concentration.
    r = c.post("/api/v1/wallet/trades", json={"asset_id": "BTC", "side": "buy", "notional_usd": 1000.0}).json()
    st = _states(r["portfolio"])
    assert "first_buy_average_entry" in st and "concentration_risk" in st

    # Add Gold -> both assets.
    r = c.post("/api/v1/wallet/trades", json={"asset_id": "XAU", "side": "buy", "notional_usd": 1000.0}).json()
    assert "both_assets_volatility_contrast" in _states(r["portfolio"])

    # Deploy > 90%.
    r = c.post("/api/v1/wallet/trades", json={"asset_id": "XAU", "side": "buy", "notional_usd": 7500.0}).json()
    assert "high_deployment_cash_buffer" in _states(r["portfolio"])

    # Sell -> realized vs unrealized.
    r = c.post("/api/v1/wallet/trades", json={"asset_id": "BTC", "side": "sell", "quantity": 0.001}).json()
    assert "sell_realized_vs_unrealized" in _states(r["portfolio"])

    coach_text = str(c.get("/api/v1/wallet").json()["learning_coach"]).lower()
    assert "never advises" in coach_text
    for bad in ("you should buy", "you should sell", "we recommend"):
        assert bad not in coach_text

    w = c.post("/api/v1/wallet/reset", json={"initial_balance": 5000.0}).json()
    assert _states(w) == {"before_first_trade"}


def test_ui_has_learning_path_coach_and_url_validator() -> None:
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    for token in ("learning-step-selector", "learning-prev", "learning-next", "learning-progress-bar", "learning-coach"):
        assert token in html, token
    assert "function safeHttpUrl" in js
    assert "new URL(" in js
    assert 'parsed.protocol === "http:"' in js
    assert "renderLearningCoach" in js
    assert 'href="${esc(ev.url)}"' not in js
    assert 'href="${esc(n.url)}"' not in js
    assert "influencer" not in (html + js).lower()


def test_docs_and_gitignore_cleanup() -> None:
    root = find_project_root()
    docs = [root / "README.md", root / "docs" / "data_audit.md"]
    # docs/architecture.md is internal-only and excluded from public releases.
    internal_only = {(root / "docs" / "architecture.md").resolve()}
    docs += sorted(p for p in (root / "docs").rglob("*.md") if p.resolve() not in internal_only)
    checked: set[Path] = set()
    for path in docs:
        if not path.is_file() or path.resolve() in checked:
            continue
        checked.add(path.resolve())
        text = path.read_text(encoding="utf-8").lower()
        rel = path.relative_to(root).as_posix()
        for needle in ("c:\\users\\", "@gmail.com", "/workspace/"):
            assert needle not in text, f"{rel} contains {needle!r}"
    gi = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    for pat in ("*.sqlite", "*.sqlite3", "*.pem", "*.key"):
        assert pat in gi
