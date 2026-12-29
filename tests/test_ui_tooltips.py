"""v1.1 accessible tooltip checks for the Invest Lab web UI.

These tests read only the static web assets and never touch data/ (no SQLite database
is needed), so they also pass in a clean CI checkout.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "invest_edu_kg" / "web"
TOOLTIPS = WEB / "tooltips.js"

NODE = shutil.which("node")


def _read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def _node_eval(expr: str):
    """Evaluate a JS expression against tooltips.js in Node and return the JSON result."""
    if not NODE:
        pytest.skip("node is not available; JS source checks cover the same logic")
    script = (
        "const t = require(" + json.dumps(str(TOOLTIPS)) + ");\n"
        "process.stdout.write(JSON.stringify(" + expr + "));\n"
    )
    out = subprocess.run([NODE, "-e", script], check=True, capture_output=True, text=True, timeout=30)
    return json.loads(out.stdout)


def test_web_assets_exist_and_index_loads_tooltips() -> None:
    for name in ("index.html", "app.js", "styles.css", "tooltips.js"):
        assert (WEB / name).is_file(), name
    html = _read("index.html")
    # v1.2 adds a cache-busting query string (?v=1.2); accept the plain or versioned tag.
    assert re.search(r'<script src="/tooltips\.js(\?v=[\w.]+)?"></script>', html)
    assert html.index('src="/app.js') < html.index('src="/tooltips.js')
    assert 'lang="en"' in html


def test_static_assets_served_without_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve the web assets through FastAPI using a data directory that does not exist."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    missing = tmp_path / "no-data"
    monkeypatch.setenv("INVEST_EDU_KG_DATA_DIR", str(missing))
    monkeypatch.setenv("INVEST_EDU_KG_DB_PATH", str(missing / "sqlite" / "invest_edu.db"))
    monkeypatch.setenv("INVEST_EDU_KG_PAPER_DB_PATH", str(tmp_path / "paper" / "paper.db"))
    monkeypatch.setenv("INVEST_EDU_KG_GRAPH_PATH", str(missing / "graph" / "kg.json"))
    from invest_edu_kg.api.app import create_app

    with TestClient(create_app()) as client:
        for path, needle in (
            ("/", 'src="/tooltips.js'),
            ("/tooltips.js", "InvestLabTooltips"),
            ("/styles.css", ".tip-pop"),
            ("/app.js", "data-wf-metric"),
        ):
            resp = client.get(path)
            assert resp.status_code == 200, path
            assert needle in resp.text, (path, needle)


def test_tooltip_system_is_accessible_and_xss_safe() -> None:
    js = _read("tooltips.js")
    css = _read("styles.css")
    assert 'b.type = "button"' in js
    assert 'b.className = "tip-btn"' in js
    assert '"aria-expanded"' in js
    assert '"aria-label", "About "' in js
    assert 'setAttribute("role", "tooltip")' in js
    for event in ("pointerenter", "pointerleave", '"focus"', '"blur"', '"click"', '"Escape"', '"pointerdown"'):
        assert event in js, event
    assert ":focus-visible" in js
    assert "getBoundingClientRect" in js
    assert "innerHTML" not in js
    assert ".textContent" in js
    assert ".tip-btn:focus-visible{outline:3px solid var(--focus-ring)" in css
    assert "width:44px;height:44px" in css
    assert '[data-theme="dark"] .tip-pop' in css


def test_walk_forward_markup_exposes_metric_and_feature_data() -> None:
    app = _read("app.js")
    for token in (
        'data-wf-model="',
        'data-wf-metric="',
        "data-wf-value=",
        'data-feature="',
        'data-weight="',
        'data-tip-key="wf-origin"',
        'data-tip-key="wf-train-size"',
        'data-tip-key="wf-actual"',
    ):
        assert token in app, token
    for key in ("brier_score", "brier_skill", "roc_auc", "accuracy", "accuracy_lift"):
        assert f'"{key}"]' in app, key


def test_definitions_cover_metrics_models_targets_and_sections() -> None:
    js = _read("tooltips.js")
    for label in ("ROC-AUC", "Accuracy", "Brier Score", "Brier Skill", "Folds", "Naive Baseline"):
        assert label in js, label
    for key in ("logistic_l2", "hist_gb_shallow", "naive_baseline", "high_volatility_7d", "direction_up_7d"):
        assert key in js, key
    for key in (
        "learn-header", "cpi-basket", "cpi-idle", "cpi-real",
        "replay-header", "wallet-portfolio", "wallet-cash", "wallet-btc", "wallet-gold",
        "replay-base100", "day-panel", "day-buildup",
        "archive-header", "archive-base100", "archive-months", "archive-macro", "archive-backtest",
        "arch-header", "wf-header", "wf-holdout", "wf-folds",
    ):
        assert f'"{key}"' in js, key
    assert "simulated practice balance" in js
    assert "temporal and contextual links" in js
    assert "30-day" in js
    assert "use the chat button at the bottom right" in js
    assert '"day-ask"' not in js


def test_every_pipeline_feature_has_a_plain_english_definition() -> None:
    js = _read("tooltips.js")
    features = [
        "ret_5d", "ret_20d", "vol_5d", "vol_20d", "dist_ma20",
        "news_count_24h", "news_count_7d", "tier12_share_7d",
        "macro_CPIAUCSL_val", "macro_CPIAUCSL_chg", "macro_DFF_val", "macro_DFF_chg",
        "macro_DTWEXBGS_val", "macro_DTWEXBGS_chg",
    ]
    for f in features:
        assert re.search(rf"\b{f}:", js), f
    assert 'indexOf("buildup_ratio_")' in js
    for cat in ("central_banks_rates", "inflation", "geopolitics", "crypto_regulation", "etfs_institutional", "hacks_incidents"):
        assert cat in js, cat
    assert "humanizeFeature" in js


def test_auc_thresholds_in_source() -> None:
    js = _read("tooltips.js")
    assert "n >= 0.70" in js and "n >= 0.60" in js and "n >= 0.53" in js
    for phrase in ("strong separation", "moderate signal", "weak signal", "near coin-flip"):
        assert phrase in js, phrase


def test_dynamic_auc_interpretation_with_node() -> None:
    bands = _node_eval("[0.81, 0.70, 0.65, 0.60, 0.55, 0.53, 0.50, 0.41, null].map(v => t.aucBand(v))")
    assert bands == ["strong", "strong", "moderate", "moderate", "weak", "weak", "chance", "chance", "unavailable"]
    texts = _node_eval("[0.74, 0.62, 0.56, 0.48, null].map(v => t.interpretAuc(v).text)")
    assert "strong separation" in texts[0]
    assert "moderate signal" in texts[1]
    assert "weak signal" in texts[2]
    assert "near coin-flip" in texts[3]
    assert "N/A" in texts[4]


def test_accuracy_and_brier_compare_against_baseline_with_node() -> None:
    acc = _node_eval("[t.interpretAccuracy(0.64, 0.60, 'logistic_l2').verdict,"
                     " t.interpretAccuracy(0.60, 0.60, 'logistic_l2').verdict,"
                     " t.interpretAccuracy(0.55, 0.60, 'hist_gb_shallow').verdict]")
    assert acc == ["beats", "matches", "trails"]
    brier = _node_eval("[t.interpretBrier(0.20, 0.23, 'logistic_l2').verdict,"
                       " t.interpretBrier(0.23, 0.23, 'logistic_l2').verdict,"
                       " t.interpretBrier(0.26, 0.23, 'hist_gb_shallow').verdict]")
    assert brier == ["beats", "matches", "trails"]
    skill = _node_eval("[t.interpretSkill(0.04, 'logistic_l2').verdict, t.interpretSkill(0, 'logistic_l2').verdict,"
                       " t.interpretSkill(-0.03, 'hist_gb_shallow').verdict]")
    assert skill == ["beats", "matches", "trails"]
    texts = _node_eval("[t.interpretAccuracy(0.55, 0.60, 'logistic_l2').text, t.interpretBrier(0.26, 0.23, 'logistic_l2').text,"
                       " t.interpretAccuracy(0.60, 0.60, 'logistic_l2').text]")
    assert "trails the baseline" in texts[0] and "needs improvement" in texts[0]
    assert "lower is better" in texts[1] and "needs improvement" in texts[1]
    assert "matches the baseline" in texts[2]


def test_feature_weight_wording_is_associational_with_node() -> None:
    res = _node_eval("["
                     "t.interpretWeight('ret_5d', 0.42, {maxAbs: 0.42, target: 'high_volatility_7d'}),"
                     "t.interpretWeight('vol_20d', -0.20, {maxAbs: 0.42, target: 'direction_up_7d'}),"
                     "t.interpretWeight('news_count_7d', 0.05, {maxAbs: 0.42, target: 'high_volatility_7d'}),"
                     "t.interpretWeight('brand_new_signal', 0.1, {maxAbs: 0.42})]")
    assert (res[0]["direction"], res[0]["magnitude"]) == ("positive", "strong")
    assert (res[1]["direction"], res[1]["magnitude"]) == ("negative", "moderate")
    assert (res[2]["direction"], res[2]["magnitude"]) == ("positive", "small")
    for r in res:
        assert "associated with" in r["text"]
        assert "cause" not in r["text"].lower().replace("not a cause", "")
        assert "causes" not in r["text"].lower()
    assert "Brand new signal" in res[3]["text"]


def test_educational_boundary_and_no_personal_data() -> None:
    js = _read("tooltips.js")
    assert "not investment advice" in js
    assert "not a guaranteed prediction" in js
    assert "causes" not in js.lower()
    blob = "\n".join(_read(n) for n in ("index.html", "app.js", "styles.css", "tooltips.js"))
    for pattern in (r"ariele", r"c:\\users", r"gmail\.com", r"@users\.noreply"):
        assert not re.search(pattern, blob, re.IGNORECASE), pattern
