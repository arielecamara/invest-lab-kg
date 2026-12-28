"""Phase 5A tests: data freshness, incremental refresh (mocked HTTP), and 7-day narrative buildup.

No live network calls: every HTTP/RSS/FRED response is served by FakeClient, and every
database lives under pytest's tmp_path.
"""

from __future__ import annotations

import csv
import json
import math
import shutil
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from invest_edu_kg.config import (
    find_project_root,
    load_event_categories,
    load_macro_series,
    load_pipeline_config,
    load_settings,
)
from invest_edu_kg.graph.build import build_and_save_graph
from invest_edu_kg.graph.neo4j_export import export_neo4j
from invest_edu_kg.ingestion.base import CachedResponse
from invest_edu_kg.ingestion.linking import link_events_and_macro
from invest_edu_kg.narrative_buildup import (
    compute_category_buildup,
    get_narrative_buildup,
    link_narrative_buildup,
)
from invest_edu_kg.refresh import get_data_freshness, refresh_incremental
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session

ROOT = find_project_root()
CFG = ROOT / "config"
NOW = datetime(2026, 3, 10, 12, 0, 0, tzinfo=UTC)


def make_settings(tmp_path: Path, fred_key: str | None = None):
    data = tmp_path / "data"
    base = load_settings(ROOT)
    return replace(
        base,
        data_dir=data,
        sqlite_path=data / "sqlite" / "invest_edu.db",
        cache_dir=data / "cache",
        graph_path=data / "graph" / "kg.json",
        neo4j_export_dir=data / "exports" / "neo4j",
        fred_api_key=fred_key,
        coingecko_demo_api_key=None,
    )


def ms(d: date, hour: int = 0) -> int:
    return int(datetime(d.year, d.month, d.day, hour, tzinfo=UTC).timestamp() * 1000)


