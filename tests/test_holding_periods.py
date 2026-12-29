"""Start & Learn holding-period statistics, read-only endpoint, and UI hooks."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.config import Settings, find_project_root
from invest_edu_kg.services import holding_periods as hp
from invest_edu_kg.storage.db import init_db, session

WEB = find_project_root() / "src" / "invest_edu_kg" / "web"
START = date(2024, 1, 5)  # Friday


def rows(values: dict[int, float]) -> list[dict[str, object]]:
    return [
        {"observed_at_utc": f"{(START + timedelta(days=offset)).isoformat()}T23:59:59Z", "price": price}
        for offset, price in values.items()
    ]


def period(data: list[dict[str, object]], asset: str, days: int) -> dict:
    periods, _ = hp.compute_windows(data, asset)
    return next(p for p in periods if p["days"] == days)


def test_daily_statistics_use_strict_gains_and_median() -> None:
    # Returns: +10%, -10%, 0%, +50%.
    p = period(rows({0: 100, 1: 110, 2: 99, 3: 99, 4: 148.5}), "BTC", 1)
    assert p["windows"] == 4
    assert p["gains"] == 2
    assert p["gain_share_pct"] == pytest.approx(50)
    assert p["median_return_pct"] == pytest.approx(5)
    assert p["worst_return_pct"] == pytest.approx(-10)
    assert p["best_return_pct"] == pytest.approx(50)


@pytest.mark.parametrize("days", [1, 7, 30, 365])
def test_each_horizon_uses_all_completed_calendar_windows(days: int) -> None:
    last = days + 2
    data = rows({i: 100 + i for i in range(last + 1)})
    p = period(list(reversed(data)), "BTC", days)
    expected = [((100 + i + days) / (100 + i) - 1) * 100 for i in range(3)]
    assert p["windows"] == 3
    assert p["gain_share_pct"] == 100
    assert p["median_return_pct"] == pytest.approx(expected[1])
    assert p["worst_return_pct"] == pytest.approx(expected[2])
    assert p["best_return_pct"] == pytest.approx(expected[0])


def test_gold_uses_previous_close_for_gaps_and_next_trading_day_for_one_day() -> None:
    # Friday 5 Jan, Monday 8 Jan, Wednesday 10 Jan, Thursday 11 Jan.
    data = rows({0: 100, 3: 120, 5: 90, 6: 108})
    week = period(data + rows({8: 110}), "XAU", 7)
    # Friday + 7 days is Friday 12 Jan, which has no close: use Thursday 11 Jan.
    assert week["windows"] == 1
    assert week["median_return_pct"] == pytest.approx(8)

    daily = period(data, "XAU", 1)
    assert daily["windows"] == 3
    assert daily["best_return_pct"] == pytest.approx(20)
    assert daily["worst_return_pct"] == pytest.approx(-25)
    assert daily["median_return_pct"] == pytest.approx(20)

    month = period(rows({0: 100, 3: 120, 28: 130, 31: 140, 32: 150}), "XAU", 30)
    assert month["windows"] == 1
    assert month["median_return_pct"] == pytest.approx(30)


def test_empty_and_short_series_have_no_invented_results() -> None:
    periods, _ = hp.compute_windows([], "BTC")
    assert all(p["windows"] == 0 and p["median_return_pct"] is None for p in periods)
    payload = hp.build_payload({"BTC": rows({0: 100, 1: 101})})
    assert payload["assets"]["BTC"]["periods"][-1]["windows"] == 0
    assert "not enough" in payload["assets"]["BTC"]["takeaways"][0]
    assert "not enough" in payload["assets"]["XAU"]["takeaways"][0]


def test_takeaways_follow_the_data() -> None:
    rising = hp.build_payload({"BTC": rows({i: 100 + i for i in range(368)})})
    falling = hp.build_payload({"BTC": rows({i: 1000 - i for i in range(368)})})
    up = rising["assets"]["BTC"]
    down = falling["assets"]["BTC"]
    assert len(up["takeaways"]) == 2
    assert "100.0%" in up["takeaways"][0]
    assert hp.format_return(up["periods"][-1]["worst_return_pct"]) in up["takeaways"][0]
    assert "0.0%" in down["takeaways"][0]
    assert "−" in down["takeaways"][0]
    assert "worst 1-year result was still" in down["takeaways"][0]
    assert up["takeaways"] != down["takeaways"]


def settings(tmp_path: Path, db: Path) -> Settings:
    root = find_project_root()
    graph = tmp_path / "kg.json"
    graph.write_text('{"nodes": [], "links": []}', encoding="utf-8")
    return Settings(
        project_root=root,
        config_dir=root / "config",
        data_dir=tmp_path,
        sqlite_path=db,
        paper_portfolio_db_path=tmp_path / "paper.db",
        cache_dir=tmp_path / "cache",
        graph_path=graph,
        neo4j_export_dir=tmp_path / "neo4j",
        coingecko_demo_api_key=None,
        fred_api_key=None,
    )


@pytest.fixture()
def market(tmp_path: Path) -> Path:
    db = tmp_path / "market.db"
    init_db(db)
    with session(db) as conn:
        conn.executemany(
            "INSERT INTO assets (asset_id, name, asset_class, quote_currency, price_source, description) VALUES (?, ?, ?, 'USD', 'test', '')",
            [("BTC", "Bitcoin", "crypto"), ("XAU", "Gold", "commodity")],
        )
        conn.executemany(
            """INSERT INTO sources (source_id, source_type, publisher, trust_tier, title, url, retrieved_at_utc)
               VALUES (?, 'price_provider', ?, 1, 'Prices', ?, '2026-01-01T00:00:00Z')""",
            [
                ("cg", "CoinGecko", "https://www.coingecko.com/en/api"),
                ("yb", "Yahoo Finance (BTC-USD Daily Spot)", "https://query2.finance.yahoo.com/v8/finance/chart/BTC-USD"),
                ("yg", "Yahoo Finance (GC=F Gold Futures)", "https://query2.finance.yahoo.com/v8/finance/chart/GC=F"),
            ],
        )
        data = []
        for i in range(371):
            day = START + timedelta(days=i)
            ts = f"{day.isoformat()}T23:59:59Z"
            data.append(("BTC", ts, "1d", 100.0 + i, "yb" if i < 100 else "cg", ts))
            if day.weekday() < 5:
                data.append(("XAU", ts, "1d", 200.0 + (i % 11), "yg", ts))
        data.append(("BTC", "2024-01-05T12:00:00Z", "1h", 999999.0, "cg", "2024-01-05T12:00:00Z"))
        conn.executemany(
            """INSERT INTO prices (asset_id, observed_at_utc, granularity, price, source_id, ingested_at_utc)
               VALUES (?, ?, ?, ?, ?, ?)""",
            data,
        )
    return db


def test_endpoint_returns_statistics_and_actual_sources_without_writing(tmp_path: Path, market: Path) -> None:
    def logical() -> list[str]:
        with sqlite3.connect(market) as conn:
            return list(conn.iterdump())

    before = logical()
    with TestClient(create_app(settings(tmp_path, market))) as client:
        response = client.get("/api/v1/learn/holding-periods")
        assert response.status_code == 200
        d = response.json()
        assert client.post("/api/v1/learn/holding-periods").status_code == 405
    assert d["horizon_basis"] == "calendar_days"
    btc = d["assets"]["BTC"]["periods"]
    assert [p["days"] for p in btc] == [1, 7, 30, 365]
    assert [p["windows"] for p in btc] == [370, 364, 341, 6]
    assert btc[3]["best_return_pct"] == pytest.approx(365)
    assert [s["name"] for s in d["assets"]["BTC"]["sources"]] == ["Yahoo Finance (BTC-USD)", "CoinGecko"]
    assert [s["count"] for s in d["assets"]["BTC"]["sources"]] == [100, 271]
    assert d["assets"]["XAU"]["sources"][0]["name"] == "Yahoo Finance Gold Futures (GC=F)"
    assert "overlap heavily" in d["caveat"]
    assert logical() == before


def test_cache_reuses_results_and_invalidates_on_price_and_source_changes(market: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    original = hp.build_payload

    def counted(data):
        calls.append(1)
        return original(data)

    monkeypatch.setattr(hp, "build_payload", counted)
    service = hp.HoldingPeriodsService(market)
    first = service.get()
    first["assets"]["BTC"]["name"] = "changed by caller"
    second = service.get()
    assert len(calls) == 1
    assert second["assets"]["BTC"]["name"] == "Bitcoin"

    with session(market) as conn:
        conn.execute("UPDATE prices SET price = 1 WHERE asset_id = 'BTC' AND observed_at_utc = '2024-01-06T23:59:59Z'")
    third = service.get()
    assert len(calls) == 2
    assert third["data_fingerprint"] != first["data_fingerprint"]
    assert third["assets"]["BTC"]["periods"][0]["worst_return_pct"] == pytest.approx(-99)

    with session(market) as conn:
        conn.execute("UPDATE sources SET publisher = 'Other provider' WHERE source_id = 'yg'")
    fourth = service.get()
    assert len(calls) == 3
    assert fourth["assets"]["XAU"]["sources"][0]["name"] == "Other provider"

    service.clear()
    service.get()
    assert len(calls) == 4


def test_endpoint_missing_database_is_unavailable_and_creates_nothing(tmp_path: Path) -> None:
    db = tmp_path / "missing" / "market.db"
    with TestClient(create_app(settings(tmp_path, db))) as client:
        response = client.get("/api/v1/learn/holding-periods")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "PRICES_UNAVAILABLE"
    assert not db.exists()


def test_ui_has_section_toggle_tooltips_and_refresh_hooks() -> None:
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    learn = html[html.index('id="view-learn"'):html.index('id="view-replay"')]
    assert 'id="holding-periods"' in learn
    assert "Hold longer or shorter?" in learn
    assert 'href="#holding-periods"' not in learn
    for view in ("both", "BTC", "XAU"):
        assert f'data-hp-view="{view}"' in learn
    assert "/api/v1/learn/holding-periods" in js
    refresh = js[js.index("async function reloadAfterRefresh()"):js.index("async function confirmRefresh()")]
    assert "loadHoldingPeriods();" in refresh
    for asset in ("styles.css", "app.js", "tooltips.js"):
        assert f'"/{asset}?v=1.4.3"' in html


def test_ui_renders_asset_blocks_and_accessible_tooltips(market: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    payload = hp.HoldingPeriodsService(market).get()
    payload["assets"]["BTC"]["sources"][0]["name"] = "<script>alert(1)</script>"
    payload["assets"]["BTC"]["sources"][0]["url"] = "javascript:alert(1)"
    js = (WEB / "app.js").read_text(encoding="utf-8")
    code = js[js.index("  /* ---------- v1.3.1: Start & Learn holding periods"):js.index("  /* ---------- end holding periods ---------- */")]
    helpers = js[js.index("  const esc = "):js.index("  /* News relevance metadata")]
    script = """
