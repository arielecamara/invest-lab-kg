"""Live Market Replay up to the latest stored close, and the simplified Year Archive."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from invest_edu_kg import walk_forward as wf
from invest_edu_kg.api.app import create_app
from invest_edu_kg.services import advice
from test_advice_track_record import _append_future, _settings

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "invest_edu_kg" / "web"


def _app() -> str:
    return (WEB / "app.js").read_text(encoding="utf-8")


def _extract(app: str, start: str, end: str) -> str:
    i = app.index(start)
    return app[i : app.index(end, i)]


def _run(body: str, tz: str = "Europe/Amsterdam") -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    app = _app()
    code = "".join(
        [
            _extract(app, "  const $ = ", "  function safeHttpUrl"),
            _extract(app, "  const usd = ", "  const NAMES = "),
            _extract(app, "  const NAMES = ", "  const cleanTitle = "),
            _extract(app, "  /* ---------- Market data (live) ---------- */", "  function updateBarHeight"),
            _extract(app, "  function saveDay()", "  $$(\"[data-asset]\").forEach"),
            _extract(app, "  /* ---------- Year Archive ---------- */", "  /* Macro releases."),
            _extract(app, "  async function reloadAfterRefresh()", "  async function confirmRefresh()"),
        ]
    )
    prelude = r"""
const assert = require('assert');
let now = Date.parse('2026-12-29T16:00:00Z');
const RealDate = Date;
class FakeDate extends RealDate {
 constructor(...args) { if (args.length) super(...args); else super(now); }
 static now() { return now; }
}
global.Date = FakeDate;
const els = new Map();
function element() {
 const classes = new Set();
 return {textContent:'', innerHTML:'', className:'', style:{}, hidden:false, disabled:false, clientWidth:800,
   attrs:{}, listeners:{},
   setAttribute(k,v){this.attrs[k]=String(v);}, removeAttribute(k){delete this.attrs[k];},
   addEventListener(k,f){this.listeners[k]=f;},
   classList:{toggle(k,v){v?classes.add(k):classes.delete(k);},contains(k){return classes.has(k);}},
   scrollIntoView(){this.scrolled=true;}, focus(){this.focused=true;}, closest(){return this;}};
}
const document = {
 querySelector(s){if(!els.has(s)) els.set(s,element()); return els.get(s);},
 querySelectorAll(s){
   if(['.js-next','.js-prev','.js-day','.js-daynum','.js-progress','.js-confirm','.js-replay-update','.js-next-note','.js-update-note','.js-close-note'].includes(s)) return [this.querySelector(s)];
   return [];
 }
};
const window = {matchMedia(){return {matches:true};}};
const stored = new Map();
const localStorage = {getItem:k=>stored.has(k)?stored.get(k):null, setItem:(k,v)=>stored.set(k,String(v))};
const requestAnimationFrame = () => {};
let data = {BTC:{}, XAU:{}, movements:{BTC:[],XAU:[]}};
const calls = [];
function setData(btcEnd, xauEnd) {
 for (const [a,end] of [['BTC',btcEnd],['XAU',xauEnd]]) {
   data[a] = {};
   for (let t=Date.parse('2026-11-30'); end && t<=Date.parse(end); t+=86400000) {
     const d=new Date(t);
     if(a==='XAU' && [0,6].includes(d.getUTCDay())) continue;
     data[a][d.toISOString().slice(0,10)] = (a==='BTC'?50000:4000) + (t/86400000)%7;
   }
 }
}
async function api(path, options) {
 calls.push({path, options});
 if(path==='/api/v1/assets') return {assets:[]};
 const m=path.match(/assets\/(BTC|XAU)\/(prices|movements)/);
 if(m && m[2]==='prices') return {prices:Object.entries(data[m[1]]).map(([d,price])=>({observed_at_utc:d+'T23:59:59Z',price}))};
 if(m && m[2]==='movements') return {movements:data.movements[m[1]]};
 throw new Error('unexpected API '+path);
}
const F={data:null,busy:false,canRefresh:true};
const ADV={tries:0};
const explainCache=new Map();
let linkedMacrosPromise=null;
const state={archiveLoaded:false};
let selectedNode=null, chart=null, adviceLoads=0;
const mDate=m=>String(m.window_end_utc).slice(0,10);
function renderLearningCoach(){}
function renderHoldings(){}
function renderTrades(){}
function renderDayPanel(){}
function renderReplayAdvice(){}
function updateBarHeight(){}
function setStatus(){}
function showPanelLoading(){}
function lineChart(el,series,opts){chart=opts;}
function cssVar(){return '';}
function setFreshConfirm(open){document.querySelector('#freshness-confirm').hidden=!open;}
document.querySelector('#freshness-btn').click=()=>{
 const confirm=document.querySelector('#freshness-confirm');
 setFreshConfirm(confirm.hidden);
 const yes=document.querySelector('#freshness-yes'); yes.focus({preventScroll:true});
};
function setCloses(stale){
 F.data={is_stale:true,price_close_status:{is_stale:stale,days_behind:stale?1:0},prices:{}};
}
function loadHoldingPeriods(){}
function loadAdvice(){adviceLoads++;}
function invalidateWalkForward(){}
async function refreshWallet(){M.wallet={initial_balance:10000};}
"""
    script = prelude + code + "\n(async()=>{\n" + body + "\n})().catch(e=>{console.error(e);process.exit(1);});\n"
    env = dict(os.environ, TZ=tz)
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20, check=False, env=env)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_replay_has_no_hardcoded_end():
    for name in ("app.js", "index.html", "tooltips.js", "chat_widget.js"):
        text = (WEB / name).read_text(encoding="utf-8")
        assert "2026-12-24" not in text, name
        assert "REPLAY_END" not in text, name
        assert not re.search(r"1\s*(?:&ndash;|–|-)\s*24\s+December", text), name
        assert "December 2026 replay" not in text, name
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for asset in ("styles.css", "app.js", "tooltips.js", "chat_widget.js"):
        assert f'"/{asset}?v=1.4.3"' in html


@pytest.mark.parametrize(
    "btc,xau,end,count",
    [
        ("2026-12-01", "2026-12-01", "2026-12-01", 1),
        ("2026-12-28", "2026-12-28", "2026-12-28", 28),
        ("2026-12-28", "2026-12-29", "2026-12-29", 29),
        ("2027-01-10", "2027-01-08", "2027-01-10", 41),
        (None, "2026-12-03", "2026-12-03", 3),
    ],
)
def test_replay_ends_at_latest_stored_close(btc, xau, end, count):
    out = _run(
        f"""
