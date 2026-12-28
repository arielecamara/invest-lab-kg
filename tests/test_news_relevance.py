"""Asset-relevance news ranking and per-article educational notes.

All fixtures are isolated SQLite databases in tmp_path; the live market DB is never touched.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.services.news_relevance import (
    mechanism_kind,
    rank_articles,
    score_relevance,
    why_it_matters,
)
from invest_edu_kg.storage.db import init_db, session
from test_invest_lab_endpoints import _article, _settings

AS_OF = "2026-05-20"
CUTOFF = f"{AS_OF}T23:59:59Z"
FUTURE_TITLE = "FUTURE LEAK Bitcoin surges after replay day"
PREDICTION_RE = re.compile(
    r"\b(guarantee[sd]?|will (rise|fall|go up|go down)|certainly|definitely|you should (buy|sell))\b",
    re.IGNORECASE,
)

# (id, title, category, published) -- regional items are the NEWEST on purpose.
ARTICLES = [
    ("na_ccc00001", "Bitcoin slides as crypto ETF outflows continue", "etfs_institutional", "2026-05-19T08:00:00Z"),
    ("na_ccc00002", "Fed signals interest rate decision as Treasury yields rise", "central_banks_rates", "2026-05-19T12:00:00Z"),
    ("na_ccc00003", "CPI inflation report surprises markets", "inflation", "2026-05-19T13:00:00Z"),
    ("na_ccc00004", "A new member at the table: how Bulgaria euro adoption reshuffles the ECB", "central_banks_rates", "2026-05-20T18:00:00Z"),
    ("na_ccc00005", "India central bank keeps policy rates steady", "central_banks_rates", "2026-05-20T20:00:00Z"),
    ("na_ccc00006", "Gold holds near record as central banks add bullion reserves", "etfs_institutional", "2026-05-19T09:00:00Z"),
    ("na_ccc00007", FUTURE_TITLE, "etfs_institutional", "2026-05-21T02:00:00Z"),
]
MOVEMENT = "pm_BTC_20260520"


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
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
               VALUES ('src_px', 'price_provider', 'test', 1, 'Prices', 'https://example.org', NULL, '2026-06-01T00:00:00Z'),
                      ('src_news', 'news_article', 'reuters.com', 1, 'News', 'https://www.reuters.com', NULL, '2026-06-01T00:00:00Z')"""
        )
        for i, px in enumerate([100000, 99000, 85000, 86000], start=18):
            conn.execute(
                """INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc)
                   VALUES ('BTC', ?, '1d', ?, 'USD', 'src_px', '2026-06-01T00:00:00Z')""",
                (f"2026-05-{i:02d}T23:59:59Z", px),
            )
        conn.execute(
            """INSERT INTO price_movements (movement_id, asset_id, window_start_utc, window_end_utc, start_price,
                   end_price, return_pct, direction, threshold_pct, detection_rule, detected_at_utc)
               VALUES (?, 'BTC', '2026-05-19T23:59:59Z', ?, 99000, 85000, -14.14, 'down', 5.0, 'test',
                       '2026-06-01T00:00:00Z')""",
            (MOVEMENT, CUTOFF),
        )
        for aid, title, cat, pub in ARTICLES:
            _article(conn, aid, title, cat, pub)
            conn.execute(
                """INSERT INTO article_movement_links (article_id, movement_id, lag_hours, in_window, category_match, link_rule)
                   VALUES (?, ?, 5.0, 1, 1, 'test')""",
                (aid, MOVEMENT),
            )
    return TestClient(create_app(_settings(tmp_path)))


# --------------------------------------------------------------------------- unit: scoring
@pytest.mark.parametrize(
    "title,asset,tier",
    [
        ("Bitcoin slides toward $70,000", "BTC", "A"),
        ("Spot bitcoin ETF inflows pick up", "BTC", "A"),
        ("Crypto exchange outage", "BTC", "A"),
        ("Gold reserves rise", "XAU", "A"),
        ("Bullion demand firm", "XAU", "A"),
        ("Gold reserves rise", "BTC", "C"),
        ("Bitcoin slides", "XAU", "C"),
        ("Fed signals pause", "BTC", "B"),
        ("Federal Reserve holds", "XAU", "B"),
        ("CPI inflation report", "BTC", "B"),
        ("Dollar index climbs", "XAU", "B"),
        ("U . S . rates in focus", "BTC", "B"),
        ("federalism debate continues", "BTC", "C"),
        ("buffed chrome finish", "BTC", "C"),
        ("etfx product launch", "BTC", "C"),
        ("golden retriever wins show", "XAU", "C"),
        ("A new member at the table: how Bulgaria euro adoption reshuffles the ECB", "BTC", "C"),
        ("India central bank keeps policy rates steady", "BTC", "C"),
    ],
)
def test_tiers_are_word_boundary_safe(title: str, asset: str, tier: str) -> None:
    assert score_relevance({"title": title}, asset)["relevance_tier"] == tier