const rootEl = {innerHTML:''};
const summaryEl = {innerHTML:''};
const buttons = ['both','BTC','XAU'].map(v => ({dataset:{hpView:v}, attrs:{}, addEventListener(){}, setAttribute(k,x){this.attrs[k]=x;}}));
const $ = s => s === '#holding-periods-content' ? rootEl : s === '#holding-periods-summary' ? summaryEl : null;
const $$ = s => s === '[data-hp-view]' ? buttons : [];
const window = {matchMedia(){return {matches:false};}, location:{origin:'http://localhost'}};
const fmtDay = s => s;
""" + helpers + code + "\nHP.data=" + json.dumps(payload) + """;
const output={};
for (const view of ['both','BTC','XAU']) { HP.view=view; renderHoldingPeriods(); output[view]=rootEl.innerHTML; }
output.pressed=buttons.map(b=>b.attrs['aria-pressed']);
output.summary=summaryEl.innerHTML;
output.tips=require(TOOLTIP_PATH).STATIC_TIPS;
console.log(JSON.stringify(output));
""".replace("TOOLTIP_PATH", json.dumps(str(WEB / "tooltips.js")))
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20, check=False)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert 'data-hp-asset="BTC"' in out["both"] and 'data-hp-asset="XAU"' in out["both"]
    assert 'data-hp-asset="BTC"' in out["BTC"] and 'data-hp-asset="XAU"' not in out["BTC"]
    assert 'data-hp-asset="XAU"' in out["XAU"] and 'data-hp-asset="BTC"' not in out["XAU"]
    assert out["pressed"] == ["false", "false", "true"]
    assert "<script>" not in out["both"] and "javascript:" not in out["both"]
    assert "&lt;script&gt;" in out["both"]
    for text in ("Ended with a gain", "Median return", "Worst return", "Best return", "Number of periods", "Sources of daily closing prices"):
        assert text in out["both"]
    html = (WEB / "index.html").read_text(encoding="utf-8")
    used = set(re.findall(r'data-hp-tip="(holding-[a-z]+)"', html + out["both"]))
    assert {"holding-rolling", "holding-median", "holding-gain", "holding-windows"} <= used
    for key in used:
        assert out["tips"][key]["text"]
    tips = (WEB / "tooltips.js").read_text(encoding="utf-8")
    assert '#view-learn .lesson #holding-periods #holding-periods-more [data-hp-tip]' in tips
    assert "data-hp-tip" not in out["summary"]
    assert "Keep in mind" not in out["both"]
    summary = re.findall(r'<tr data-hp-summary="(BTC|XAU)"><th scope="row">([^<]+)</th>(.*?)</tr>', out["summary"])
    assert [(asset, name) for asset, name, _ in summary] == [("BTC", "Bitcoin"), ("XAU", "Gold")]
    for asset, _, cells in summary:
        expected = []
        for days in (1, 30, 365):
            period = next(p for p in payload["assets"][asset]["periods"] if p["days"] == days)
            expected.append(f'{period["gain_share_pct"]:.1f}%' if period["windows"] else "&ndash;")
        assert re.findall(r"<td>(.*?)</td>", cells) == expected


def test_holding_periods_only_in_first_step_with_collapsed_details() -> None:
    markup = (WEB / "index.html").read_text(encoding="utf-8")
    learn = markup[markup.index('id="view-learn"'):markup.index('id="view-replay"')]
    lessons = re.findall(r'<article class="lesson"[^>]*>(.*?)</article>', learn, re.S)
    assert len(lessons) == 5
    assert 'id="holding-periods"' in lessons[0]
    assert lessons[0].index("Risk and time.") < lessons[0].index('id="holding-periods"')
    for lesson in lessons[1:]:
        assert "holding-periods" not in lesson
    assert markup.count('id="holding-periods"') == 1
    assert "Compare holding periods with real prices" not in markup

    section = lessons[0][lessons[0].index('id="holding-periods"'):]
    before, after = section.split('<details class="hp-more" id="holding-periods-more">', 1)
    assert "How often would buying and holding have ended with a gain?" in before
    assert 'id="holding-periods-summary"' in before
    assert before.count("Past results do not guarantee future results.") == 1
    assert "data-hp-tip" not in before and "data-hp-view" not in before
    assert '<span class="hp-more-open">Show more</span>' in after
    for text in ("data-hp-view", 'data-hp-tip="holding-rolling"', 'id="holding-periods-content"'):
        assert text in after
    assert "7 days" in after