setData({json.dumps(btc)}, {json.dumps(xau)});
await loadMarket();
R.day=M.days.length-1; R.maxDay=R.day; renderReplay();
const lastDisabled=document.querySelector('.js-next').disabled;
nextDay();
R.day=0; renderReplay();
const firstDisabled=document.querySelector('.js-next').disabled;
const firstUpdateDisabled=document.querySelector('.js-replay-update').disabled;
console.log(JSON.stringify({{start:M.days[0],end:M.days[M.days.length-1],count:M.days.length,
 maxDay:R.maxDay,lastDisabled,firstDisabled,firstUpdateDisabled,ticks:chart.xTicks,labels:chart.xLabels,
 caption:document.querySelector('#replay-chart-caption').textContent}}));
"""
    )
    assert out["start"] == "2026-12-01"
    assert out["end"] == end
    assert out["count"] == count
    assert out["maxDay"] == count - 1
    assert out["lastDisabled"] is True
    assert out["firstDisabled"] is (count == 1)
    assert out["firstUpdateDisabled"] is True
    assert out["ticks"][0] == 0 and out["ticks"][-1] == count - 1
    assert out["ticks"] == sorted(set(out["ticks"]))
    assert "Base 100 = 1 Dec 2026 close." in out["caption"]
    if end.startswith("2027"):
        assert out["labels"][0] == "1 Dec '26"
        assert out["labels"][-1] == "10 Jan '27"
        assert "10 Jan 2027" in out["caption"]


@pytest.mark.parametrize(
    "tz,expected",
    [
        ("Europe/Amsterdam", ["01:00 CET", "23:00 CET"]),
        ("Asia/Tokyo", ["01:00 CET", "23:00 CET"]),
        ("America/New_York", ["01:00 CET", "23:00 CET"]),
    ],
)
def test_close_note_uses_amsterdam_time(tz, expected):
    out = _run(
        r"""
setData('2026-12-28','2026-12-28');
await loadMarket();
setCloses(false);
R.day=M.days.length-1; renderReplay();
console.log(JSON.stringify({currentText:document.querySelector('.js-close-note').textContent,
 summer:replayClosingText(new Date('2027-07-06T12:00:00Z')),
 march:replayClosingText(new Date('2026-03-10T12:00:00Z'))}));
