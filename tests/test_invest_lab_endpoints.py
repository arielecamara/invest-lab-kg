"""Invest Lab Stage 2 endpoints: /api/v1/ask, /api/v1/news/scenarios, /api/v1/macro.

All fixtures are isolated SQLite databases in tmp_path; the live market DB is never touched.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.config import Settings, find_project_root
from invest_edu_kg.services import invest_lab as invest_lab_module
from invest_edu_kg.services.invest_lab import starts_with_boilerplate
from invest_edu_kg.storage.db import init_db, session

AS_OF = "2026-03-10"
FUTURE_TITLE = "FUTURE LEAK headline published after the replay day"
FUTURE_PRICE = 99999.0


def _settings(tmp_path: Path, llm: bool = False) -> Settings:
    root = find_project_root()
    graph = tmp_path / "kg.json"
    graph.write_text('{"nodes": [], "links": []}', encoding="utf-8")
    return Settings(
        project_root=root,
        config_dir=root / "config",
        data_dir=tmp_path,
        sqlite_path=tmp_path / "market.db",
        paper_portfolio_db_path=tmp_path / "paper.db",
        cache_dir=tmp_path / "cache",
        graph_path=graph,
        neo4j_export_dir=tmp_path / "neo4j",
        coingecko_demo_api_key=None,
        fred_api_key=None,
        llm_synthesis_enabled=llm,
        llm_provider="openrouter" if llm else None,
        llm_model="test/model" if llm else None,
        llm_api_key="fake-test-key-not-real" if llm else None,
        llm_api_base="https://openrouter.ai/api/v1" if llm else None,
    )


def _article(conn, aid, title, cat, published, url=None):
    conn.execute(
        """INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc)
           VALUES (?, ?, ?, ?, ?, 'test', '2026-04-01T00:00:00Z')""",
        (aid, title, cat, published, url or f"https://www.reuters.com/{aid}"),
    )
    conn.execute(
        "INSERT INTO article_categories (article_id, category, matched_terms) VALUES (?, ?, '[]')",
        (aid, cat),
    )
    conn.execute("INSERT INTO article_sources (article_id, source_id) VALUES (?, 'src_news')", (aid,))


def _macro(conn, series, obs_date, rt_start, rt_end, value, name, unit):
    conn.execute(
        """INSERT INTO macro_observations (macro_id, series_id, name, observation_date, realtime_start, realtime_end,
               observed_at_utc, released_at_utc, value, unit, source_id, ingested_at_utc)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'src_fred', '2026-04-01T00:00:00Z')""",
        (
            f"mo_{series}_{obs_date.replace('-', '')}_{rt_start.replace('-', '')}",
            series,
            name,
            obs_date,
            rt_start,
            rt_end,
            f"{obs_date}T00:00:00Z",
            f"{rt_start}T00:00:00Z",
            value,
            unit,
        ),
    )


@pytest.fixture()
def market_db(tmp_path: Path) -> Path:
    db = tmp_path / "market.db"
    init_db(db)
    with session(db) as conn:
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
        btc = [80000, 79000, 74000, 75000, 76000, 77000, 72000, 73000, 73500, FUTURE_PRICE, FUTURE_PRICE + 1]
        xau = [2000, 2010, 1990, 2005, 2020, 2015, 2030, 2025, 2040, 5000, 5100]
        for i, (b, x) in enumerate(zip(btc, xau), start=5):
            ts = f"2026-03-{i:02d}T23:59:59Z"
            for aid, px in (("BTC", b), ("XAU", x)):
                conn.execute(
                    """INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc)
                       VALUES (?, ?, '1d', ?, 'USD', 'src_px', '2026-04-01T00:00:00Z')""",
                    (aid, ts, px),
                )
        for mid, aid, start, end, sp, ep, ret, direction in (
            ("pm_BTC_20260307", "BTC", "2026-03-06T23:59:59Z", "2026-03-07T23:59:59Z", 79000, 74000, -6.33, "down"),
            ("pm_BTC_20260311", "BTC", "2026-03-10T23:59:59Z", "2026-03-11T23:59:59Z", 73500, 68000, -7.48, "down"),
            ("pm_XAU_20260312", "XAU", "2026-03-11T23:59:59Z", "2026-03-12T23:59:59Z", 2040, 2100, 6.1, "up"),
        ):
            conn.execute(
                """INSERT INTO price_movements (movement_id, asset_id, window_start_utc, window_end_utc, start_price,
                       end_price, return_pct, direction, threshold_pct, detection_rule, detected_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 5.0, 'test', '2026-04-01T00:00:00Z')""",
                (mid, aid, start, end, sp, ep, ret, direction),
            )
        _article(conn, "na_aaaa0001", "Fed signals interest rate decision", "central_banks_rates", "2026-03-09T10:00:00Z")
        _article(conn, "na_aaaa0002", "CPI inflation report surprises", "inflation", "2026-03-08T15:00:00Z")
        _article(conn, "na_aaaa0003", "Bitcoin exchange hack drains funds", "hacks_incidents", "2026-03-10T20:00:00Z")
        _article(conn, "na_aaaa0004", "Older linked story on crypto regulation", "crypto_regulation", "2026-03-05T09:00:00Z")
        _article(conn, "na_bbbb0001", "Bad scheme article", "inflation", "2026-03-09T11:00:00Z", url="javascript:alert(1)")
        # Future articles (after the replay day end).
        _article(conn, "na_ffff0001", FUTURE_TITLE, "inflation", "2026-03-11T01:00:00Z")
        _article(conn, "na_ffff0002", FUTURE_TITLE + " two", "central_banks_rates", "2026-03-13T01:00:00Z")
        for aid, mid in (
            ("na_aaaa0004", "pm_BTC_20260307"),
            ("na_ffff0001", "pm_BTC_20260307"),  # linked but published after as_of
            ("na_ffff0002", "pm_BTC_20260311"),
        ):
            conn.execute(
                """INSERT INTO article_movement_links (article_id, movement_id, lag_hours, in_window, category_match, link_rule)
                   VALUES (?, ?, 1.0, 1, 1, 'test')""",
                (aid, mid),
            )
        # Macro vintages.
        _macro(conn, "CPIAUCSL", "2026-01-01", "2026-02-13", "2026-03-20", 320.0, "CPI", "index")
        _macro(conn, "CPIAUCSL", "2026-01-01", "2026-03-21", "2026-12-31", 321.5, "CPI", "index")  # revision after as_of
        _macro(conn, "CPIAUCSL", "2026-02-01", "2026-03-11", "2026-12-31", 322.0, "CPI", "index")  # released after as_of
        _macro(conn, "DFF", "2026-03-09", "2026-03-10", "2026-12-31", 3.6, "Fed Funds", "percent")
        _macro(conn, "DFF", "2026-03-11", "2026-03-12", "2026-12-31", 3.7, "Fed Funds", "percent")
        _macro(conn, "DTWEXBGS", "2026-03-06", "2026-03-09", "2026-12-31", 120.0, "Dollar", "index")
    return db


@pytest.fixture()
def client(tmp_path: Path, market_db: Path) -> TestClient:
    return TestClient(create_app(_settings(tmp_path)))


@pytest.fixture()
def llm_client(tmp_path: Path, market_db: Path) -> TestClient:
    return TestClient(create_app(_settings(tmp_path, llm=True)))


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


def _mock_llm(monkeypatch, content: str | None = None, error: Exception | None = None) -> list[dict]:
    calls: list[dict] = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "body": json})
        if error:
            raise error
        return _FakeResponse(content or "")

    monkeypatch.setattr(invest_lab_module.httpx, "post", fake_post)
    return calls


def _dump(obj: Any) -> str:
    return json.dumps(obj)


# --------------------------------------------------------------------------- OpenAPI
def test_openapi_advertises_stage2_endpoints(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert "post" in paths["/api/v1/ask"]
    assert "post" in paths["/api/v1/news/scenarios"]
    assert "get" in paths["/api/v1/macro/{series_id}"]
    assert "get" in paths["/api/v1/macro"]


# --------------------------------------------------------------------------- ask
def test_ask_deterministic_answer_and_citations(client: TestClient) -> None:
    r = client.post(
        "/api/v1/ask",
        json={
            "question": "Should I buy or sell?",
            "asset_id": "BTC",
            "as_of_date": AS_OF,
            "movement_id": None,
            "context": {"replay_day_index": 5, "practice_portfolio": {"holdings_usd": 1000, "cash_usd": 9000}},
        },
    )
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "ok" and d["mode"] == "deterministic"
    assert "77,000.00" in d["answer"]
    assert "Historical frequency (not a guarantee)" in d["answer"]
    assert "cautious investor" in d["answer"] and "long-term investor" in d["answer"]
    assert "practice portfolio" in d["answer"]
    assert not starts_with_boilerplate(d["answer"])
    assert d["citations"]
    for c in d["citations"]:
        assert c["url"].startswith(("http://", "https://"))
    assert "javascript:" not in _dump(d)


def test_ask_minimal_payload_without_optional_fields(client: TestClient) -> None:
    r = client.post("/api/v1/ask", json={"question": "What happened?", "asset_id": "XAU", "as_of_date": AS_OF})
    assert r.status_code == 200
    assert r.json()["answer"].startswith("On 2026-03-10")


@pytest.mark.parametrize(
    "payload",
    [
        {"question": "q", "asset_id": "ETH", "as_of_date": AS_OF},
        {"question": "q", "asset_id": "BTC", "as_of_date": "10-03-2026"},
        {"question": "q", "asset_id": "BTC", "as_of_date": "2026-02-30"},
        {"question": "", "asset_id": "BTC", "as_of_date": AS_OF},
        {"asset_id": "BTC", "as_of_date": AS_OF},
    ],
)
def test_ask_invalid_input_returns_422(client: TestClient, payload: dict) -> None:
    assert client.post("/api/v1/ask", json=payload).status_code == 422


def test_ask_strict_anti_leakage(client: TestClient) -> None:
    for movement in (None, "pm_BTC_20260307", "pm_BTC_20260311"):
        r = client.post(
            "/api/v1/ask",
            json={"question": "Why did it move?", "asset_id": "BTC", "as_of_date": AS_OF, "movement_id": movement},
        )
        assert r.status_code == 200
        body = _dump(r.json())
        assert FUTURE_TITLE not in body
        assert "99,999" not in body and "99999" not in body
        assert "2026-03-11" not in r.json()["answer"]
        assert "na_ffff" not in body
        # Future movement requested -> ignored, not described.
        assert "-7.48%" not in r.json()["answer"]
        # CPI revision published after as_of and the February CPI released after as_of are hidden.
        assert "321.5" not in r.json()["answer"]
        assert "322" not in r.json()["answer"]
        assert "320" in r.json()["answer"]


def test_ask_llm_synthesis_mode(llm_client: TestClient, monkeypatch) -> None:
    text = "Bitcoin closed at 73,500 on 2026-03-10 after a volatile week. Historical frequency, not a guarantee: moves varied."
    calls = _mock_llm(monkeypatch, text)
    r = llm_client.post("/api/v1/ask", json={"question": "What happened?", "asset_id": "BTC", "as_of_date": AS_OF})
    d = r.json()
    assert d["mode"] == "llm_synthesis" and d["answer"] == text
    prompt = _dump(calls[0]["body"])
    assert FUTURE_TITLE not in prompt and "99999" not in prompt and "321.5" not in prompt


@pytest.mark.parametrize(
    "content",
    [
        None,
        "",
        "This app is educational and cannot tell you what to do. Bitcoin fell.",
        "Bitcoin will rise after 2026-03-15 according to later news reports.",
        "See article na_ffff0001 for details about the move in question.",
    ],
)
def test_ask_llm_unusable_output_falls_back(llm_client: TestClient, monkeypatch, content) -> None:
    _mock_llm(monkeypatch, content)
    d = llm_client.post("/api/v1/ask", json={"question": "What happened?", "asset_id": "BTC", "as_of_date": AS_OF}).json()
    assert d["mode"] == "deterministic"
    assert d["answer"].startswith("On 2026-03-10")


def test_ask_llm_error_falls_back(llm_client: TestClient, monkeypatch) -> None:
    _mock_llm(monkeypatch, error=RuntimeError("network down"))
    d = llm_client.post("/api/v1/ask", json={"question": "What happened?", "asset_id": "BTC", "as_of_date": AS_OF}).json()
    assert d["mode"] == "deterministic" and d["answer"]


# --------------------------------------------------------------------------- scenarios
def test_scenarios_deterministic_cards(client: TestClient) -> None:
    r = client.post(
        "/api/v1/news/scenarios",
        json={"asset_id": "BTC", "as_of_date": AS_OF, "movement_id": None, "lookback_hours": 72, "max_scenarios": 3},
    )
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "ok" and d["mode"] == "deterministic"
    assert 1 <= len(d["scenarios"]) <= 3
    for s in d["scenarios"]:
        assert s["title"] and "What happened:" in s["summary"] and "Market mechanism:" in s["summary"]
        assert "Possible scenarios:" in s["summary"]
        for e in s["evidence"]:
            assert e["url"].startswith(("http://", "https://"))
            assert e["published_at_utc"] <= f"{AS_OF}T23:59:59Z"


def test_scenarios_anti_leakage_linked_and_adjacent(client: TestClient) -> None:
    for movement in (None, "pm_BTC_20260307", "pm_BTC_20260311"):
        d = client.post(
            "/api/v1/news/scenarios",
            json={"asset_id": "BTC", "as_of_date": AS_OF, "movement_id": movement, "lookback_hours": 720},
        ).json()
        body = _dump(d)
        assert FUTURE_TITLE not in body
        assert "javascript:" not in body


def test_scenarios_includes_older_linked_article_outside_window(client: TestClient) -> None:
    d = client.post(
        "/api/v1/news/scenarios",
        json={"asset_id": "BTC", "as_of_date": AS_OF, "movement_id": "pm_BTC_20260307", "lookback_hours": 24},
    ).json()
    assert "Older linked story" in _dump(d)
    assert FUTURE_TITLE not in _dump(d)


def test_scenarios_empty_window(client: TestClient) -> None:
    d = client.post(
        "/api/v1/news/scenarios",
        json={"asset_id": "XAU", "as_of_date": "2026-01-15"},
    ).json()
    assert d["status"] == "ok" and d["scenarios"] == []
    assert d["notice"]


@pytest.mark.parametrize(
    "payload",
    [
        {"asset_id": "DOGE", "as_of_date": AS_OF},
        {"asset_id": "BTC", "as_of_date": "2026-3-1"},
        {"asset_id": "BTC", "as_of_date": AS_OF, "lookback_hours": 0},
        {"asset_id": "BTC", "as_of_date": AS_OF, "max_scenarios": 6},
    ],
)
def test_scenarios_invalid_input_returns_422(client: TestClient, payload: dict) -> None:
    assert client.post("/api/v1/news/scenarios", json=payload).status_code == 422


def test_scenarios_llm_mode_and_fallback(llm_client: TestClient, monkeypatch) -> None:
    good = json.dumps(
        {
            "scenarios": [
                {
                    "title": "Rates in focus",
                    "summary": "What happened: rate news. Market mechanism: yields. Possible scenarios: vary.",
                    "likelihood": "medium",
                    "evidence_ids": ["na_aaaa0001"],
                },
                {"title": "Bad", "summary": "Uses unknown evidence", "evidence_ids": ["na_ffff0001"]},
            ]
        }
    )
    _mock_llm(monkeypatch, good)
    d = llm_client.post("/api/v1/news/scenarios", json={"asset_id": "BTC", "as_of_date": AS_OF}).json()
    assert d["mode"] == "llm_synthesis"
    assert [s["title"] for s in d["scenarios"]] == ["Rates in focus"]
    assert d["scenarios"][0]["evidence"][0]["url"].startswith("https://")

    _mock_llm(monkeypatch, "not json at all")
    d = llm_client.post("/api/v1/news/scenarios", json={"asset_id": "BTC", "as_of_date": AS_OF}).json()
    assert d["mode"] == "deterministic" and d["scenarios"]

    _mock_llm(monkeypatch, error=RuntimeError("boom"))
    d = llm_client.post("/api/v1/news/scenarios", json={"asset_id": "BTC", "as_of_date": AS_OF}).json()
    assert d["mode"] == "deterministic" and d["scenarios"]


# --------------------------------------------------------------------------- macro
@pytest.mark.parametrize("series", ["CPIAUCSL", "DFF", "DTWEXBGS"])
def test_macro_path_and_query_forms(client: TestClient, series: str) -> None:
    a = client.get(f"/api/v1/macro/{series}")
    b = client.get("/api/v1/macro", params={"series_id": series.lower()})
    assert a.status_code == 200 and b.status_code == 200
    assert a.json() == b.json()
    d = a.json()
    assert d["series_id"] == series and d["source"] == "FRED/ALFRED"
    assert d["name"] and d["unit"]
    assert d["observations"]
    for o in d["observations"]:
        assert set(o) >= {"date", "value", "released_at_utc"}


def test_macro_from_to_filter(client: TestClient) -> None:
    d = client.get("/api/v1/macro/DFF", params={"from": "2026-03-10", "to": "2026-03-11"}).json()
    assert [o["date"] for o in d["observations"]] == ["2026-03-11"] or [o["date"] for o in d["observations"]] == ["2026-03-09", "2026-03-11"]
    d = client.get("/api/v1/macro", params={"series_id": "DFF", "to": "2026-03-09"}).json()
    assert [o["date"] for o in d["observations"]] == ["2026-03-09"]


def test_macro_latest_vintage_without_as_of(client: TestClient) -> None:
    d = client.get("/api/v1/macro/CPIAUCSL").json()
    jan = [o for o in d["observations"] if o["date"] == "2026-01-01"]
    assert jan == [{"date": "2026-01-01", "value": 321.5, "released_at_utc": "2026-03-21T00:00:00Z"}]


def test_macro_as_of_hides_future_vintage_and_releases(client: TestClient) -> None:
    d = client.get("/api/v1/macro/CPIAUCSL", params={"as_of": AS_OF}).json()
    assert d["observations"] == [{"date": "2026-01-01", "value": 320.0, "released_at_utc": "2026-02-13T00:00:00Z"}]
    d = client.get("/api/v1/macro", params={"series_id": "CPIAUCSL", "as_of": "2026-02-01"}).json()
    assert d["observations"] == []
    d = client.get("/api/v1/macro/DFF", params={"as_of": AS_OF}).json()
    assert [o["date"] for o in d["observations"]] == ["2026-03-09"]


def test_macro_unknown_series_and_bad_dates(client: TestClient) -> None:
    assert client.get("/api/v1/macro/UNRATE").status_code == 404
    assert client.get("/api/v1/macro", params={"series_id": "NOPE"}).status_code == 404
    assert client.get("/api/v1/macro").status_code == 422
    assert client.get("/api/v1/macro/DFF", params={"from": "bad"}).status_code == 422
    assert client.get("/api/v1/macro/DFF", params={"from": "2026-03-10", "to": "2026-03-01"}).status_code == 422


def test_market_db_fixture_is_isolated(market_db: Path, tmp_path: Path) -> None:
    assert market_db.parent == tmp_path
    assert dataclasses.is_dataclass(Settings)
