"""v1.3 daily agent advice, track record, endpoints, and UI hooks."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.services import advice
from invest_edu_kg.services.direct_answer import DirectionReader, classify_probabilities
from test_phase6a_walk_forward import build_synth_db, make_settings

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "invest_edu_kg" / "web"


def _settings(tmp_path: Path, days: int = 260):
    s = make_settings(tmp_path)
    s.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    build_synth_db(s.sqlite_path, days=days)
    return s


def _append_future(db: Path, after: date, days: int = 20) -> None:
    conn = sqlite3.connect(db)
    try:
        for aid, base in (("BTC", 60000.0), ("XAU", 2600.0)):
            for i in range(1, days + 1):
                d = after + timedelta(days=i)
                px = base * (1.0 + 0.02 * ((i % 5) - 2))
                conn.execute(
                    "INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc) "
                    "VALUES (?, ?, '1d', ?, 'USD', 'src_px', '2026-01-01T00:00:00Z')",
                    (aid, f"{d.isoformat()}T23:59:59Z", px),
                )
        for i in range(1, days + 1):
            d = after + timedelta(days=i)
            aid = f"na_future_{i:04d}"
            conn.execute(
                "INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc) "
                "VALUES (?, ?, 'inflation', ?, ?, 'test', '2026-01-01T00:00:00Z')",
                (aid, f"Future {i}", f"{d.isoformat()}T10:00:00Z", f"https://example.org/{aid}"),
            )
            conn.execute("INSERT INTO article_categories (article_id, category) VALUES (?, 'inflation')", (aid,))
        conn.commit()
    finally:
        conn.close()


def test_advice_matches_chat_decision_and_is_point_in_time(tmp_path):
    s = _settings(tmp_path)
    assert advice.precompute(s)["status"] == "ready"
    hist = advice.load_cached(s)
    reader = DirectionReader(s, s.sqlite_path)
    for asset in ("BTC", "XAU"):
        rows = hist["assets"][asset]
        advised = [r for r in rows if r["advice"]]
        assert advised, asset
        for r in advised[::15] + advised[-3:]:
            m = reader.get(asset, r["date"])
            assert m is not None
            assert m["probabilities"] == r["probabilities"]
            assert r["advice"] == classify_probabilities(m["probabilities"]["logistic_l2"], m["probabilities"]["hist_gb_shallow"])
            assert r["advice"] in {"Buy", "Sell", "Wait"}
            assert r["trained_through"] <= r["date"]
            assert "trained on data up to" in r["reason"]


def test_advice_for_day_does_not_change_when_later_data_is_added(tmp_path):
    s = _settings(tmp_path)
    advice.precompute(s)
    before = advice.load_cached(s)
    last = date.fromisoformat(before["assets"]["BTC"][-1]["date"])
    cutoff = (last - timedelta(days=10)).isoformat()
    _append_future(s.sqlite_path, last)
    res = advice.precompute(s)
    assert res["status"] == "ready" and res["cached"] is False
    after = advice.load_cached(s)
    for asset in ("BTC", "XAU"):
        old = {r["date"]: r for r in before["assets"][asset] if r["date"] <= cutoff}
        new = {r["date"]: r for r in after["assets"][asset]}
        assert len(after["assets"][asset]) > len(before["assets"][asset])
        for d, r in old.items():
            assert new[d]["advice"] == r["advice"], (asset, d)
            assert new[d]["probabilities"] == r["probabilities"], (asset, d)
            assert new[d].get("reason") == r.get("reason")


def _row(d, close, adv, fwd=None, up=None):
    return {"date": d, "close": close, "advice": adv, "forward_return_pct": fwd, "outcome_up": up}


def test_follow_advice_strategy_executes_next_close():
    # Advice: d0 Buy, d1 Sell, d2 Wait, d3 Buy.
    rows = [
        _row("2026-01-01", 100.0, "Buy"),
        _row("2026-01-02", 110.0, "Sell"),
        _row("2026-01-03", 121.0, "Wait"),
        _row("2026-01-04", 121.0, "Buy"),
        _row("2026-01-05", 133.1, "Wait"),
    ]
    sim = advice.simulate_follow_advice(rows, 0, 4)
    # Position over (d1,d2] follows d0 Buy: +10%. Over (d2,d3] follows d1 Sell: cash.
    # Over (d3,d4] follows d2 Wait: keeps cash. So final = 11000.
    assert sim["follow_advice"]["final_value"] == pytest.approx(11000.0)
    assert sim["follow_advice"]["total_return_pct"] == pytest.approx(10.0)
    assert sim["buy_and_hold"]["final_value"] == pytest.approx(13310.0)
    assert sim["buy_and_hold"]["max_drawdown_pct"] == pytest.approx(0.0)


def test_wait_keeps_previous_position_and_drawdown():
    rows = [
        _row("2026-01-01", 100.0, "Buy"),
        _row("2026-01-02", 100.0, "Wait"),
        _row("2026-01-03", 120.0, "Wait"),
        _row("2026-01-04", 90.0, "Sell"),
        _row("2026-01-05", 80.0, None),
    ]
    sim = advice.simulate_follow_advice(rows, 0, 4)
    # Held from d1->d2 (flat), d2->d3 (+20% -> 12000), d3->d4 (-25% -> 9000), d4->d5 cash.
    vals = [p["value"] for p in sim["curve"]]
    assert vals == pytest.approx([10000, 10000, 12000, 9000, 8000])
    assert sim["follow_advice"]["max_drawdown_pct"] == pytest.approx(-33.33, abs=0.01)


def test_track_record_counts_and_hit_rate():
    rows = [
        _row("2026-01-01", 100, "Buy", 2.0, 1),
        _row("2026-01-02", 101, "Buy", -1.0, 0),
        _row("2026-01-03", 102, "Sell", -3.0, 0),
        _row("2026-01-04", 103, "Sell", 1.0, 1),
        _row("2026-01-05", 104, "Sell", -2.0, 0),
        _row("2026-01-06", 105, "Wait", 5.0, 1),
        _row("2026-01-07", 106, "Buy", None, None),
    ]
    st = advice._window_stats(rows, None)
    assert st["counts"] == {"Buy": 3, "Sell": 3, "Wait": 1}
    assert st["scored_days"] == 5 and st["hits"] == 3
    assert st["hit_rate_pct"] == pytest.approx(60.0)
    assert st["avg_7d_return_after_buy_pct"] == pytest.approx(0.5)
    assert st["avg_7d_return_after_sell_pct"] == pytest.approx(-1.333, abs=1e-3)
    v = advice.verdict_sentence("Bitcoin", st, "Full history")
    assert "following the advice would have" in v and "pp" in v


def test_legacy_advice_cache_is_read_with_english_labels(tmp_path, monkeypatch):
    import json
    import re

    s = _settings(tmp_path, days=5)
    rows = [
        _row("2026-01-01", 100.0, "Compra", 2.0, 1),
        _row("2026-01-02", 102.0, "Venda", -3.0, 0),
        _row("2026-01-03", 99.0, "Esperar", 1.0, 1),
        _row("2026-01-04", 100.0, None),
    ]
    for row in rows:
        row.update({"probabilities": None, "train_size": 0, "trained_through": None, "reason": "Test reason."})
    translated = {"Compra": "Buy", "Venda": "Sell", "Esperar": "Wait", None: None}
    english = [{**row, "advice": translated[row["advice"]]} for row in rows]
    expected = advice.build_track_record("BTC", english)
    legacy = json.loads(json.dumps(expected))
    legacy["strategy_note"] = (
        "Follow the advice: hold the asset while the advice is Compra, hold cash while it is Venda, "
        "and keep the previous position on Esperar."
    )
    stat_keys = {new: old for old, new in advice.LEGACY_STAT_KEYS.items()}
    old_labels = {new: old for old, new in advice.LEGACY_LABELS.items()}
    for window in legacy["windows"].values():
        window["counts"] = {old_labels[k]: v for k, v in window["counts"].items()}
        for key in list(window):
            if key in stat_keys:
                window[stat_keys[key]] = window.pop(key)
    advice._atomic_write(
        advice.advice_cache_dir(s) / "advice_history.json",
        {"version": advice.CACHE_VERSION, "fingerprint": "legacy", "assets": {"BTC": rows}, "track_record": {"BTC": legacy}},
    )
    monkeypatch.setattr(advice, "data_fingerprint", lambda *args: "legacy")
    daily = advice.daily_advice(s, "2026-01-01", "2026-01-04")
    assert [daily["days"][f"2026-01-0{i}"]["BTC"]["advice"] for i in (1, 2, 3)] == ["Buy", "Sell", "Wait"]
    assert daily["days"]["2026-01-04"]["BTC"] is None
    track = advice.track_record(s, "BTC")
    assert track["windows"] == expected["windows"]
    assert "advice is Buy" in track["strategy_note"]
    assert "it is Sell" in track["strategy_note"]
    assert "position on Wait" in track["strategy_note"]
    assert not re.search(r"compra|venda|esperar", json.dumps([daily, track]), re.IGNORECASE)


def test_checkpoint_resumes(tmp_path):
    s = _settings(tmp_path, days=200)
    part = advice.precompute(s, max_new=30)
    assert part["status"] == "partial"
    assert (advice.advice_cache_dir(s) / "checkpoint_BTC.json").exists()
    assert advice.precompute(s)["status"] == "ready"
    hist = advice.load_cached(s)
    assert len(hist["assets"]["BTC"]) == 200
    assert all("advice" in r for r in hist["assets"]["XAU"])


def test_advice_endpoints(tmp_path):
    s = _settings(tmp_path)
    with TestClient(create_app(s)) as c:
        first = c.get("/api/v1/advice/track-record?asset=BTC").json()
        assert first["status"] in {"computing", "ready"}
    advice.precompute(s)
    with TestClient(create_app(s)) as c:
        for asset in ("BTC", "XAU"):
            tr = c.get(f"/api/v1/advice/track-record?asset={asset}").json()
            assert tr["status"] == "ready" and tr["available"] is True
            assert set(tr["windows"]) == {"full", "12m", "3m"}
            assert tr["verdict"]
        assert c.get("/api/v1/advice/track-record?asset=ETH").status_code == 400
        d = c.get("/api/v1/advice/daily?start=2025-08-01&end=2025-08-03").json()
        assert d["status"] == "ready"
        assert list(d["days"]) == ["2025-08-01", "2025-08-02", "2025-08-03"]
        assert set(d["days"]["2025-08-01"]) == {"BTC", "XAU"}
        assert c.get("/api/v1/advice/daily?start=nope").status_code == 400
        assert c.get("/api/v1/advice/daily?start=2025-08-03&end=2025-08-01").status_code == 400


def test_ui_hooks_for_daily_advice_and_backtest_autorun():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    tips = (WEB / "tooltips.js").read_text(encoding="utf-8")
    for hook in ('id="replay-advice-btc"', 'id="replay-advice-xau"', 'id="bt-caption"'):
        assert hook in html
    assert "If news of this category appears, buy the next day and sell 5 days later, compared with buy &amp; hold." in html
    assert "?v=1.4.3" in html and "?v=1.3.2" not in html and "?v=1.3.1" not in html and "?v=1.2" not in html
    assert "/api/v1/advice/daily" in js
    assert "advice-tip" in js and "data-advice-reason" in js
    assert "Agent advice</th>" not in js
    assert "data-advice-day" not in js and "renderArchiveAdvice" not in js and "renderReplayAdvice()" in js
    assert "scheduleBacktest" in js and 'addEventListener("change", (e) => { A.asset = e.target.value; scheduleBacktest(); })' in js
    assert 'id="bt-run"' in html
    assert "button.advice-tip[data-advice-reason]" in tips
    assert "Espera<" not in js


def test_ui_has_no_advice_track_record():
    files = {name: (WEB / name).read_text(encoding="utf-8")
             for name in ("index.html", "app.js", "styles.css", "tooltips.js", "chat_widget.js")}
    removed = (
        "Is the agent advice worth following?",
        "Worth following?",
        "See the full track record",
        "archive-track-card",
        "archive-track-record",
        "wf-track-card",
        "wf-track-record",
        "replay-track-line",
        "advice-track-line",
        "track-record",
        "track-asset",
        "track-verdict",
        "renderTrackRecord",
        "trackAssetHtml",
        "pctOrDash",
        "ADV.track",
    )
    for name, content in files.items():
        for marker in removed:
            assert marker not in content, (name, marker)
    html = files["index.html"]
    # The remaining panels in the same views are preserved.
    for kept in ('id="macro-area"', 'id="backtest-form"', 'id="wf-root"', 'id="replay-advice"', 'id="month-detail"'):
        assert kept in html


def test_daily_advice_badges_render_without_track_record():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    app = (WEB / "app.js").read_text(encoding="utf-8")
    tips = (WEB / "tooltips.js").read_text(encoding="utf-8")
    start = app.index("  /* ---------- v1.3: daily agent advice")
    code = app[start:app.index("  /* ---------- v1.3.1: Start & Learn holding periods", start)]
    t_start = tips.index("    // v1.3: daily agent advice badges")
    tip_code = tips[t_start:tips.index("    // 7-day narrative buildup", t_start)]
    script = r"""