""",
        tz=tz,
    )
    assert out["currentText"] == (
        "Up to date. Markets close at 23:00 CET (gold, weekdays) and 01:00 CET (Bitcoin); come back after the next close."
    )
    for clock in expected:
        assert clock in out["currentText"]
    assert "23:00 CEST" in out["summer"] and "02:00 CEST" in out["summer"]
    assert "22:00 CET" in out["march"]


@pytest.mark.parametrize(
    "now,btc,xau,expected_update",
    [
        ("2026-12-29T16:27:00Z", "2026-12-28", "2026-12-28", False),
        ("2026-12-29T21:59:59Z", "2026-12-28", "2026-12-28", False),
        ("2026-12-29T22:00:00Z", "2026-12-28", "2026-12-28", True),
        ("2026-12-29T23:30:00Z", "2026-12-28", "2026-12-29", False),
        ("2026-12-30T00:00:00Z", "2026-12-28", "2026-12-29", True),
        ("2027-01-03T12:00:00Z", "2027-01-02", "2027-01-01", False),
    ],
)
def test_replay_buttons_follow_backend_close_status(now, btc, xau, expected_update):
    from datetime import datetime

    from invest_edu_kg.refresh import _price_close_status

    closes = _price_close_status(
        {"BTC": {"latest_date": btc}, "XAU": {"latest_date": xau}},
        datetime.fromisoformat(now.replace("Z", "+00:00")),
    )
    out = _run(
        f"""
setData({json.dumps(btc)},{json.dumps(xau)});
await loadMarket();
// Other data can be stale without enabling the price update.
F.data={{is_stale:true,price_close_status:{json.dumps(closes)},prices:{{}}}};
function snapshot(){{
 const state=(s)=>{{const e=document.querySelector(s);return {{
  disabled:e.disabled,aria:e.attrs['aria-disabled'],title:e.title,
  primary:e.classList.contains('btn-primary')}};}};
 return {{next:state('.js-next'),update:state('.js-replay-update'),
  nextNote:document.querySelector('.js-next-note').textContent,
  updateNote:document.querySelector('.js-update-note').textContent,
  closeNote:document.querySelector('.js-close-note').hidden?'':document.querySelector('.js-close-note').textContent}};
}}
R.day=0;renderReplay();const first=snapshot();
R.day=M.days.length-1;renderReplay();const last=snapshot();
setFreshConfirm(false);
document.querySelector('.js-replay-update').listeners.click();
console.log(JSON.stringify({{first,last,
 confirmOpen:!document.querySelector('#freshness-confirm').hidden,
 scrolled:!!document.querySelector('#freshness-strip').scrolled,
 writes:calls.filter(c=>c.options && c.options.method).length}}));
"""
    )
    first, last = out["first"], out["last"]
    assert not first["next"]["disabled"] and first["next"]["primary"]
    assert first["next"]["aria"] == "false"
    assert first["update"]["disabled"] and not first["update"]["primary"]
    assert first["update"]["aria"] == "true" and first["update"]["title"]
    assert first["nextNote"] == "Next Day: move to the next stored trading day."
    assert not first["closeNote"]

    assert last["next"]["disabled"] and not last["next"]["primary"]
    assert last["next"]["aria"] == "true" and last["next"]["title"]
    assert last["update"]["disabled"] is (not expected_update)
    assert last["update"]["primary"] is expected_update
    assert last["update"]["aria"] == ("false" if expected_update else "true")
    assert last["update"]["title"]
    assert bool(last["closeNote"]) is (not expected_update)
    assert out["confirmOpen"] is expected_update
    assert out["scrolled"] is expected_update
    assert out["writes"] == 0


def test_gold_weekends_do_not_mark_replay_as_behind():
    from datetime import datetime

    from invest_edu_kg.refresh import _price_close_status

    prices = {"BTC": {"latest_date": "2027-01-02"}, "XAU": {"latest_date": "2027-01-01"}}
    sunday = _price_close_status(prices, datetime.fromisoformat("2027-01-03T12:00:00+00:00"))
    monday = _price_close_status(prices, datetime.fromisoformat("2027-01-04T12:00:00+00:00"))
    out = _run(
        f"""
setData('2027-01-02','2027-01-01');
await loadMarket();
const unknown=replayUpdateStatus();
F.data={{price_close_status:{json.dumps(sunday)}}};
const behind=replayUpdateStatus();
F.data={{price_close_status:{json.dumps(monday)}}};
const btcBehind=replayUpdateStatus();
R.day=0;renderReplay();
F.busy=true;R.day=M.days.length-1;renderReplay();
const busyDisabled=document.querySelector('.js-replay-update').disabled;
setFreshConfirm(true);
F.busy=false;
document.querySelector('.js-replay-update').listeners.click();
console.log(JSON.stringify({{unknown,behind,btcBehind,busyDisabled,
 confirmOpen:!document.querySelector('#freshness-confirm').hidden,
 gold:closeOnOrBefore('XAU','2027-01-02')}}));