class FakeClient:
    """Records requests and serves canned responses; never touches the network."""

    def __init__(self, *, yahoo_fails: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.yahoo_fails = yahoo_fails

    def close(self) -> None:
        pass

    def get_cached(self, *, source_key: str, url: str, cache_path: Path, params=None, headers=None,
                   min_delay_sec: float = 0.0, force_refresh: bool = False) -> CachedResponse:
        params = dict(params or {})
        self.calls.append({"source_key": source_key, "url": url, "params": params})
        body = self._body(url, params)
        return CachedResponse(url, "2026-03-10T12:00:00Z", 200, "x", "application/json", body, False)

    def _body(self, url: str, params: dict[str, Any]) -> str:
        if "coins/bitcoin/market_chart" in url:
            days = [date(2026, 3, 8), date(2026, 3, 9), date(2026, 3, 10)]
            return json.dumps({"prices": [[ms(d), 80000.0 + i * 100] for i, d in enumerate(days)]})
        if "pax-gold" in url:
            days = [date(2026, 3, 9), date(2026, 3, 10)]
            return json.dumps({"prices": [[ms(d), 2900.0 + i] for i, d in enumerate(days)]})
        if "finance.yahoo.com" in url:
            if self.yahoo_fails:
                raise RuntimeError("HTTP 429 Too Many Requests")
            days = [date(2026, 3, 6), date(2026, 3, 9), date(2026, 3, 10)]
            return json.dumps({"chart": {"result": [{
                "meta": {"symbol": "GC=F", "currency": "USD"},
                "timestamp": [ms(d, 5) // 1000 for d in days],
                "indicators": {"quote": [{"close": [2900.0, 2910.0, 2920.0]}]},
            }]}})
        if "gdeltproject.org" in url:
            return json.dumps({"articles": []})
        if "stlouisfed.org" in url:
            return json.dumps({"observations": [
                {"date": "2026-03-09", "value": "4.33", "realtime_start": "2026-03-10", "realtime_end": "2026-03-10"}
            ]})
        # RSS feeds
        return (
            '<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>'
            "<item><title>Federal Reserve holds interest rate steady</title>"
            "<link>https://www.federalreserve.gov/newsevents/pressreleases/monetary20260309a.htm</link>"
            "<pubDate>Mon, 09 Mar 2026 18:00:00 GMT</pubDate>"
            "<description>FOMC monetary policy statement.</description></item>"
            "</channel></rss>"
        )


def seed_db(settings, *, last_price: date, last_news: datetime, last_macro_rt: date | None) -> None:
    settings.ensure_data_dirs()
    init_db(settings.sqlite_path)
    with session(settings.sqlite_path) as conn:
        for aid, name, cls, src in (
            ("BTC", "Bitcoin", "crypto", "src_coingecko"),
            ("XAU", "Gold", "commodity", "yahoo_finance_gc_f"),
        ):
            repo.upsert_asset(conn, asset_id=aid, name=name, asset_class=cls, quote_currency="USD", price_source=src)
        for sid, stype in (("src_coingecko", "price_provider"), ("yahoo_finance_gc_f", "price_provider"),
                           ("src_fred", "macro_provider")):
            repo.upsert_source(conn, source_id=sid, source_type=stype, publisher=sid, title=sid,
                               url="https://example.org", retrieved_at_utc="2026-03-01T00:00:00Z")
        rows = []
        d = last_price - timedelta(days=9)
        i = 0
        while d <= last_price:
            for aid, src, px in (("BTC", "src_coingecko", 79000.0), ("XAU", "yahoo_finance_gc_f", 2880.0)):
                rows.append({"asset_id": aid, "observed_at_utc": f"{d.isoformat()}T23:59:59Z", "granularity": "1d",
                             "price": px + i, "currency": "USD", "source_id": sid_of(src),
                             "source_native_ts": None, "ingested_at_utc": "2026-03-01T00:00:00Z"})
            d += timedelta(days=1)
            i += 1
        repo.upsert_prices(conn, rows)
        add_article(conn, "na_seed0000000001", "Inflation cools as CPI slows", "inflation",
                    last_news.strftime("%Y-%m-%dT%H:%M:%SZ"), "reuters.com", 2)
        if last_macro_rt is not None:
            repo.upsert_macro_observation(conn, {
                "macro_id": "mo_DFF_20260306_" + last_macro_rt.strftime("%Y%m%d"),
                "series_id": "DFF", "name": "Federal Funds Effective Rate", "observation_date": last_macro_rt.isoformat(),
                "realtime_start": last_macro_rt.isoformat(), "realtime_end": "9999-12-31",
                "observed_at_utc": "2026-03-06T00:00:00Z",
                "released_at_utc": (last_macro_rt + timedelta(days=1)).isoformat() + "T00:00:00Z",
                "release_estimated": 0, "value": 4.33, "unit": "percent", "previous_value": None,
                "change_value": None, "source_id": "src_fred", "ingested_at_utc": "2026-03-07T00:00:00Z",
            })
        conn.commit()


def sid_of(src: str) -> str:
    return src


def add_article(conn, article_id: str, title: str, category: str, published: str, domain: str, tier: int | None,
                extra_categories: tuple[str, ...] = ()) -> None:
    sid = "src_" + article_id
    repo.upsert_source(conn, source_id=sid, source_type="news_article", publisher=domain, trust_tier=tier,
                       title=title, url=f"https://{domain}/{article_id}", published_at_utc=published,
                       retrieved_at_utc="2026-03-01T00:00:00Z")
    repo.upsert_news_article(
        conn, article_id=article_id, title=title, primary_category=category,
        categories=[category, *extra_categories], published_at_utc=published,
        url=f"https://{domain}/{article_id}", language="English", source_country=None,
        classifier="test", classifier_terms=None, terms_by_category=None,
        ingested_at_utc="2026-03-01T00:00:00Z",
    )
    repo.link_article_source(conn, article_id, sid)


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------

def test_freshness_fresh_and_stale(tmp_path: Path) -> None:
    s = make_settings(tmp_path)
    seed_db(s, last_price=date(2026, 3, 10), last_news=datetime(2026, 3, 10, 7, tzinfo=UTC),
            last_macro_rt=date(2026, 3, 10))
    fresh = get_data_freshness(s, now_utc=NOW)
    assert fresh["as_of_date"] == "2026-03-10"
    assert fresh["prices"]["BTC"]["days_behind"] == 0 and fresh["prices"]["XAU"]["is_stale"] is False
    assert fresh["news_articles"]["count"] == 1
    assert fresh["macro_observations"]["latest_realtime_start"] == "2026-03-10"
    assert fresh["is_stale"] is False and fresh["days_behind"] == 0
    assert fresh["knowledge_graph"]["present"] is False

    stale = get_data_freshness(s, now_utc=NOW + timedelta(days=3))
    assert stale["prices"]["BTC"]["days_behind"] == 3
    assert stale["prices"]["XAU"]["is_stale"] is True
    assert stale["news_articles"]["days_behind"] == 3
    assert stale["days_behind"] == 3 and stale["is_stale"] is True
    assert stale["price_days_behind"] == 3

    with session(s.sqlite_path) as conn:
        build_and_save_graph(conn, s.graph_path)
    kg = get_data_freshness(None, now_utc=NOW, sqlite_path=s.sqlite_path, graph_path=s.graph_path)["knowledge_graph"]
    assert kg["present"] is True and kg["schema_version"] == "1.2"
    assert kg["nodes_by_label"]["Asset"] == 2 and kg["built_at_utc"]
    json.dumps(stale)


def test_freshness_missing_database_is_stale(tmp_path: Path) -> None:
    s = make_settings(tmp_path)
    f = get_data_freshness(s, now_utc=NOW)
    assert f["database_present"] is False and f["is_stale"] is True
    assert f["prices"]["BTC"]["latest"] is None


# ---------------------------------------------------------------------------
# Incremental refresh (mocked)
# ---------------------------------------------------------------------------

def test_refresh_fetches_only_missing_delta_and_backs_up(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    s = make_settings(tmp_path, fred_key=None)
    seed_db(s, last_price=date(2026, 3, 7), last_news=datetime(2026, 3, 7, 9, tzinfo=UTC),
            last_macro_rt=date(2026, 3, 7))
    with session(s.sqlite_path) as conn:
        build_and_save_graph(conn, s.graph_path)
    client = FakeClient()
    res = refresh_incremental(s, now_utc=NOW, http_client=client, fred_api_key=None)

    assert res["backups"]["sqlite"] and Path(res["backups"]["sqlite"]).exists()
    assert res["backups"]["graph"] and Path(res["backups"]["graph"]).exists()
    assert Path(res["backups"]["sqlite"]).parent == s.data_dir / "backups"

    for key in ("btc_prices", "xau_prices", "news"):
        assert res["sources"][key]["from_date"] == "2026-03-08", key
        assert res["sources"][key]["to_date"] == "2026-03-10", key
        assert res["sources"][key]["delta_days"] == 3
        assert res["sources"][key]["already_up_to_date"] is False

    gdelt_calls = [c for c in client.calls if "gdeltproject.org" in c["url"]]
    assert gdelt_calls
    for c in gdelt_calls:
        assert c["params"]["startdatetime"] >= "20260308000000"
        assert c["params"]["enddatetime"] <= "20260310235959"
    btc_calls = [c for c in client.calls if "coins/bitcoin/market_chart" in c["url"]]
    assert btc_calls and all(int(c["params"]["days"]) == 3 for c in btc_calls)

    assert res["macro_skipped_no_key"] is True
    assert res["sources"]["macro"]["status"] == "skipped_no_key"
    assert not [c for c in client.calls if "stlouisfed.org" in c["url"]]

    conn = sqlite3.connect(s.sqlite_path)
    try:
        assert conn.execute("SELECT MAX(observed_at_utc) FROM prices WHERE asset_id='BTC'").fetchone()[0] == "2026-03-10T23:59:59Z"
        assert conn.execute("SELECT MAX(observed_at_utc) FROM prices WHERE asset_id='XAU'").fetchone()[0] == "2026-03-10T23:59:59Z"
        # Delta rows only: nothing before 2026-03-08 was inserted for BTC beyond the seed.
        assert conn.execute("SELECT COUNT(*) FROM prices WHERE asset_id='BTC'").fetchone()[0] == 10 + 3
        assert conn.execute("SELECT COUNT(*) FROM macro_observations").fetchone()[0] == 1
    finally:
        conn.close()
    kg = json.loads(s.graph_path.read_text())
    assert kg["graph"]["schema_version"] == "1.2"
    assert res["neo4j_export"]["schema_version"] == "1.2"
    assert res["freshness_after"]["prices"]["BTC"]["days_behind"] == 0
    json.dumps(res)


def test_refresh_loads_fred_delta_when_key_set(tmp_path: Path) -> None:
    s = make_settings(tmp_path, fred_key="test-key-not-real")
    seed_db(s, last_price=date(2026, 3, 10), last_news=datetime(2026, 3, 10, 9, tzinfo=UTC),
            last_macro_rt=date(2026, 3, 8))
    client = FakeClient()
    res = refresh_incremental(s, now_utc=NOW, http_client=client)
    assert res["macro_skipped_no_key"] is False
    assert res["sources"]["macro"]["from_date"] == "2026-03-09"
    fred_calls = [c for c in client.calls if "stlouisfed.org" in c["url"]]
    assert fred_calls
    for c in fred_calls:
        assert c["params"]["observation_start"] == "2026-03-09"
        assert c["params"]["realtime_start"] == "2026-03-09"
    assert res["sources"]["macro"]["observations_added"] >= 1
    # Other sources were already current: no price/news requests.
    assert res["sources"]["btc_prices"]["already_up_to_date"] is True
    assert not [c for c in client.calls if "gdeltproject.org" in c["url"] or "market_chart" in c["url"]]


def test_refresh_noop_when_up_to_date(tmp_path: Path) -> None:
    s = make_settings(tmp_path, fred_key="test-key-not-real")
    seed_db(s, last_price=date(2026, 3, 10), last_news=datetime(2026, 3, 10, 9, tzinfo=UTC),
            last_macro_rt=date(2026, 3, 10))
    client = FakeClient()
    res = refresh_incremental(s, now_utc=NOW, http_client=client)
    assert client.calls == []
    assert res["any_source_fetched"] is False
    for key in ("btc_prices", "xau_prices", "news", "macro"):
        assert res["sources"][key]["already_up_to_date"] is True
        assert res["sources"][key]["delta_days"] == 0
    assert Path(res["backups"]["sqlite"]).exists()


def test_refresh_gold_falls_back_to_pax_gold_on_yahoo_failure(tmp_path: Path) -> None:
    s = make_settings(tmp_path, fred_key=None)
    seed_db(s, last_price=date(2026, 3, 8), last_news=datetime(2026, 3, 10, 9, tzinfo=UTC),
            last_macro_rt=None)
    client = FakeClient(yahoo_fails=True)
    res = refresh_incremental(s, now_utc=NOW, http_client=client, fred_api_key=None)
    xau = res["sources"]["xau_prices"]
    assert xau["from_date"] == "2026-03-09"
    assert xau["fallback_used"] is True
    conn = sqlite3.connect(s.sqlite_path)
    try:
        rows = dict(conn.execute("SELECT observed_at_utc, source_id FROM prices WHERE asset_id='XAU'").fetchall())
    finally:
        conn.close()
    assert rows["2026-03-08T23:59:59Z"] == "yahoo_finance_gc_f"
    assert rows["2026-03-09T23:59:59Z"] == "src_coingecko_pax_gold"
    assert rows["2026-03-10T23:59:59Z"] == "src_coingecko_pax_gold"


# ---------------------------------------------------------------------------
# 7-day narrative buildup
# ---------------------------------------------------------------------------

MV_DATE = date(2026, 6, 20)


def buildup_db(tmp_path: Path, *, baseline: bool = True) -> Path:
    db = tmp_path / "buildup.db"
    init_db(db)
    with session(db) as conn:
        repo.upsert_asset(conn, asset_id="XAU", name="Gold", asset_class="commodity", quote_currency="USD",
                          price_source="yahoo_finance_gc_f")
        repo.upsert_price_movement(conn, {
            "movement_id": "pm_XAU_20260620T235959Z", "asset_id": "XAU",
            "window_start_utc": "2026-06-19T23:59:59Z", "window_end_utc": "2026-06-20T23:59:59Z",
            "start_price": 2800.0, "end_price": 2860.0, "return_pct": 2.14, "direction": "up",
            "threshold_pct": 1.5, "detection_rule": "daily_close_to_close_abs_return_v1",
            "detected_at_utc": "2026-06-21T00:00:00Z",
        })
        n = 0

        def art(day_offset: int, hour: int, tier: int, cat: str = "inflation", domain: str = "reuters.com"):
            nonlocal n
            n += 1
            d = MV_DATE - timedelta(days=day_offset)
            add_article(conn, f"na_b{n:014d}", f"{cat} story {n}", cat,
                        f"{d.isoformat()}T{hour:02d}:00:00Z", domain, tier)

        if baseline:
            for off in (37, 30, 22, 15, 9):  # 5 baseline articles -> avg 0.1667/day
                art(off, 10, 2)
        # Buildup window days -7..-2: inflation elevated on days -6, -4, -3.
        for off, cnt in ((6, 3), (4, 3), (3, 2)):
            for _ in range(cnt):
                art(off, 9, 2)
        art(5, 9, 3, domain="coindesk.com")  # Tier 3 inside buildup window: counted, never linked
        art(5, 10, 3, domain="coindesk.com")
        # 24h immediate window article (day -1) and movement-day article.
        art(1, 12, 2)
        art(0, 10, 1, domain="federalreserve.gov")
        # Future article after the movement: never linked.
        d = MV_DATE + timedelta(days=1)
        n += 1
        add_article(conn, f"na_b{n:014d}", "inflation after", "inflation", f"{d.isoformat()}T10:00:00Z", "reuters.com", 2)
        conn.commit()
    return db


def run_linking(db: Path) -> dict[str, Any]:
    with session(db) as conn:
        return link_events_and_macro(conn, load_pipeline_config(CFG), load_event_categories(CFG), load_macro_series(CFG))


def test_buildup_links_windows_and_tiers(tmp_path: Path) -> None:
    db = buildup_db(tmp_path)
    res = run_linking(db)
    assert res["article_movement_links"] == 2
    conn = sqlite3.connect(db)
    try:
        assert {r[0] for r in conn.execute("SELECT window FROM article_movement_links")} == {"24h_immediate"}
        rows = conn.execute(
            "SELECT b.article_id, b.window, b.in_window, b.trust_tier, b.link_rule, b.lag_hours, n.published_at_utc "
            "FROM article_movement_buildup_links b JOIN news_articles n USING(article_id)"
        ).fetchall()
        assert len(rows) == 8
        for _aid, window, in_window, tier, rule, lag, pub in rows:
            assert window == "7d_buildup" and in_window == 0
            assert tier in (1, 2)
            assert rule == "strict_utc_buildup_7d_v1" and lag > 0
            offset = (MV_DATE - date.fromisoformat(pub[:10])).days
            assert 2 <= offset <= 7
            assert pub <= "2026-06-20T23:59:59Z"
        stats = conn.execute(
            "SELECT triggered, days_elevated, buildup_ratio, baseline_30d_avg FROM movement_narrative_buildup "
            "WHERE category = 'inflation'"
        ).fetchone()
        assert stats[0] == 1 and stats[1] >= 2 and stats[2] >= 1.5
    finally:
        conn.close()


def test_buildup_graph_and_neo4j_v12(tmp_path: Path) -> None:
    db = buildup_db(tmp_path)
    run_linking(db)
    kg_path = tmp_path / "kg.json"
    out = tmp_path / "neo4j"
    with session(db) as conn:
        build_and_save_graph(conn, kg_path)
    manifest = export_neo4j(out, graph_path=kg_path)
    kg = json.loads(kg_path.read_text())
    assert kg["graph"]["schema_version"] == "1.2"
    assert manifest["schema_version"] == "1.2"
    assoc = [e for e in kg["links"] if e["type"] == "ASSOCIATED_WITH"]
    windows = {e["window"] for e in assoc}
    assert windows == {"24h_immediate", "7d_buildup"}
    buildup = [e for e in assoc if e["window"] == "7d_buildup"]
    assert len(buildup) == 8
    for e in buildup:
        assert isinstance(e["buildup_ratio"], float) and math.isfinite(e["buildup_ratio"])
        assert isinstance(e["days_elevated"], int)
        assert isinstance(e["baseline_30d_avg"], float)
        assert e["in_window"] is False
    for e in assoc:
        if e["window"] == "24h_immediate":
            assert e["buildup_ratio"] is None
    with (out / "rels_ASSOCIATED_WITH.csv").open() as fh:
        rows = list(csv.DictReader(fh))
    assert {"window", "buildup_ratio:double", "days_elevated:int", "baseline_30d_avg:double"} <= set(rows[0])
    assert sum(1 for r in rows if r["window"] == "7d_buildup") == 8
    assert "r.window" in (out / "import.cypher").read_text()
    assert "Schema v1.2" in (out / "import.cypher").read_text()


def test_narrative_buildup_summary(tmp_path: Path) -> None:
    db = buildup_db(tmp_path)
    run_linking(db)
    out = get_narrative_buildup(db, "pm_XAU_20260620T235959Z", categories_config=load_event_categories(CFG))
    assert out["found"] is True and out["detected"] is True
    assert [c["category"] for c in out["elevated_categories"]] == ["inflation"]
    assert out["article_count"] == 8
    assert all(a["trust_tier"] <= 2 and a["window"] == "7d_buildup" for a in out["articles"])
    assert "inflation" in out["summary"].lower() and "does not imply causation" in out["summary"]
    json.dumps(out)
    missing = get_narrative_buildup(db, "pm_missing")
    assert missing["found"] is False and missing["detected"] is False


def test_sparse_baseline_is_finite() -> None:
    params = {
        "buildup_start_days": 7, "buildup_end_days": 2, "baseline_start_days": 37, "baseline_end_days": 8,
        "buildup_min_ratio": 1.5, "buildup_min_days_elevated": 2, "buildup_min_articles": 2,
        "buildup_max_trust_tier": 2, "buildup_baseline_floor": 0.0333,
    }
    empty = compute_category_buildup({}, MV_DATE, params)
    assert empty["baseline_sparse"] is True and empty["triggered"] is False
    assert math.isfinite(empty["buildup_ratio"]) and empty["buildup_ratio"] == 0.0
    counts = {MV_DATE - timedelta(days=5): 2, MV_DATE - timedelta(days=3): 2}
    sparse = compute_category_buildup(counts, MV_DATE, params)
    assert sparse["baseline_sparse"] is True
    assert math.isfinite(sparse["buildup_ratio"]) and sparse["buildup_ratio"] >= 1.5
    assert sparse["days_elevated"] == 2 and sparse["triggered"] is True
    json.dumps(sparse, allow_nan=False)


def test_sparse_baseline_db_links_and_no_future(tmp_path: Path) -> None:
    db = buildup_db(tmp_path, baseline=False)
    run_linking(db)
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute("SELECT buildup_ratio, baseline_30d_avg FROM article_movement_buildup_links").fetchall()
        assert rows
        assert all(math.isfinite(r[0]) and r[1] == 0.0 for r in rows)
        future = conn.execute(
            "SELECT COUNT(*) FROM article_movement_buildup_links b JOIN news_articles n USING(article_id) "
            "JOIN price_movements p USING(movement_id) WHERE n.published_at_utc > p.window_end_utc"
        ).fetchone()[0]
        assert future == 0
        assert conn.execute("SELECT SUM(baseline_sparse) FROM movement_narrative_buildup").fetchone()[0] >= 1
    finally:
        conn.close()
    kg = json.loads((lambda p: (build_graph(db, p), p.read_text())[1])(tmp_path / "kg.json"))
    json.dumps(kg, allow_nan=False)


def build_graph(db: Path, path: Path) -> None:
    with session(db) as conn:
        build_and_save_graph(conn, path)


def test_additive_window_migration_preserves_links(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE article_movement_links (
          article_id TEXT NOT NULL, movement_id TEXT NOT NULL, lag_hours REAL NOT NULL,
          in_window INTEGER NOT NULL, category_match INTEGER NOT NULL, link_rule TEXT NOT NULL,
          PRIMARY KEY (article_id, movement_id));
        INSERT INTO article_movement_links VALUES ('a1', 'm1', 1.0, 1, 1, 'strict_utc_lookback_24h_v1');
        """
    )
    conn.commit()
    conn.close()
    init_db(db)
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT article_id, window FROM article_movement_links").fetchall() == [("a1", "24h_immediate")]
    finally:
        conn.close()
