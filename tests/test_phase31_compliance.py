"""Phase 3.1: EU MiFID II / MAR / AFM educational notices, forbidden-phrase absence,
and verbatim FRED(R) API attribution across API, UI and source."""

from __future__ import annotations

import html
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.compliance import (
    EDUCATIONAL_DISCLAIMER,
    FRED_ATTRIBUTION_TEXT,
    FRED_TERMS_URL,
)
from invest_edu_kg.config import Settings, find_project_root
from invest_edu_kg.storage.db import init_db, session

ROOT = find_project_root()
SRC = ROOT / "src" / "invest_edu_kg"

FRED_TEXT = "This product uses the FRED\u00ae API but is not endorsed or certified by the Federal Reserve Bank of St. Louis."
FRED_URL = "https://fred.stlouisfed.org/docs/api/terms_of_use.html"
FORBIDDEN = "Never scrapes or profiles social-media influencers"
BOUNDARY = "EU MiFID II / MAR / AFM"


def test_compliance_constants_are_verbatim() -> None:
    assert FRED_ATTRIBUTION_TEXT == FRED_TEXT
    assert FRED_TERMS_URL == FRED_URL
    assert BOUNDARY in EDUCATIONAL_DISCLAIMER


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    market_db = tmp_path / "invest_edu.db"
    init_db(market_db)
    with session(market_db) as conn:
        conn.execute(
            "INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source) VALUES "
            "('XAU', 'Gold', 'commodity', 'USD', 'test'), ('BTC', 'Bitcoin', 'crypto', 'USD', 'test')"
        )
        conn.execute(
            "INSERT INTO sources (source_id, source_type, publisher, url, retrieved_at_utc) "
            "VALUES ('src_px', 'price_provider', 'test', 'https://example.com', '2026-01-01T00:00:00Z')"
        )
        for day, x, b in [("2026-02-01T23:59:59Z", 2500.0, 80000.0), ("2026-02-02T23:59:59Z", 2600.0, 85000.0),
                          ("2026-02-03T23:59:59Z", 2550.0, 84000.0)]:
            for aid, px in (("XAU", x), ("BTC", b)):
                conn.execute(
                    "INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc) "
                    "VALUES (?, ?, '1d', ?, 'USD', 'src_px', '2026-02-05T00:00:00Z')",
                    (aid, day, px),
                )
        conn.execute(
            "INSERT INTO price_movements (movement_id, asset_id, window_start_utc, window_end_utc, start_price, end_price, "
            "return_pct, direction, threshold_pct, detection_rule, detected_at_utc) VALUES "
            "('pm_XAU_20260202T235959Z', 'XAU', '2026-02-01T23:59:59Z', '2026-02-02T23:59:59Z', 2500, 2600, 4.0, 'up', 1.5, "
            "'daily_close_to_close_abs_return_v1', '2026-02-05T00:00:00Z')"
        )
    graph = tmp_path / "kg.json"
    graph.write_text('{"nodes": [], "links": []}', encoding="utf-8")
    settings = Settings(
        project_root=ROOT, config_dir=ROOT / "config", data_dir=tmp_path, sqlite_path=market_db,
        paper_portfolio_db_path=tmp_path / "paper_portfolio.db", cache_dir=tmp_path / "cache",
        graph_path=graph, neo4j_export_dir=tmp_path / "neo4j", coingecko_demo_api_key=None, fred_api_key=None,
    )
    return TestClient(create_app(settings))


def _assert_fred(payload: dict) -> None:
    fred = payload["fred_attribution"]
    assert fred["text"] == FRED_TEXT
    assert fred["url"] == FRED_URL


def test_health_carries_boundary_and_verbatim_fred(client: TestClient) -> None:
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    comp = r.json()["compliance"]
    assert BOUNDARY in comp["educational_disclaimer"]
    assert comp["fred_attribution_text"] == FRED_TEXT
    assert comp["fred_terms_url"] == FRED_URL


def test_explain_backtest_wallet_compare_carry_notices(client: TestClient) -> None:
    exp = client.post("/api/v1/explain", json={"movement_id": "pm_XAU_20260202T235959Z"}).json()
    assert BOUNDARY in exp["disclaimer"]
    _assert_fred(exp)

    missing = client.post("/api/v1/explain", json={"movement_id": "pm_DOES_NOT_EXIST"}).json()
    assert BOUNDARY in missing["disclaimer"]
    _assert_fred(missing)

    bt = client.post("/api/v1/backtests", json={"asset_id": "XAU", "signal_category": "inflation"}).json()
    assert BOUNDARY in bt["disclaimer"]
    _assert_fred(bt)

    wallet = client.get("/api/v1/wallet").json()
    assert BOUNDARY in str(wallet)

    cmp_ = client.get("/api/v1/assets/compare/indexed").json()
    assert BOUNDARY in cmp_["disclaimer"]

    onb = client.get("/api/v1/onboarding").json()
    _assert_fred(onb)
    assert BOUNDARY in str(onb)


def test_ui_has_boundary_and_verbatim_fred_attribution(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    text = html.unescape(r.text)
    assert BOUNDARY in text
    assert FRED_TEXT in text
    assert f'href="{FRED_URL}"' in text


def test_forbidden_influencer_phrase_absent_everywhere_served(client: TestClient) -> None:
    served = [
        client.get("/").text,
        client.get("/api/v1/health").text,
        client.get("/api/v1/onboarding").text,
        client.get("/openapi.json").text,
        client.get("/api/v1/wallet").text,
    ]
    for asset in ("app.js", "styles.css"):
        resp = client.get(f"/{asset}")
        if resp.status_code == 200:
            served.append(resp.text)
    for body in served:
        assert FORBIDDEN.lower() not in html.unescape(body).lower()

    offenders = []
    for p in SRC.rglob("*"):
        if p.is_file() and p.suffix in {".py", ".html", ".js", ".css", ".sql"}:
            if FORBIDDEN.lower() in p.read_text(encoding="utf-8", errors="replace").lower():
                offenders.append(str(p.relative_to(ROOT)))
    assert offenders == []