def test_tier_order_beats_recency_and_within_tier_newest_first() -> None:
    arts = [
        {"article_id": "na_1", "title": "Bulgaria euro adoption", "published_at_utc": "2026-05-20T20:00:00Z", "trust_tier": 1},
        {"article_id": "na_2", "title": "India central bank steady", "published_at_utc": "2026-05-20T21:00:00Z", "trust_tier": 1},
        {"article_id": "na_3", "title": "Fed meeting preview", "published_at_utc": "2026-05-18T10:00:00Z", "trust_tier": 1},
        {"article_id": "na_4", "title": "Treasury yields rise", "published_at_utc": "2026-05-19T10:00:00Z", "trust_tier": 1},
        {"article_id": "na_5", "title": "Bitcoin ETF flows", "published_at_utc": "2026-05-17T10:00:00Z", "trust_tier": 2},
        {"article_id": "na_6", "title": "Older bitcoin note", "published_at_utc": "2026-05-16T10:00:00Z", "trust_tier": 1},
    ]
    ranked = rank_articles(arts, "BTC")
    assert [a["article_id"] for a in ranked] == ["na_5", "na_6", "na_4", "na_3", "na_2", "na_1"]
    assert [a["relevance_tier"] for a in ranked] == ["A", "A", "B", "B", "C", "C"]
    assert ranked[0]["relevance_label"] == "Direct asset mention"
    assert ranked[2]["relevance_label"] == "Global macro driver"
    assert ranked[-1]["relevance_label"] == "General category context"


def test_more_matches_rank_above_fewer_within_tier() -> None:
    arts = [
        {"article_id": "na_1", "title": "Fed preview", "published_at_utc": "2026-05-20T10:00:00Z"},
        {"article_id": "na_2", "title": "Fed and Treasury watch inflation and the dollar", "published_at_utc": "2026-05-10T10:00:00Z"},
    ]
    assert [a["article_id"] for a in rank_articles(arts, "BTC")] == ["na_2", "na_1"]


@pytest.mark.parametrize("asset", ["BTC", "XAU"])
def test_mechanism_notes_are_educational(asset: str) -> None:
    samples = [
        {"title": "Bitcoin ETF inflows" if asset == "BTC" else "Gold ETF inflows", "primary_category": "etfs_institutional"},
        {"title": "Fed rate hike expected", "primary_category": "central_banks_rates"},
        {"title": "CPI inflation data", "primary_category": "inflation"},
        {"title": "Dollar strengthens", "primary_category": "central_banks_rates"},
        {"title": "New tariffs announced", "primary_category": "geopolitics"},
        {"title": "Bulgaria euro adoption", "primary_category": "central_banks_rates"},
    ]
    notes = [why_it_matters(s, asset) for s in samples]
    for n in notes:
        assert n and not PREDICTION_RE.search(n)
    assert "opportunity cost" in notes[1] if asset == "XAU" else "liquidity" in notes[1]
    assert "regional" in notes[5].lower() and "indirect" in notes[5].lower()
    assert mechanism_kind(samples[5], asset) == "regional"


def test_gold_direct_note_mentions_demand() -> None:
    note = why_it_matters({"title": "Central banks add gold reserves", "primary_category": "etfs_institutional"}, "XAU")
    assert "demand" in note.lower() and "gold" in note.lower()


# --------------------------------------------------------------------------- API: all three endpoints
def _check_item(item: dict, asset: str = "BTC") -> None:
    assert item["relevance_tier"] in {"A", "B", "C"}
    assert item["relevance_label"] in {"Direct asset mention", "Global macro driver", "General category context"}
    assert item["why_it_matters"].strip()
    assert item["impact_note"] == item["why_it_matters"]
    assert not PREDICTION_RE.search(item["why_it_matters"])


