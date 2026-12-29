"""v1.2 global floating Ask chat widget checks for the Invest Lab web UI.

These tests read only the static web assets (plus the FastAPI static mount with a data
directory that does not exist), so they never touch data/ and pass in a clean CI checkout.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "invest_edu_kg" / "web"


def _read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_index_has_cache_busting_and_widget_markup() -> None:
    for name in ("index.html", "app.js", "styles.css", "tooltips.js", "chat_widget.js"):
        assert (WEB / name).is_file(), name
    html = _read("index.html")
    for asset in ("/styles.css", "/app.js", "/tooltips.js", "/chat_widget.js"):
        version = "1.4.3"
        assert f'"{asset}?v={version}"' in html, asset
    assert html.index('src="/app.js?v=1.4.3"') < html.index('src="/tooltips.js?v=1.4.3"') < html.index('src="/chat_widget.js?v=1.4.3"')

    # Floating button: accessible name, state, and controls.
    fab = re.search(r'<button[^>]*id="chat-fab"[^>]*>', html)
    assert fab, "floating chat button missing"
    tag = fab.group(0)
    assert 'aria-label="Open Invest Lab Ask chat"' in tag
    assert 'aria-expanded="false"' in tag
    assert 'aria-controls="chat-drawer"' in tag
    assert 'aria-hidden="true"' in html[fab.end(): html.index("</button>", fab.end())]

    # Drawer is a non-modal dialog, hidden until opened.
    drawer = re.search(r'<section[^>]*id="chat-drawer"[^>]*>', html)
    assert drawer
    dtag = drawer.group(0)
    assert 'role="dialog"' in dtag
    assert 'aria-modal="false"' in dtag
    assert 'aria-labelledby="chat-title"' in dtag
    assert " hidden" in dtag
    assert 'id="chat-title">Ask Invest Lab<' in html
    assert 'id="chat-close"' in html

    # Context bar: BTC / Gold asset selector and reference date indicator.
    assert 'data-chat-asset="BTC"' in html
    assert 'data-chat-asset="XAU"' in html
    assert ">Gold</button>" in html
    assert 'id="chat-date"' in html

    # Input form with an accessible label.
    assert 'for="chat-input"' in html
    assert 'id="chat-form"' in html
    assert 'id="chat-suggest"' in html


def test_replay_day_panel_has_only_summary_and_mini_graph() -> None:
    html = _read("index.html")
    app = _read("app.js")
    assert re.findall(r'data-panel="([^"]+)"', html) == ["summary", "graph"]
    assert 'data-panel="summary" aria-selected="true"' in html
    assert '<div class="panel-body" id="panel-summary" role="tabpanel"></div>' in html
    assert '<div class="panel-body" id="panel-graph" role="tabpanel" hidden>' in html
    for removed in ("panel-ask", "ask-suggest", "ask-form", "ask-input", "ask-log"):
        assert removed not in html and removed not in app, removed
    for removed in ("function renderAsk(", "async function ask(", "async function tryLlmAsk(", "askHistory"):
        assert removed not in app, removed
    assert 'panel: "summary"' in app
    assert 'if (R.panel !== "summary" && R.panel !== "graph") R.panel = "summary";' in app
    # Shared formatting used by the news-scenario panel is retained.
    assert "function formatLlmText(t)" in app
    assert 'id="chat-fab"' in html and '"/api/v1/ask"' in _read("chat_widget.js")


def test_widget_logic_calls_ask_and_handles_close_and_history() -> None:
    js = _read("chat_widget.js")
    assert '"/api/v1/ask"' in js
    assert 'method: "POST"' in js
    assert "asset_id: asset" in js
    assert "as_of_date: date" in js
    # Asset codes expected by the API.
    assert 'BTC: "Bitcoin"' in js and 'XAU: "Gold"' in js
    # Suggested questions belong to the floating chat.
    for q in ("Should I buy or sell?", "What happened today?", "Why do prices move so much?"):
        assert q in js, q
    # Close handling: Escape, X button, and the floating button toggles.
    assert '"Escape"' in js
    assert 'closeBtn.addEventListener("click"' in js
    assert "closeDrawer(true)" in js
    # Focus management.
    assert "input.focus(" in js
    assert "fab.focus(" in js
    # Reference date follows the Replay day shown in the Day panel.
    assert '"panel-date"' in js
    assert "MutationObserver" in js
    # Conversation kept in memory across tab switches (no clearing on tab change).
    assert "history: []" in js
    assert "state.history.push" in js
    assert "showView" not in js
    # Double-send protection.
    assert "sendBtn.disabled = busy" in js
    assert "state.busy" in js


def test_widget_renders_safely_without_html_injection() -> None:
    js = _read("chat_widget.js")
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in js, sink
    assert "textContent" in js
    assert "document.createElement" in js
    assert 'parsed.protocol === "http:" || parsed.protocol === "https:"' in js
    # Citations with relevance metadata.
    for field in ("citations", "relevance_tier", "relevance_label", "why_it_matters", "impact_note"):
        assert field in js, field
    assert "rel-pill" in js


def test_widget_css_layout_and_mobile_bar_clearance() -> None:
    css = _read("styles.css")
    assert ".chat-fab{" in css and "position:fixed" in css[css.index(".chat-fab{"): css.index(".chat-fab{") + 200]
    assert ".chat-drawer[hidden]{display:none}" in css
    assert ".chat-fab:focus-visible{outline:3px solid var(--focus-ring)" in css
    assert "body.replay-active .chat-fab{bottom:calc(var(--bar-h, 0px) + 12px)}" in css
    assert "body.replay-active .chat-drawer{bottom:calc(var(--bar-h, 0px) + 76px)" in css
    # Uses theme tokens so both Light and Dark themes stay consistent.
    block = css[css.index("v1.2 global floating Ask chat"):]
    assert "var(--accent)" in block and "var(--on-accent)" in block


def test_static_assets_served_with_cache_busting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    missing = tmp_path / "no-data"
    monkeypatch.setenv("INVEST_EDU_KG_DATA_DIR", str(missing))
    monkeypatch.setenv("INVEST_EDU_KG_DB_PATH", str(missing / "sqlite" / "invest_edu.db"))
    monkeypatch.setenv("INVEST_EDU_KG_PAPER_DB_PATH", str(tmp_path / "paper" / "paper.db"))
    monkeypatch.setenv("INVEST_EDU_KG_GRAPH_PATH", str(missing / "graph" / "kg.json"))
    from invest_edu_kg.api.app import create_app

    with TestClient(create_app()) as client:
        index = client.get("/")
        assert index.status_code == 200
        for asset in ("/styles.css", "/app.js", "/tooltips.js", "/chat_widget.js"):
            version = "1.4.3"
            assert f'"{asset}?v={version}"' in index.text, asset
        assert 'id="chat-fab"' in index.text
        for path, needle in (
            ("/chat_widget.js?v=1.4.3", "/api/v1/ask"),
            ("/styles.css?v=1.4.3", ".chat-fab"),
            ("/tooltips.js?v=1.4.3", "InvestLabTooltips"),
            ("/app.js?v=1.4.3", "You hold"),
        ):
            resp = client.get(path)
            assert resp.status_code == 200, path
            assert needle in resp.text, (path, needle)


def test_english_educational_copy_and_no_personal_data() -> None:
    blob = "\n".join(_read(n) for n in ("index.html", "chat_widget.js"))
    html = _read("index.html")
    assert '<footer class="chat-boundary">Educational simulation — not financial advice.</footer>' in html
    assert html.count("Educational simulation — not financial advice.") == 1
    assert "msg.notice" not in _read("chat_widget.js")
    for pattern in (r"ariele", r"c:\\users", r"gmail\.com", r"@users\.noreply", r"\+31\s?\d"):
        assert not re.search(pattern, blob, re.IGNORECASE), pattern
    # No Portuguese UI copy in the widget.
    for word in ("Pergunte", "Fechar", "Você", "Resposta"):
        assert word not in _read("chat_widget.js")

def test_floating_chat_and_advice_use_english_labels() -> None:
    widget = _read("chat_widget.js")
    assert 'Buy: "direct-buy", Sell: "direct-sell", Wait: "direct-wait"' in widget
    assert 'Buy: "advice-buy", Sell: "advice-sell", Wait: "advice-wait"' in _read("app.js")
    blob = "\n".join(_read(n) for n in ("index.html", "app.js", "chat_widget.js", "tooltips.js", "styles.css"))
    assert not re.search(r"compra|venda|esperar", blob, re.IGNORECASE)
