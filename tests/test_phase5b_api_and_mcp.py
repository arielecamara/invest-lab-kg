"""Phase 5B tests: freshness/refresh API, narrative buildup enrichment, and the stdio MCP server.

All databases live under pytest's tmp_path. refresh_incremental is always mocked, so no
external API is called. The live market DB and kg.json are never written.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.config import Settings, find_project_root
from invest_edu_kg.storage.db import init_db, session

ROOT = find_project_root()
MV = "pm_BTC_20260310"


def _settings(tmp_path: Path) -> Settings:
    graph = tmp_path / "kg.json"
    graph.write_text(
        json.dumps(
            {
                "directed": True,
                "graph": {"schema_version": "1.2"},
                "nodes": [
                    {"id": "source:src_news", "label": "Source", "publisher": "reuters.com",
                     "title": "News", "trust_tier": 1, "url": "https://www.reuters.com"},
                ],
                "links": [
                    {"source": "article:na_imm00001", "target": "source:src_news", "type": "CITED_IN"},
                ],
            }
        ),
        encoding="utf-8",
    )
    return Settings(
        project_root=ROOT,
        config_dir=ROOT / "config",
        data_dir=tmp_path,
        sqlite_path=tmp_path / "market.db",
        paper_portfolio_db_path=tmp_path / "paper.db",
        cache_dir=tmp_path / "cache",
        graph_path=graph,
        neo4j_export_dir=tmp_path / "neo4j",
        coingecko_demo_api_key=None,
        fred_api_key=None,
        llm_synthesis_enabled=False,
    )


def _article(conn, aid, title, cat, published, url=None):
    conn.execute(
        """INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc)
           VALUES (?, ?, ?, ?, ?, 'test', '2026-04-01T00:00:00Z')""",
        (aid, title, cat, published, url or f"https://www.reuters.com/{aid}"),
    )
    conn.execute("INSERT INTO article_categories (article_id, category, matched_terms) VALUES (?, ?, '[]')", (aid, cat))
    conn.execute("INSERT INTO article_sources (article_id, source_id) VALUES (?, 'src_news')", (aid,))


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    s = _settings(tmp_path)
    init_db(s.sqlite_path)
    with session(s.sqlite_path) as conn:
        conn.execute(
            """INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source, description)
               VALUES ('XAU', 'Gold', 'commodity', 'USD', 'test', 'Gold'),
                      ('BTC', 'Bitcoin', 'crypto', 'USD', 'test', 'Bitcoin')"""
        )
        conn.execute(
            """INSERT INTO sources (source_id, source_type, publisher, trust_tier, title, url, published_at_utc, retrieved_at_utc)
               VALUES ('src_px', 'price_provider', 'test', 1, 'Prices', 'https://example.org', NULL, '2026-04-01T00:00:00Z'),
                      ('src_news', 'news_article', 'reuters.com', 1, 'News', 'https://www.reuters.com', NULL, '2026-04-01T00:00:00Z'),
                      ('src_fred', 'macro_provider', 'FRED', 1, 'FRED', 'https://fred.stlouisfed.org', NULL, '2026-04-01T00:00:00Z')"""
        )
        btc = {1: 80000, 2: 81000, 3: 80500, 4: 82000, 5: 81500, 6: 83000, 7: 82500, 8: 84000,
               9: 83500, 10: 75000, 11: 74000, 12: 76000}
        for d, px in btc.items():
            for aid, p in (("BTC", px), ("XAU", 2000 + d)):
                conn.execute(
                    """INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc)
                       VALUES (?, ?, '1d', ?, 'USD', 'src_px', '2026-04-01T00:00:00Z')""",
                    (aid, f"2026-03-{d:02d}T23:59:59Z", p),
                )
        conn.execute(
            """INSERT INTO price_movements (movement_id, asset_id, window_start_utc, window_end_utc, start_price,
                   end_price, return_pct, direction, threshold_pct, detection_rule, detected_at_utc)
               VALUES (?, 'BTC', '2026-03-09T23:59:59Z', '2026-03-10T23:59:59Z', 83500, 75000, -10.18, 'down', 5.0,
                       'test', '2026-04-01T00:00:00Z')""",
            (MV,),
        )
        _article(conn, "na_imm00001", "Bitcoin slides as crypto market sells off", "crypto_regulation", "2026-03-10T12:00:00Z")
        _article(conn, "na_bld00001", "Fed officials discuss interest rates", "central_banks_rates", "2026-03-05T10:00:00Z")
        _article(conn, "na_bld00002", "Bitcoin ETF flows slow", "etfs_institutional", "2026-03-06T10:00:00Z",
                 url="javascript:alert(1)")
        _article(conn, "na_fut00001", "FUTURE LEAK after the movement", "inflation", "2026-03-11T10:00:00Z")
        conn.execute(
            """INSERT INTO article_movement_links (article_id, movement_id, lag_hours, in_window, category_match, link_rule, window)
               VALUES ('na_imm00001', ?, 12.0, 1, 1, 'strict_utc_lookback_24h_v1', '24h_immediate')""",
            (MV,),
        )
        for aid, cat, lag in (("na_bld00001", "central_banks_rates", 134.0), ("na_bld00002", "etfs_institutional", 110.0)):
            conn.execute(
                """INSERT INTO article_movement_buildup_links (article_id, movement_id, buildup_category, lag_hours,
                       in_window, category_match, link_rule, window, buildup_ratio, days_elevated, baseline_30d_avg, trust_tier)
                   VALUES (?, ?, ?, ?, 0, 1, 'strict_utc_buildup_7d_v1', '7d_buildup', 2.0, 3, 1.0, 1)""",
                (aid, MV, cat, lag),
            )
        for cat, trig in (("central_banks_rates", 1), ("inflation", 0)):
            conn.execute(
                """INSERT INTO movement_narrative_buildup (movement_id, category, buildup_count, baseline_total,
                       baseline_30d_avg, effective_baseline, buildup_daily_avg, buildup_ratio, days_elevated,
                       baseline_sparse, triggered, linked_articles, link_rule, computed_at_utc)
                   VALUES (?, ?, 6, 30, 1.0, 1.0, 2.0, 2.0, 3, 0, ?, 1, 'strict_utc_buildup_7d_v1', '2026-04-01T00:00:00Z')""",
                (MV, cat, trig),
            )
        conn.execute(
            """INSERT INTO macro_observations (macro_id, series_id, name, observation_date, realtime_start, realtime_end,
                   observed_at_utc, released_at_utc, value, unit, source_id, ingested_at_utc)
               VALUES ('mo_DFF_1', 'DFF', 'Fed Funds', '2026-03-09', '2026-03-10', '2026-12-31',
                       '2026-03-09T00:00:00Z', '2026-03-10T00:00:00Z', 3.6, 'percent', 'src_fred', '2026-04-01T00:00:00Z'),
                      ('mo_DFF_2', 'DFF', 'Fed Funds', '2026-03-11', '2026-03-12', '2026-12-31',
                       '2026-03-11T00:00:00Z', '2026-03-12T00:00:00Z', 3.9, 'percent', 'src_fred', '2026-04-01T00:00:00Z'),
                      ('mo_CPI_1', 'CPIAUCSL', 'CPI', '2026-02-01', '2026-03-10', '2026-12-31',
                       '2026-02-01T00:00:00Z', '2026-03-10T12:00:00Z', 320.0, 'index', 'src_fred', '2026-04-01T00:00:00Z')"""
        )
        conn.execute(
            """INSERT INTO macro_movement_links (macro_id, movement_id, lag_hours, link_rule)
               VALUES ('mo_CPI_1', ?, 12.0, 'strict_utc_macro_lookback_72h_v1')""",
            (MV,),
        )
    return s


@pytest.fixture()
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


@pytest.fixture()
def refresh_spy(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_refresh(settings=None, **kwargs):
        calls.append({"settings": settings, **kwargs})
        return {"as_of_utc": "2026-03-12T00:00:00Z", "any_source_fetched": False, "sources": {}, "mocked": True}

    monkeypatch.setattr("invest_edu_kg.api.app.refresh_incremental", fake_refresh)
    monkeypatch.setattr("invest_edu_kg.mcp_server.refresh_incremental", fake_refresh)
    return calls


# --- REST API ---

def test_freshness_endpoint(client: TestClient):
    r = client.get("/api/v1/freshness")
    assert r.status_code == 200
    body = r.json()
    for key in ("as_of_utc", "days_behind", "is_stale", "prices", "news_articles", "macro_observations", "knowledge_graph"):
        assert key in body
    assert body["prices"]["BTC"]["latest_date"] == "2026-03-12"
    assert isinstance(body["prices"]["BTC"]["days_behind"], int)
    assert isinstance(body["is_stale"], bool)
    assert body["knowledge_graph"]["schema_version"] == "1.2"
    assert body["knowledge_graph"]["total_nodes"] == 1


@pytest.mark.parametrize("payload", [None, {}, {"confirm": False}, {"confirm": "no"}])
def test_refresh_requires_confirmation(client: TestClient, refresh_spy, payload):
    r = client.post("/api/v1/refresh", json=payload) if payload is not None else client.post("/api/v1/refresh")
    assert r.status_code in (400, 422)
    if r.status_code == 400:
        assert r.json()["error"]["code"] == "REFRESH_NOT_CONFIRMED"
    assert refresh_spy == []


def test_refresh_confirmed_runs_and_reloads(client: TestClient, refresh_spy, settings: Settings):
    r = client.post("/api/v1/refresh", json={"confirm": True})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["confirmed"] is True
    assert body["refresh"]["mocked"] is True
    assert "days_behind" in body["freshness"]
    assert body["reload"]["reloaded"] is True and body["reload"]["reload_count"] == 1
    assert len(refresh_spy) == 1
    call = refresh_spy[0]
    assert call["settings"].sqlite_path == settings.sqlite_path
    assert call["export_neo4j_files"] is True and call["backup"] is True
    client.post("/api/v1/refresh", json={"confirm": True})
    assert client.app.state.reload_state["reload_count"] == 2


def _check_buildup(nb: dict[str, Any]):
    assert nb["movement_id"] == MV
    assert nb["found"] is True
    assert nb["window"] == "7d_buildup"
    assert nb["detected"] is True
    assert [c["category"] for c in nb["elevated_categories"]] == ["central_banks_rates"]
    ids = [a["article_id"] for a in nb["articles"]]
    assert ids == ["na_bld00001", "na_bld00002"]
    assert nb["article_count"] == 2
    for a in nb["articles"]:
        assert a["window"] == "7d_buildup"
        assert a["relevance_tier"] in ("A", "B", "C")
        assert a["relevance_label"] and a["why_it_matters"] and a["impact_note"]
    assert nb["articles"][0]["safe_url"].startswith("https://")
    assert nb["articles"][1]["safe_url"] is None


def test_movement_detail_includes_narrative_buildup(client: TestClient):
    r = client.get(f"/api/v1/movements/{MV}")
    assert r.status_code == 200
    body = r.json()
    assert body["movement"]["movement_id"] == MV
    assert body["linked_articles_count"] == 1
    assert body["linked_macros_count"] == 1
    _check_buildup(body["narrative_buildup"])
    assert client.get("/api/v1/movements/nope").status_code == 404


def test_explain_includes_narrative_buildup(client: TestClient):
    r = client.post("/api/v1/explain", json={"movement_id": MV})
    assert r.status_code == 200
    body = r.json()
    for key in ("status", "mode", "movement", "explanation", "events", "macro_context", "graph", "anti_leakage"):
        assert key in body
    assert [e["article_id"] for e in body["events"]] == ["na_imm00001"]
    assert body["events"][0]["why_it_matters"]
    _check_buildup(body["narrative_buildup"])

    missing = client.post("/api/v1/explain", json={"movement_id": "pm_none"}).json()
    assert missing["status"] == "movement_not_found"
    assert missing["narrative_buildup"] is None


# --- MCP server ---

def _call(server, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    res = asyncio.run(server.call_tool(name, args or {}))
    if isinstance(res, tuple):
        res = res[1]
    if isinstance(res, dict):
        return res
    return json.loads(res[0].text)


@pytest.fixture()
def mcp(settings: Settings):
    from invest_edu_kg.mcp_server import create_mcp_server

    return create_mcp_server(settings)


def test_mcp_registers_exactly_seven_tools(mcp):
    from invest_edu_kg import mcp_server

    tools = asyncio.run(mcp.list_tools())
    assert sorted(t.name for t in tools) == sorted(mcp_server.TOOL_NAMES)
    assert len(tools) == 7
    assert mcp.name == "invest-lab"
    assert callable(mcp_server.main) and mcp_server.mcp is not None


def test_mcp_entry_points_help():
    commands = [[sys.executable, "-m", "invest_edu_kg.mcp_server", "--help"]]
    script_name = "invest-lab-mcp.exe" if os.name == "nt" else "invest-lab-mcp"
    script = Path(sys.executable).parent / script_name
    if not script.is_file():
        found = shutil.which("invest-lab-mcp")
        script = Path(found) if found else None
    if script is not None and script.is_file():
        commands.append([str(script), "--help"])
    for cmd in commands:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=ROOT)
        assert out.returncode == 0, out.stderr
        assert "practice_portfolio" in out.stdout


def test_mcp_freshness(mcp):
    body = _call(mcp, "get_data_freshness")
    assert "days_behind" in body and "is_stale" in body
    assert body["knowledge_graph"]["schema_version"] == "1.2"


def test_mcp_refresh_guard_and_confirmed(mcp, refresh_spy):
    body = _call(mcp, "refresh_data", {"confirm": False})
    assert body["status"] == "confirmation_required" and body["refreshed"] is False
    assert "confirm=true" in body["message"]
    assert _call(mcp, "refresh_data")["refreshed"] is False
    assert refresh_spy == []
    ok = _call(mcp, "refresh_data", {"confirm": True})
    assert ok["status"] == "ok" and ok["refresh"]["mocked"] is True
    assert len(refresh_spy) == 1
    assert refresh_spy[0]["export_neo4j_files"] is True and refresh_spy[0]["backup"] is True


def test_mcp_day_context_anti_leakage(mcp):
    body = _call(mcp, "get_day_context", {"asset_id": "btc", "date": "2026-03-10"})
    assert body["status"] == "ok"
    assert all(p["date"] <= "2026-03-10" for p in body["prices"])
    assert body["latest_price"]["date"] == "2026-03-10"
    assert [m["movement_id"] for m in body["movements_on_day"]] == [MV]
    assert body["news"] and body["news"][0]["article_id"] == "na_imm00001"
    assert body["news"][0]["relevance_tier"] == "A" and body["news"][0]["why_it_matters"]
    _check_buildup(body["narrative_buildup"][0])
    dff = [m for m in body["macro"] if m["series_id"] == "DFF"][0]
    assert dff["date"] == "2026-03-09" and dff["value"] == 3.6
    text = json.dumps(body)
    assert "FUTURE LEAK" not in text

    earlier = _call(mcp, "get_day_context", {"asset_id": "BTC", "date": "2026-03-08"})
    assert earlier["movements_on_day"] == []
    assert all(p["date"] <= "2026-03-08" for p in earlier["prices"])
    assert _call(mcp, "get_day_context", {"asset_id": "ETH", "date": "2026-03-08"})["code"] == "ASSET_NOT_FOUND"
    assert _call(mcp, "get_day_context", {"asset_id": "BTC", "date": "2026-13-40"})["code"] == "INVALID_DATE"


def test_mcp_temporal_subgraph(mcp):
    body = _call(mcp, "get_temporal_subgraph", {"movement_id": MV})
    assert body["status"] == "ok"
    labels = {n["label"] for n in body["nodes"]}
    assert {"Asset", "PriceMovement", "NewsArticle", "MacroObservation", "Source"} <= labels
    windows = {e.get("window") for e in body["edges"]}
    assert {"24h_immediate", "7d_buildup", "72h_macro"} <= windows
    assert body["edge_counts_by_window"] == {"24h_immediate": 1, "7d_buildup": 2, "72h_macro": 1}
    assert any(e["type"] == "CITED_IN" for e in body["edges"])
    assert not any(e["type"] == "OF_ASSET" and e["source"].startswith("macro:") for e in body["edges"])
    urls = [u["url"] for u in body["source_urls"]]
    assert urls and all(u.startswith(("http://", "https://")) for u in urls)
    assert "https://fred.stlouisfed.org/series/CPIAUCSL" in urls
    assert _call(mcp, "get_temporal_subgraph", {"movement_id": "pm_none"})["code"] == "MOVEMENT_NOT_FOUND"


def test_mcp_ask_market_context(mcp):
    body = _call(mcp, "ask_market_context", {"asset_id": "BTC", "date": "2026-03-10", "question": "Why did Bitcoin fall?"})
    assert body["status"] == "ok" and body["mode"] == "deterministic"
    assert body["answer"] and isinstance(body["citations"], list)
    assert "FUTURE LEAK" not in json.dumps(body)
    assert _call(mcp, "ask_market_context", {"asset_id": "BTC", "date": "2026-03-10", "question": "  "})["code"] == "INVALID_QUESTION"


def test_mcp_practice_portfolio(mcp, settings: Settings):
    s = _call(mcp, "practice_portfolio", {})
    assert s["status"] == "ok" and s["portfolio"]["cash_balance"] == 10000.0
    assert "learning_coach" in s["portfolio"]
    b = _call(mcp, "practice_portfolio", {"action": "buy", "asset_id": "BTC", "amount_usd": 1000})
    assert b["status"] == "ok" and b["trade"]["side"] == "buy"
    assert b["portfolio"]["cash_balance"] == pytest.approx(9000.0)
    sell = _call(mcp, "practice_portfolio", {"action": "sell", "asset_id": "BTC", "amount_usd": 500, "date": "2026-03-11"})
    assert sell["status"] == "ok" and sell["trade"]["side"] == "sell"
    assert _call(mcp, "practice_portfolio", {"action": "summary"})["portfolio"]["trade_count"] == 2
    r = _call(mcp, "practice_portfolio", {"action": "reset"})
    assert r["portfolio"]["cash_balance"] == 10000.0 and r["portfolio"]["positions"] == []
    assert _call(mcp, "practice_portfolio", {"action": "dance"})["code"] == "INVALID_ACTION"
    assert _call(mcp, "practice_portfolio", {"action": "buy", "amount_usd": 10})["code"] == "MISSING_ASSET"
    assert _call(mcp, "practice_portfolio", {"action": "buy", "asset_id": "BTC"})["code"] == "MISSING_AMOUNT"
    assert _call(mcp, "practice_portfolio", {"action": "buy", "asset_id": "BTC", "amount_usd": -5})["code"] == "INVALID_AMOUNT"
    assert _call(mcp, "practice_portfolio", {"action": "buy", "asset_id": "DOGE", "amount_usd": 5})["status"] == "error"
    assert settings.paper_portfolio_db_path.exists()