"""
    )
    assert out["unknown"] is None
    assert out["behind"] is False
    assert out["gold"]["date"] == "2027-01-01" and out["gold"]["carried"] is True
    assert out["btcBehind"] is True
    assert out["busyDisabled"] is True
    assert out["confirmOpen"] is True


def test_replay_markup_has_update_on_desktop_and_mobile():
    markup = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'id="replay-end"' not in markup
    assert "replay-end" not in _app()
    desktop = markup[markup.index('class="daynav replay-daynav-desktop"'):]
    desktop = desktop[:desktop.index('class="metrics"')]
    mobile = markup[markup.index('id="mobile-bar"'):markup.index('<footer class="footer">')]
    for part, suffix in ((desktop, ""), (mobile, "-mobile")):
        assert part.index('js-next') < part.index('js-replay-update')
        button = re.search(r'<button[^>]*class="btn btn-secondary js-replay-update"[^>]*>Update</button>', part)
        assert button and " disabled " in button.group(0)
        assert 'aria-disabled="true"' in button.group(0)
        assert "title=" in button.group(0)
        assert f'aria-describedby="replay-update-note{suffix}"' in button.group(0)
        assert part.index("js-replay-update") < part.index("replay-day-notes")


def test_refresh_unlocks_days_and_preserves_progress_and_trades():
    out = _run(
        r"""
setData('2026-12-28','2026-12-28');
await loadMarket();
R.day=27; R.maxDay=27; saveDay();
M.trades=[{trade_id:1,price_observed_at_utc:'2026-12-02T23:59:59Z',side:'buy',asset_id:'BTC',quantity:0.01,notional:500}];
const saved=localStorage.getItem(DAY_KEY), trades=JSON.stringify(M.trades);
setCloses(true);renderReplay();
const beforeUpdate=document.querySelector('.js-replay-update').disabled;
setData('2027-01-03','2026-12-31');
await reloadAfterRefresh();
setCloses(false);renderReplay();
const after={day:R.day,maxDay:R.maxDay,end:M.days[M.days.length-1],
 disabled:document.querySelector('.js-next').disabled,updateDisabled:document.querySelector('.js-replay-update').disabled,
 primary:document.querySelector('.js-next').classList.contains('btn-primary'),
 counter:document.querySelector('.js-daynum').textContent};
renderReplay();
assert.equal(localStorage.getItem(DAY_KEY),saved);
nextDay();
console.log(JSON.stringify({after,day:R.day,maxDay:R.maxDay,tradesSame:JSON.stringify(M.trades)===trades,
 adviceLoads,saved:JSON.parse(localStorage.getItem(DAY_KEY)),beforeUpdate}));
"""
    )
    assert out["after"] == {
        "day": 27,
        "maxDay": 27,
        "end": "2027-01-03",
        "disabled": False,
        "updateDisabled": True,
        "primary": True,
        "counter": "Day 28 of 34",
    }
    assert out["beforeUpdate"] is False
    assert out["day"] == 28 and out["maxDay"] == 28
    assert out["saved"] == {"day": 28, "maxDay": 28}
    assert out["tradesSame"] is True
    assert out["adviceLoads"] == 1


def test_archive_has_six_columns_and_clear_heading():
    out = _run(
        r"""