def test_explain_ranks_by_relevance_and_adds_notes(client: TestClient) -> None:
    d = client.post("/api/v1/explain", json={"movement_id": MOVEMENT}).json()
    events = d["events"]
    titles = [e["title"] for e in events]
    assert FUTURE_TITLE not in json.dumps(d)
    tiers = [e["relevance_tier"] for e in events]
    assert tiers == sorted(tiers)
    assert titles[0].startswith("Bitcoin slides")
    assert titles.index("Fed signals interest rate decision as Treasury yields rise") < titles.index(
        "A new member at the table: how Bulgaria euro adoption reshuffles the ECB"
    )
    assert [e["rank"] for e in events] == list(range(1, len(events) + 1))
    for e in events:
        _check_item(e)
        assert e["published_at_utc"] <= CUTOFF
        # Backwards-compatible existing fields.
        for key in ("article_id", "title", "category", "publisher", "url", "citations", "lag_hours"):
            assert key in e


def test_ask_citations_ranked_with_notes_and_no_leakage(client: TestClient) -> None:
    d = client.post(
        "/api/v1/ask",
        json={"question": "Why did it move?", "asset_id": "BTC", "as_of_date": AS_OF, "movement_id": MOVEMENT},
    ).json()
    news_cites = [c for c in d["citations"] if "relevance_tier" in c]
    assert news_cites
    assert news_cites[0]["title"].startswith("Bitcoin slides")
    tiers = [c["relevance_tier"] for c in news_cites]
    assert tiers == sorted(tiers)
    titles = [c["title"] for c in news_cites]
    if any(t.startswith("India") for t in titles):
        assert titles.index("Fed signals interest rate decision as Treasury yields rise") < titles.index(
            "India central bank keeps policy rates steady"
        )
    for c in news_cites:
        _check_item(c)
        assert c["url"].startswith(("http://", "https://"))
    body = json.dumps(d)
    assert FUTURE_TITLE not in body
    assert "Examples:" in d["answer"] and "Bitcoin slides" in d["answer"]


def test_scenarios_evidence_ranked_with_notes_and_no_leakage(client: TestClient) -> None:
    d = client.post(
        "/api/v1/news/scenarios",
        json={"asset_id": "BTC", "as_of_date": AS_OF, "movement_id": MOVEMENT, "lookback_hours": 72},
    ).json()
    assert d["scenarios"]
    assert d["scenarios"][0]["evidence"][0]["relevance_tier"] == "A"
    for s in d["scenarios"]:
        assert s["title"] and s["summary"]
        for e in s["evidence"]:
            _check_item(e)
            assert e["published_at_utc"] <= CUTOFF
            assert e["url"].startswith(("http://", "https://"))
    assert FUTURE_TITLE not in json.dumps(d)


def test_scenarios_llm_tailored_note_used_and_bad_note_falls_back(tmp_path: Path, client: TestClient, monkeypatch) -> None:
    from invest_edu_kg.services import invest_lab as invest_lab_module

    llm = TestClient(create_app(_settings(tmp_path, llm=True)))
    tailored = "Tailored note: ETF outflows can reduce a key demand channel for Bitcoin."
    payload = {
        "scenarios": [{"title": "Flows", "summary": "ETF flows shifted. Timing is context.", "evidence_ids": ["na_ccc00001", "na_ccc00002"]}],
        "evidence_notes": {"na_ccc00001": tailored, "na_ccc00002": "Bitcoin will rise for sure, guaranteed."},
    }

    class _Resp:
        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {"choices": [{"message": {"content": json.dumps(payload)}}]}

    monkeypatch.setattr(invest_lab_module.httpx, "post", lambda *a, **k: _Resp())
    d = llm.post(
        "/api/v1/news/scenarios",
        json={"asset_id": "BTC", "as_of_date": AS_OF, "movement_id": MOVEMENT},
    ).json()
    assert d["mode"] == "llm_synthesis"
    ev = {e["article_id"]: e for s in d["scenarios"] for e in s["evidence"]}
    assert ev["na_ccc00001"]["why_it_matters"] == tailored
    assert ev["na_ccc00002"]["why_it_matters"] != "Bitcoin will rise for sure, guaranteed."
    assert "opportunity cost" in ev["na_ccc00002"]["why_it_matters"] or "liquidity" in ev["na_ccc00002"]["why_it_matters"]
