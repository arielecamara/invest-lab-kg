"""Direct chat answer format for the API and the floating widget."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from invest_edu_kg import walk_forward as wf
from invest_edu_kg.api.app import create_app
from invest_edu_kg.config import CHAT_DECISION_MARGIN
from invest_edu_kg.services.direct_answer import DirectionReader, classify_probabilities, is_single_sentence
from test_invest_lab_endpoints import (  # noqa: F401  (shared pytest fixtures)
    AS_OF,
    FUTURE_TITLE,
    _mock_llm,
    _settings,
    client,
    llm_client,
    market_db,
)
from test_phase6a_walk_forward import build_synth_db

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "invest_edu_kg" / "web"


def _ask(client: TestClient, question: str, asset: str = "XAU", day: str = AS_OF) -> dict:
    r = client.post("/api/v1/ask", json={"question": question, "asset_id": asset, "as_of_date": day})
    assert r.status_code == 200, r.text
    return r.json()


def _stub_model(monkeypatch, a: float, b: float) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def fake(self, asset, as_of):
        calls.append((asset, as_of))
        return {
            "asset_id": asset,
            "target": "direction_up_7d",
            "origin_date": "2026-03-09",
            "horizon_days": 7,
            "train_size": 100,
            "probabilities": {"logistic_l2": a, "hist_gb_shallow": b},
            "margin": CHAT_DECISION_MARGIN,
        }

    monkeypatch.setattr(DirectionReader, "get", fake)
    return calls


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (0.70, 0.62, "Buy"),
        (0.55, 0.55, "Buy"),
        (0.32, 0.34, "Sell"),
        (0.45, 0.45, "Sell"),
        (0.70, 0.30, "Wait"),
        (0.54, 0.80, "Wait"),
        (0.50, 0.50, "Wait"),
        (0.46, 0.30, "Wait"),
    ],
)
def test_decision_thresholds(a, b, expected):
    assert CHAT_DECISION_MARGIN == 0.05
    assert classify_probabilities(a, b) == expected


@pytest.mark.parametrize("asset", ["XAU", "BTC"])
def test_api_direct_decision_response(client, monkeypatch, asset):
    calls = _stub_model(monkeypatch, 0.32, 0.34)
    d = _ask(client, "Will it go up or down next week?", asset)
    assert calls == [(asset, AS_OF)]
    assert d["decision"] == "Sell"
    assert d["summary"] == "Both models give a 32–34% chance of a rise over the next 7 days."
    assert d["model_reading"]["asset_id"] == asset
    assert d["details"].count("never causal") == 1
    assert "not a guarantee" not in d["details"]
    assert "personal decision" not in d["details"]
    assert {"type", "title", "url", "date"} <= set(d["sources"][0])
    assert {s["type"] for s in d["sources"]} == {"price", "news", "macro"}
    for s in d["sources"]:
        assert s["url"].startswith(("http://", "https://"))
        assert s["title"] and s["date"] <= AS_OF
    assert FUTURE_TITLE not in json.dumps(d)
    assert "javascript:" not in json.dumps(d)
    for key in ("status", "mode", "answer", "citations", "notice", "as_of_date", "anti_leakage"):
        assert key in d


@pytest.mark.parametrize(
    "question",
    [
        "What happened today?",
        "Why do prices move so much?",
        "Why did gold fall?",
        "What is Bitcoin?",
        "What is a bullish market?",
        "What is the latest inflation?",
        "Show me the latest news",
        "How do I buy gold?",
    ],
)
def test_informational_questions_omit_decision(client, monkeypatch, question):
    calls = _stub_model(monkeypatch, 0.8, 0.8)
    d = _ask(client, question)
    assert d["decision"] is None
    assert d["model_reading"] is None
    assert not calls
    assert is_single_sentence(d["summary"])
    assert "never causal" in d["details"]


@pytest.mark.parametrize(
    "question",
    [
        "Should I buy or sell?",
        "Will gold go up?",
        "What should I do?",
        "What is the outlook for Bitcoin?",
        "Is XAU bullish or bearish?",
        "Is Bitcoin a good investment?",
        "What's next for Bitcoin?",
    ],
)
def test_direction_and_action_questions_include_decision(client, monkeypatch, question):
    _stub_model(monkeypatch, 0.7, 0.8)
    assert _ask(client, question, "BTC" if "Bitcoin" in question else "XAU")["decision"] == "Buy"


def test_named_asset_overrides_selected_asset(client, monkeypatch):
    calls = _stub_model(monkeypatch, 0.7, 0.3)
    d = _ask(client, "Will gold rise next week?", "BTC")
    assert calls == [("XAU", AS_OF)]
    assert d["asset_id"] == "XAU" and d["decision"] == "Wait"
    assert "disagree" in d["summary"]


def test_missing_models_return_wait(client):
    d = _ask(client, "Should I buy or sell?", "BTC")
    assert d["decision"] == "Wait"
    assert d["model_reading"] is None
    assert "not enough" in d["summary"]


def test_llm_structured_answer_keeps_model_decision(llm_client, monkeypatch):
    _stub_model(monkeypatch, 0.32, 0.34)
    payload = json.dumps(
        {
            "decision": "Buy",
            "summary": "Gold will certainly rise.",
            "details": "Gold closed lower during the week. This is not financial advice.",
        }
    )
    calls = _mock_llm(monkeypatch, payload)
    d = _ask(llm_client, "Should I buy gold?")
    assert d["mode"] == "llm_synthesis"
    assert d["decision"] == "Sell"
    assert d["summary"] == "Both models give a 32–34% chance of a rise over the next 7 days."
    assert "Gold closed lower during the week." in d["details"]
    assert "not financial advice" not in d["details"]
    system = calls[0]["body"]["messages"][0]["content"]
    assert "exactly one plain sentence" in system
    assert "Do not repeat educational or speculative disclaimers" in system
    assert "hist_gb_shallow" in calls[0]["body"]["messages"][1]["content"]


@pytest.mark.parametrize(
    "llm_summary,use_llm",
    [
        ("Gold closed at 2,020.00 USD on this day.", True),
        ("Gold fell today. Bitcoin also fell.", False),
        ("Gold fell. This is not financial advice.", False),
    ],
)
def test_llm_informational_summary_is_one_plain_sentence(llm_client, monkeypatch, llm_summary, use_llm):
    payload = json.dumps(
        {"decision": "Sell", "summary": llm_summary, "details": "Gold moved during the week alongside stored market news."}
    )
    _mock_llm(monkeypatch, payload)
    d = _ask(llm_client, "What happened today?")
    assert d["decision"] is None
    assert is_single_sentence(d["summary"])
    assert (d["summary"] == llm_summary) is use_llm


@pytest.mark.parametrize(
    "content",
    [
        '{"summary": "broken json content here',
        json.dumps({"summary": "Gold changed.", "details": "More data became available on 2026-03-15."}),
    ],
)
def test_llm_invalid_structured_output_falls_back(llm_client, monkeypatch, content):
    _mock_llm(monkeypatch, content)
    d = _ask(llm_client, "What happened today?")
    assert d["mode"] == "deterministic"
    assert "2026-03-15" not in d["details"]


def test_real_direction_reading_matches_walk_forward_and_respects_replay_day(tmp_path, monkeypatch):
    from threadpoolctl import threadpool_info

    s = _settings(tmp_path)
    s.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    build_synth_db(s.sqlite_path)
    reader = DirectionReader(s, s.sqlite_path)
    conn = sqlite3.connect(s.sqlite_path)
    try:
        last = conn.execute("SELECT MAX(substr(observed_at_utc,1,10)), MIN(substr(observed_at_utc,1,10)) FROM prices").fetchone()
    finally:
        conn.close()

    calls = []
    fit_predict = wf._fit_predict

    def spy(name, x_tr, y_tr, x_te):
        calls.append({
            "name": name,
            "x_tr": x_tr.copy(),
            "y_tr": y_tr.copy(),
            "x_te": x_te.copy(),
            "threads": [d["num_threads"] for d in threadpool_info()],
        })
        return fit_predict(name, x_tr, y_tr, x_te)

    before = s.sqlite_path.read_bytes()
    for asset in ("XAU", "BTC"):
        prep = wf._prepare_asset(s, asset, s.sqlite_path, 90, 7, 60)
        rows = prep["rows"]
        assert rows[-1]["targets"]["direction_up_7d"] is None
        latest = reader.get(asset, last[0])
        assert latest is not None
        assert latest["origin_date"] == rows[-1]["date"] == last[0]

        for oi in (len(rows) - 1, len(rows) // 2, list(prep["fold_plan"].values())[2][0]):
            origin = rows[oi]["date"]
            idx = [
                j for j, row in enumerate(rows)
                if (date.fromisoformat(row["date"]) + timedelta(days=7)) <= date.fromisoformat(origin)
                and row["targets"]["direction_up_7d"] is not None
            ]
            y = np.array([rows[j]["targets"]["direction_up_7d"] for j in idx], dtype=int)
            fresh = DirectionReader(s, s.sqlite_path)
            calls.clear()
            with monkeypatch.context() as m:
                m.setattr(wf, "_fit_predict", spy)
                reading = fresh.get(asset, origin)
            assert reading["origin_date"] == origin
            assert reading["train_size"] == len(idx)
            assert rows[idx[-1]]["target_end_date"] == origin
            assert [c["name"] for c in calls] == ["logistic_l2", "hist_gb_shallow"]
            for c in calls:
                np.testing.assert_array_equal(c["x_tr"], prep["x_all"][idx])
                np.testing.assert_array_equal(c["y_tr"], y)
                np.testing.assert_array_equal(c["x_te"], prep["x_all"][oi : oi + 1])
                assert c["threads"] and all(n == 1 for n in c["threads"])
                name = c["name"]
                p, _, _ = fit_predict(name, prep["x_all"][idx], y, prep["x_all"][oi : oi + 1])
                assert reading["probabilities"][name] == pytest.approx(wf._r(float(p[0])), abs=1e-6)
        assert reader.get(asset, last[1]) is None

    assert s.sqlite_path.read_bytes() == before
    with TestClient(create_app(s)) as c:
        d = _ask(c, "Should I buy or sell?", "BTC", last[0])
        assert d["decision"] in {"Buy", "Sell", "Wait"}
        assert d["model_reading"]["origin_date"] == last[0]
        assert d["model_reading"]["probabilities"] == reader.get("BTC", last[0])["probabilities"]


def test_direction_cache_uses_asset_and_latest_close_and_invalidates_on_new_data(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    s.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    build_synth_db(s.sqlite_path, days=160)
    reader = DirectionReader(s, s.sqlite_path)
    last = date(2025, 1, 1) + timedelta(days=159)
    gap = (last - timedelta(days=1)).isoformat()
    previous = (last - timedelta(days=2)).isoformat()
    conn = sqlite3.connect(s.sqlite_path)
    try:
        conn.execute("DELETE FROM prices WHERE asset_id='XAU' AND observed_at_utc LIKE ?", (gap + "%",))
        conn.commit()
    finally:
        conn.close()

    prepared = []
    prepare = wf._prepare_asset

    def spy(*args, **kwargs):
        prepared.append(args[1])
        return prepare(*args, **kwargs)

    monkeypatch.setattr(wf, "_prepare_asset", spy)
    first = reader.get("XAU", last.isoformat())
    assert first["origin_date"] == last.isoformat()
    expected = reader.get("XAU", last.isoformat())
    assert expected == first
    tomorrow = (last + timedelta(days=1)).isoformat()
    assert reader.get("XAU", tomorrow) == first
    assert prepared == ["XAU"]
    assert ("XAU", last.isoformat()) in reader._cache

    # Callers cannot mutate the cached probabilities.
    first["probabilities"]["logistic_l2"] = -1
    assert reader.get("XAU", last.isoformat()) == expected

    btc = reader.get("BTC", last.isoformat())
    assert btc["asset_id"] == "BTC"
    replay = reader.get("XAU", gap)
    assert replay["origin_date"] == previous
    assert reader.get("XAU", previous) == replay
    assert prepared == ["XAU", "BTC", "XAU"]

    # A news-only change invalidates readings even when the close date is unchanged.
    conn = sqlite3.connect(s.sqlite_path)
    try:
        conn.execute("DELETE FROM article_categories")
        conn.execute("DELETE FROM news_articles")
        conn.commit()
    finally:
        conn.close()
    reader.get("XAU", last.isoformat())
    assert prepared == ["XAU", "BTC", "XAU", "XAU"]

    conn = sqlite3.connect(s.sqlite_path)
    try:
        conn.execute(
            """INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc)
               SELECT asset_id, ?, granularity, price * 1.01, currency, source_id, ingested_at_utc
               FROM prices WHERE asset_id='XAU' AND granularity='1d' AND observed_at_utc=?""",
            (f"{tomorrow}T23:59:59Z", f"{last.isoformat()}T23:59:59Z"),
        )
        conn.commit()
    finally:
        conn.close()
    updated = reader.get("XAU", tomorrow)
    assert updated["origin_date"] == tomorrow
    assert updated["train_size"] == expected["train_size"] + 1


def test_replay_direction_is_unchanged_by_future_data(tmp_path):
    s = _settings(tmp_path)
    s.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    build_synth_db(s.sqlite_path)
    day = "2025-05-10"
    originals = {a: DirectionReader(s, s.sqlite_path).get(a, day) for a in ("XAU", "BTC")}

    conn = sqlite3.connect(s.sqlite_path)
    try:
        conn.execute(
            "UPDATE prices SET price = price * (1 + (price_id % 7)) WHERE observed_at_utc > ?",
            (f"{day}T23:59:59Z",),
        )
        conn.execute("UPDATE macro_observations SET value = value * 3 WHERE realtime_start > ?", (day,))
        conn.commit()
    finally:
        conn.close()
    for asset in ("XAU", "BTC"):
        assert originals[asset] is not None
        assert DirectionReader(s, s.sqlite_path).get(asset, day) == originals[asset]

    conn = sqlite3.connect(s.sqlite_path)
    try:
        conn.execute("DELETE FROM prices WHERE observed_at_utc > ?", (f"{day}T23:59:59Z",))
        conn.commit()
    finally:
        conn.close()
    for asset in ("XAU", "BTC"):
        truncated = DirectionReader(s, s.sqlite_path).get(asset, day)
        assert truncated == originals[asset]
        assert truncated["origin_date"] == day


def _extract(js: str, start: str, end: str) -> str:
    i = js.index(start)
    j = js.index(end, i)
    return js[i:j]


NODE_DOM = r"""
class Node {
  constructor(tag) { this.tagName=tag; this.children=[]; this.attrs={}; this.className=''; this._text=''; this.listeners={}; }
  set textContent(v) { this._text=String(v); this.children=[]; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  appendChild(c) { this.children.push(c); return c; }
  setAttribute(k,v) { this.attrs[k]=String(v); }
  addEventListener(k,f) { this.listeners[k]=f; }
  get firstChild() { return this.children[0] || null; }
  all() { return this.children.flatMap(c => [c, ...c.all()]); }
  querySelector(sel) { return this.all().find(c => c.className.split(' ').includes(sel.slice(1))) || null; }
}
const document = {
  createElement: t => new Node(t),
  createTextNode: t => { const n=new Node('#text'); n.textContent=t; return n; }
};
const window = { location: { origin: 'http://localhost' } };
"""


def test_floating_chat_renders_direct_answers_safely():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    widget = (WEB / "chat_widget.js").read_text(encoding="utf-8")
    widget_code = (
        _extract(widget, "  function el(", "  /* ---------- Reference date")
        + _extract(widget, "  // Minimal safe formatting:", "  function renderMessage(msg)")
    )
    script = (
        NODE_DOM
        + chr(10) + "const W = (() => {" + chr(10) + "const ASSETS={BTC:'Bitcoin',XAU:'Gold'};" + chr(10)
        + _extract(widget, "  var MONTHS = ", "  var fab =")
        + widget_code + chr(10) + "return renderDirectAnswer; })();" + chr(10)
        + r"""
const response = {
  decision:'Buy', asset_id:'XAU', summary:'Both models give a 60-70% chance of a rise.',
  answer:'Legacy answer', details:'Full evidence. Links are temporal or contextual, never causal.',
  model_reading:{origin_date:'2026-03-09'}, notice:'Repeated disclaimer',
  sources:[
    {title:'<script>alert(1)</script>',url:'https://example.org/news',date:'2026-03-09'},
    {title:'Unsafe',url:'javascript:alert(1)',date:'2026-03-09'}
  ],
  citations:[]
};
function run(res) {
 const box=new Node('div');
 W(box,{response:res,text:res.answer,citations:[],asset:'XAU'});
 const nodes=box.all();
 return {
   text:box.textContent,
   order:box.children[0].children.map(c=>c.className),
   links:nodes.filter(c=>c.tagName==='a').map(c=>c.href),
   tags:nodes.map(c=>c.tagName),
   details:nodes.filter(c=>c.tagName==='details').map(c=>({open:c.open,text:c.textContent}))
 };
}
const decision=run(response);
const info=run({...response,decision:null,model_reading:null});
console.log(JSON.stringify({decision,info}));
"""
    )
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20, check=False)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)

    text = out["decision"]["text"]
    assert text.index("Buy") < text.index("Both models") < text.index("Sources") < text.index("Show more")
    assert out["decision"]["links"] == ["https://example.org/news"]
    assert out["decision"]["order"] == ["", "direct-context", "direct-summary", "direct-sources", "direct-more"]
    assert out["decision"]["details"][0]["open"] is False
    assert "never causal" in text
    assert "9 Mar 2026" in text
    assert "Repeated disclaimer" not in text
    assert "<script>alert(1)</script>" in text
    assert "script" not in out["decision"]["tags"]

    assert out["info"]["order"] == ["direct-summary", "direct-sources", "direct-more"]


def test_floating_chat_has_one_fixed_disclaimer_and_new_assets():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    drawer = html[html.index('id="chat-drawer"') :]
    drawer = drawer[: drawer.index("</section>")]
    assert drawer.count("Educational simulation — not financial advice.") == 1
    assert html.count("Educational simulation — not financial advice.") == 1
    for asset in ("app.js", "chat_widget.js", "styles.css", "tooltips.js"):
        assert f'"/{asset}?v=1.4.3"' in html