setData('2026-12-28','2026-12-28');
data.movements.XAU=[{movement_id:'m1',asset_id:'XAU',window_end_utc:'2026-12-02T23:59:59Z',return_pct:2,threshold_pct:1.5}];
data.movements.BTC=[{movement_id:'m2',asset_id:'BTC',window_end_utc:'2026-12-03T23:59:59Z',return_pct:-6,threshold_pct:5}];
await loadMarket();
A.monthEnds.BTC=monthEnds('BTC'); A.monthEnds.XAU=monthEnds('XAU');
A.month='2026-12'; renderArchive();
const html=document.querySelector('#month-detail').innerHTML;
const heads=(html.match(/<th[ >]/g)||[]).length;
const spans=[...html.matchAll(/colspan="(\d+)"/g)].map(m=>Number(m[1]));
M.movements.BTC=[]; renderArchive();
const single=document.querySelector('#month-detail').innerHTML;
M.movements.XAU=[]; renderArchive();
console.log(JSON.stringify({html,heads,spans,single,empty:document.querySelector('#month-detail').innerHTML}));
"""
    )
    assert "<h3>Dec 2026: 2 big price moves</h3>" in out["html"]
    assert "Days when Gold moved 1.5% or more, or Bitcoin 5% or more." in out["html"]
    assert out["heads"] == 6 and out["spans"] == [6, 6]
    assert "Agent advice" not in out["html"] and "advice-cell" not in out["html"]
    assert "<h3>Dec 2026: 1 big price move</h3>" in out["single"]
    assert "<h3>Dec 2026: 0 big price moves</h3>" in out["empty"]
    assert 'id="replay-advice-btc"' in (WEB / "index.html").read_text(encoding="utf-8")

    cfg = yaml.safe_load((ROOT / "config" / "pipeline.yaml").read_text(encoding="utf-8"))
    match = re.search(r"const MOVE_THRESHOLDS = \{ XAU: ([\d.]+), BTC: ([\d.]+) \};", _app())
    assert match
    assert float(match.group(1)) == float(cfg["assets"]["XAU"]["movement_threshold_pct"])
    assert float(match.group(2)) == float(cfg["assets"]["BTC"]["movement_threshold_pct"])


def test_new_closes_compute_only_new_advice(tmp_path, monkeypatch):
    s = _settings(tmp_path, days=160)
    advice.precompute(s)
    before = advice.load_cached(s)
    last = date.fromisoformat(before["assets"]["BTC"][-1]["date"])
    _append_future(s.sqlite_path, last, days=3)

    calls = []
    original = wf._fit_predict

    def spy(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(wf, "_fit_predict", spy)
    assert advice.precompute(s)["status"] == "ready"
    assert len(calls) == 2 * 2 * 3  # two assets, two models, three new closes
    after = advice.load_cached(s)
    for asset in ("BTC", "XAU"):
        assert after["assets"][asset][:160][0]["advice"] == before["assets"][asset][0]["advice"]
        rows = {r["date"]: r for r in after["assets"][asset]}
        matured = (last - timedelta(days=5)).isoformat()
        assert rows[matured]["outcome_up"] is not None
        assert rows[(last + timedelta(days=3)).isoformat()]["outcome_up"] is None
        for r in after["assets"][asset]:
            if r["trained_through"]:
                assert r["trained_through"] <= r["date"]

    # Historical corrections invalidate the affected days.
    calls.clear()
    changed = before["assets"]["BTC"][-2]["date"]
    with sqlite3.connect(s.sqlite_path) as conn:
        conn.execute(
            "UPDATE prices SET price=price*1.1 WHERE asset_id='BTC' AND substr(observed_at_utc,1,10)=?",
            (changed,),
        )
    advice.precompute(s)
    assert 0 < len(calls) <= 2 * 5


def test_legacy_advice_cache_is_migrated_before_refresh(tmp_path, monkeypatch):
    s = _settings(tmp_path, days=120)
    advice.precompute(s)
    path = advice.advice_cache_dir(s) / "advice_history.json"
    hist = json.loads(path.read_text())
    for rows in hist["assets"].values():
        for r in rows:
            r.pop("input_signature", None)
    path.write_text(json.dumps(hist))
    last = date.fromisoformat(hist["assets"]["BTC"][-1]["date"])

    def fake_refresh(settings=None, **kwargs):
        _append_future(settings.sqlite_path, last, days=1)
        return {"sources": {}}

    started = threading.Event()
    release = threading.Event()
    original = advice.precompute

    def slow_precompute(settings, **kwargs):
        started.set()
        assert release.wait(10)
        return original(settings, **kwargs)

    monkeypatch.setattr("invest_edu_kg.api.app.refresh_incremental", fake_refresh)
    monkeypatch.setattr(advice, "precompute", slow_precompute)
    client = TestClient(create_app(s))
    try:
        assert client.post("/api/v1/refresh", json={"confirm": False}).status_code == 400
        assert not started.is_set()
        response = client.post("/api/v1/refresh", json={"confirm": True})
        assert response.status_code == 200
        assert started.wait(5)
    finally:
        release.set()
        for thread in list(advice._RUNNING.values()):
            thread.join(timeout=20)

    migrated = advice.load_cached(s)
    assert migrated["fingerprint"] == advice.data_fingerprint(s, s.sqlite_path)
    for asset in ("BTC", "XAU"):
        assert migrated["assets"][asset][-1]["date"] == (last + timedelta(days=1)).isoformat()
        assert all(r.get("input_signature") for r in migrated["assets"][asset])