const assert = require('assert');
const replay = {"#replay-advice-btc": {innerHTML:''}, "#replay-advice-xau": {innerHTML:''}};
const $ = s => { assert.ok(s in replay, 'unexpected element ' + s); return replay[s]; };
const $$ = s => { assert.fail('unexpected elements ' + s); };
const M = {ready:true, days:['2026-12-01','2026-12-02'], dates:{BTC:['2026-12-01','2026-12-02'], XAU:['2026-12-01','2026-12-02']}};
const R = {day:0};
const fmtDay = d => d;
const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
const calls = [];
let response = {status:'ready', days:{
 '2026-12-01': {BTC:{advice:'Buy', reason:'Both models indicate a rise over 60% & more.'},
                XAU:{advice:'Sell', reason:'Both models indicate a fall.'}},
 '2026-12-02': {BTC:{advice:'Wait', reason:'The models do not agree.'},
                XAU:{advice:'Buy', reason:'Both models indicate a rise.'}}
}};
async function api(url) { calls.push(url); return response; }
""" + code + r"""
(async () => {
 await loadAdvice();
 assert.deepEqual(calls, ['/api/v1/advice/daily?start=2026-12-01&end=2026-12-02']);
 const b = replay['#replay-advice-btc'].innerHTML, x = replay['#replay-advice-xau'].innerHTML;
 assert.ok(b.includes('advice-badge advice-buy">Buy'));
 assert.ok(b.includes('data-advice-reason="Both models indicate a rise over 60% &amp; more."'));
 assert.ok(b.includes('class="tip-btn advice-tip"') && b.includes('>?</button>'));
 assert.ok(x.includes('advice-badge advice-sell">Sell'));
 assert.ok(x.includes('data-advice-reason="Both models indicate a fall."'));
 R.day = 1; renderReplayAdvice();
 assert.ok(replay['#replay-advice-btc'].innerHTML.includes('advice-wait">Wait'));
 assert.ok(replay['#replay-advice-btc'].innerHTML.includes('data-advice-reason="The models do not agree."'));
 assert.ok(replay['#replay-advice-xau'].innerHTML.includes('advice-buy">Buy'));

 const attrs = {'data-advice-label':'Bitcoin agent advice', 'data-advice-reason':'The models do not agree.'};
 const btn = {getAttribute: k => attrs[k]};
 const document = {querySelectorAll: s => {
   assert.equal(s, 'button.advice-tip[data-advice-reason]'); return [btn];
 }};
 const wire = (el, fn) => { el.__tipContent = fn; };
""" + tip_code + r"""
 assert.deepEqual(btn.__tipContent(), {title:'Bitcoin agent advice', text:'The models do not agree.'});
})().catch(e => { console.error(e); process.exit(1); });
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20, check=False)
    assert proc.returncode == 0, proc.stderr
