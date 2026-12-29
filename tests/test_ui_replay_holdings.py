"""Market Replay metric cards show closing prices and the user's practice holdings."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "invest_edu_kg" / "web"


def _read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def _extract(js: str, start: str, end: str) -> str:
    i = js.index(start)
    return js[i : js.index(end, i)]


def test_asset_cards_label_close_price_and_have_tooltips() -> None:
    html = _read("index.html")
    tips = _read("tooltips.js")
    for asset, n, key in (("btc", 3, "wallet-btc"), ("xau", 4, "wallet-gold")):
        card = next(c for c in re.findall(r'<div class="metric">.*?</div></div>', html) if f'id="px-{asset}"' in c)
        assert card.index("Close price") < card.index(f'id="px-{asset}"') < card.index(f'id="hold-{asset}"')
        assert f'["#view-replay .replay-main .metrics .metric:nth-child({n}) .k", "{key}"]' in tips
    btc = next(line for line in tips.splitlines() if '"wallet-btc":' in line)
    gold = next(line for line in tips.splitlines() if '"wallet-gold":' in line)
    assert "You hold" in btc and "final market price" in btc
    assert "You hold" in gold and "troy ounce (oz)" in gold


def test_holdings_render_for_selected_day_after_buys_and_sells() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    app = _read("app.js")
    code = (
        _extract(app, "  const usd = ", "  const MONTHS = ")
        + _extract(app, "  const MONTHS = ", "  const NAMES = ")
        + _extract(app, "  // Latest stored close on or before a date", "  function idxSeries(")
        + _extract(app, "  function renderReplay() {", '    $$("[data-asset]").forEach((b) => b.setAttribute("aria-pressed"')
        + "}" 
    )
    script = r"""
const els = new Map();
const $ = (s) => { if (!els.has(s)) els.set(s, {textContent:'', innerHTML:'', className:'', style:{}}); return els.get(s); };
const $$ = () => [];
const M = {
 ready:true,
 days:['2026-12-01','2026-12-02','2026-12-03'],
 dates:{BTC:['2026-12-01','2026-12-02','2026-12-03'], XAU:['2026-12-01','2026-12-02','2026-12-03']},
 prices:{BTC:{'2026-12-01':50000,'2026-12-02':52000,'2026-12-03':51000},
         XAU:{'2026-12-01':4000,'2026-12-02':4100,'2026-12-03':4200}},
 wallet:{initial_balance:10000},
 trades:[]
};
function esc(s){return String(s);}
""" + code + r"""
function snap(day) {
 R.day=day; renderReplay();
 return {btc:$("#hold-btc").textContent, xau:$("#hold-xau").textContent,
         price:$("#px-btc").innerHTML, goldPrice:$("#px-xau").innerHTML};
}
function trade(id, day, side, asset, quantity, notional) {
 M.trades.push({trade_id:id, price_observed_at_utc:day+'T00:00:00Z', side, asset_id:asset, quantity, notional});
}
const out={empty:snap(0)};
trade(1,'2026-12-02','buy','BTC',0.02,1040);
trade(2,'2026-12-02','buy','XAU',0.25,1025);
out.before=snap(0);
out.bought=snap(1);
trade(3,'2026-12-03','sell','BTC',0.02,1020);
trade(4,'2026-12-03','sell','XAU',0.15,630);
out.sold=snap(2);
out.review=snap(1);
M.dates.XAU=[]; M.prices.XAU={};
out.missing=snap(2);
console.log(JSON.stringify(out));
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20, check=False)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)

    assert out["empty"]["btc"] == "You hold 0 BTC"
    assert out["empty"]["xau"] == "You hold 0 oz"
    assert out["before"] == out["empty"]
    assert out["bought"]["btc"] == "You hold 0.020000 BTC = $1,040.00"
    assert out["bought"]["xau"] == "You hold 0.250000 oz = $1,025.00"
    assert "$52,000" in out["bought"]["price"] and "+4.0%" in out["bought"]["price"]
    assert "$4,100.00" in out["bought"]["goldPrice"]
    assert out["sold"]["btc"] == "You hold 0 BTC"
    assert out["sold"]["xau"].startswith("You hold 0.100000 oz = $420.00")
    assert out["review"] == out["bought"]
    assert out["missing"]["xau"] == "You hold 0.100000 oz = –"


def test_mobile_cards_allow_holding_text_to_wrap() -> None:
    css = _read("styles.css")
    assert ".metric .metric-holding{" in css
    rule = css[css.index(".metric .metric-holding{") :].split("}", 1)[0]
    assert "overflow-wrap:anywhere" in rule
    assert "display:none" not in rule
    assert ".metrics{grid-template-columns:repeat(2,minmax(0,1fr))}" in css
