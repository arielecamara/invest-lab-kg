"""Phase 6B tests: GET /api/v1/walk-forward (validation, caching, refresh invalidation) and the
7th MCP tool get_walk_forward_benchmark, including a real stdio MCP handshake.

All databases are synthetic and live under pytest's tmp_path. refresh_incremental is always
mocked, so no external API is called. The live market DB and kg.json are never written.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from invest_edu_kg.api.app import create_app
from invest_edu_kg.config import find_project_root, load_settings
from test_phase6a_walk_forward import build_synth_db

ROOT = find_project_root()
EXPECTED_TOOLS = {
    "get_data_freshness",
    "refresh_data",
    "get_day_context",
    "get_temporal_subgraph",
    "ask_market_context",
    "practice_portfolio",
    "get_walk_forward_benchmark",
}
TOP_LEVEL_KEYS = {
    "engine",
    "asset_requested",
    "generated_at_utc",
    "execution_time_ms",
    "educational_disclaimer",
    "methodology",
    "assets",
}


@pytest.fixture()
def settings(tmp_path: Path):
    data = tmp_path / "data"
    base = load_settings(ROOT)
    s = replace(
        base,
        data_dir=data,
        sqlite_path=data / "sqlite" / "invest_edu.db",
        cache_dir=data / "cache",
        graph_path=data / "graph" / "kg.json",
        neo4j_export_dir=data / "exports" / "neo4j",
        paper_portfolio_db_path=tmp_path / "paper.db",
        fred_api_key=None,
        coingecko_demo_api_key=None,
        llm_synthesis_enabled=False,
    )
    build_synth_db(s.sqlite_path)
    s.graph_path.parent.mkdir(parents=True, exist_ok=True)
    s.graph_path.write_text(json.dumps({"directed": True, "graph": {"schema_version": "1.2"},
                                        "nodes": [], "links": []}), encoding="utf-8")
    return s


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


@pytest.fixture()
def wf_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    import invest_edu_kg.services.walk_forward_runner as runner

    calls: list[str] = []

    # Fast stub: validation, caching and invalidation only need call counts and a payload.
    def spy(settings=None, *, asset="ALL", **kwargs):
        calls.append(asset)
        key = (asset or "ALL").upper()
        assets = ["XAU", "BTC"] if key == "ALL" else [key]
        return {
            "engine": "walk_forward_lab_v1",
            "asset_requested": key,
            "generated_at_utc": "2026-01-01T00:00:00Z",
            "execution_time_ms": 0.0,
            "educational_disclaimer": "Educational benchmark only; never a trading signal.",
            "methodology": {},
            "assets": {a: {"asset": a, "targets": {}} for a in assets},
            "stub_call_number": len(calls),
        }

    monkeypatch.setattr(runner, "run_walk_forward_safely", spy)
    return calls


@pytest.fixture()
def refresh_spy(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_refresh(settings=None, **kwargs):
        calls.append({"settings": settings, **kwargs})
        return {"as_of_utc": "2026-03-12T00:00:00Z", "any_source_fetched": False, "sources": {}, "mocked": True}

    monkeypatch.setattr("invest_edu_kg.api.app.refresh_incremental", fake_refresh)
    monkeypatch.setattr("invest_edu_kg.mcp_server.refresh_incremental", fake_refresh)
    return calls


# --- REST API ---

def test_walk_forward_default_all(client: TestClient):
    r = client.get("/api/v1/walk-forward")
    assert r.status_code == 200
    body = r.json()
    assert TOP_LEVEL_KEYS <= set(body)
    assert body["engine"] == "walk_forward_lab_v1"
    assert body["asset_requested"] == "ALL"
    assert set(body["assets"]) == {"XAU", "BTC"}
    assert "never a trading signal" in body["educational_disclaimer"]


@pytest.mark.parametrize("asset,expected", [("XAU", "XAU"), ("BTC", "BTC"), ("btc", "BTC"),
                                            (" xau ", "XAU"), ("all", "ALL")])
def test_walk_forward_asset_selection(client: TestClient, wf_spy: list[str], asset: str, expected: str):
    r = client.get("/api/v1/walk-forward", params={"asset": asset})
    assert r.status_code == 200
    body = r.json()
    assert body["asset_requested"] == expected
    assert set(body["assets"]) == ({"XAU", "BTC"} if expected == "ALL" else {expected})


@pytest.mark.parametrize("asset", ["ETH", "DOGE", "BTC,XAU"])
def test_walk_forward_invalid_asset_400(client: TestClient, asset: str, wf_spy: list[str]):
    r = client.get("/api/v1/walk-forward", params={"asset": asset})
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == "INVALID_ASSET"
    assert "ALL, XAU or BTC" in err["message"]
    assert wf_spy == []


def test_walk_forward_cache_hit_and_invalidation_on_refresh(client: TestClient, wf_spy: list[str], refresh_spy):
    first = client.get("/api/v1/walk-forward", params={"asset": "BTC"})
    second = client.get("/api/v1/walk-forward", params={"asset": "btc"})
    assert first.status_code == second.status_code == 200
    assert wf_spy == ["BTC"]
    assert first.json() == second.json()
    assert set(client.app.state.walk_forward_cache) == {"BTC"}

    client.get("/api/v1/walk-forward")
    assert wf_spy == ["BTC", "ALL"]
    assert set(client.app.state.walk_forward_cache) == {"BTC", "ALL"}

    # Unconfirmed refresh must not clear the cache.
    denied = client.post("/api/v1/refresh", json={"confirm": False})
    assert denied.status_code == 400
    assert refresh_spy == []
    client.get("/api/v1/walk-forward", params={"asset": "BTC"})
    assert wf_spy == ["BTC", "ALL"]

    ok = client.post("/api/v1/refresh", json={"confirm": True})
    assert ok.status_code == 200
    assert ok.json()["refresh"]["mocked"] is True
    assert ok.json()["reload"]["walk_forward_cache_cleared"] == 2
    assert len(refresh_spy) == 1
    assert client.app.state.walk_forward_cache == {}

    again = client.get("/api/v1/walk-forward", params={"asset": "BTC"})
    assert again.status_code == 200
    assert wf_spy == ["BTC", "ALL", "BTC"]


def test_walk_forward_is_read_only_on_market_db(client: TestClient, settings, wf_spy: list[str]):
    before = settings.sqlite_path.read_bytes()
    assert client.get("/api/v1/walk-forward").status_code == 200
    assert settings.sqlite_path.read_bytes() == before


def test_openapi_lists_walk_forward(client: TestClient):
    spec = client.get("/openapi.json").json()
    assert "/api/v1/walk-forward" in spec["paths"]


# --- MCP tool ---

def _call(server, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    res = asyncio.run(server.call_tool(name, args or {}))
    if isinstance(res, tuple):
        res = res[1]
    if isinstance(res, dict):
        return res
    return json.loads(res[0].text)


@pytest.fixture()
def mcp(settings):
    from invest_edu_kg.mcp_server import create_mcp_server

    return create_mcp_server(settings)


def test_mcp_walk_forward_benchmark_real_engine(mcp):
    body = _call(mcp, "get_walk_forward_benchmark", {"asset": "XAU"})
    assert TOP_LEVEL_KEYS <= set(body)
    assert body["asset_requested"] == "XAU" and set(body["assets"]) == {"XAU"}
    assert "never a trading signal" in body["educational_disclaimer"]


@pytest.mark.parametrize("args,expected", [({}, "ALL"), ({"asset": "ALL"}, "ALL"), ({"asset": "XAU"}, "XAU"),
                                           ({"asset": "BTC"}, "BTC"), ({"asset": " btc "}, "BTC")])
def test_mcp_walk_forward_benchmark(mcp, wf_spy, args, expected):
    body = _call(mcp, "get_walk_forward_benchmark", args)
    assert TOP_LEVEL_KEYS <= set(body)
    assert body["asset_requested"] == expected
    assert set(body["assets"]) == ({"XAU", "BTC"} if expected == "ALL" else {expected})


def test_mcp_walk_forward_invalid_asset(mcp, wf_spy: list[str]):
    body = _call(mcp, "get_walk_forward_benchmark", {"asset": "ETH"})
    assert body["status"] == "error"
    assert body["code"] == "INVALID_ASSET"
    assert "ALL, XAU or BTC" in body["message"]
    assert wf_spy == []


def test_mcp_lists_seven_tools(mcp):
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == EXPECTED_TOOLS


def test_mcp_help_lists_seventh_tool():
    import subprocess

    out = subprocess.run([sys.executable, "-m", "invest_edu_kg.mcp_server", "--help"],
                         capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    assert "get_walk_forward_benchmark" in out.stdout


def test_stdio_handshake_lists_seven_tools(settings, tmp_path: Path):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    env = dict(os.environ)
    env.update({
        "INVEST_EDU_KG_DB_PATH": str(settings.sqlite_path),
        "INVEST_EDU_KG_GRAPH_PATH": str(settings.graph_path),
        "INVEST_EDU_KG_PAPER_DB_PATH": str(tmp_path / "stdio_paper.db"),
        "INVEST_EDU_KG_DATA_DIR": str(settings.data_dir),
        "PYTHONPATH": str(ROOT / "src"),
    })

    async def run() -> tuple[str, set[str], dict[str, Any], dict[str, Any]]:
        params = StdioServerParameters(command=sys.executable, args=["-m", "invest_edu_kg.mcp_server"],
                                       env=env, cwd=str(ROOT))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                listed = await session.list_tools()
                summary = await session.call_tool("get_data_freshness", {})
                bad = await session.call_tool("get_walk_forward_benchmark", {"asset": "ETH"})

                def parse(result) -> dict[str, Any]:
                    if getattr(result, "structuredContent", None):
                        sc = result.structuredContent
                        return sc.get("result", sc) if isinstance(sc, dict) else sc
                    return json.loads(result.content[0].text)

                return init.serverInfo.name, {t.name for t in listed.tools}, parse(summary), parse(bad)

    name, tools, summary, bad = asyncio.run(run())
    assert name == "invest-lab"
    assert tools == EXPECTED_TOOLS and len(tools) == 7
    assert "days_behind" in summary
    assert bad["status"] == "error" and bad["code"] == "INVALID_ASSET"


def test_stdio_walk_forward_real_engine_does_not_deadlock(settings, tmp_path: Path):
    """The stdio server is multithreaded; the real engine must still return (via subprocess)."""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    env = dict(os.environ)
    env.update({
        "INVEST_EDU_KG_DB_PATH": str(settings.sqlite_path),
        "INVEST_EDU_KG_GRAPH_PATH": str(settings.graph_path),
        "INVEST_EDU_KG_PAPER_DB_PATH": str(tmp_path / "stdio_paper.db"),
        "INVEST_EDU_KG_DATA_DIR": str(settings.data_dir),
        "PYTHONPATH": str(ROOT / "src"),
    })

    async def run() -> dict[str, Any]:
        params = StdioServerParameters(command=sys.executable, args=["-m", "invest_edu_kg.mcp_server"],
                                       env=env, cwd=str(ROOT))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                res = await asyncio.wait_for(
                    session.call_tool("get_walk_forward_benchmark", {"asset": "xau"}), timeout=600
                )
                if getattr(res, "structuredContent", None):
                    sc = res.structuredContent
                    return sc.get("result", sc)
                return json.loads(res.content[0].text)

    body = asyncio.run(run())
    assert body["asset_requested"] == "XAU" and set(body["assets"]) == {"XAU"}
    assert TOP_LEVEL_KEYS <= set(body)


def test_runner_uses_subprocess_when_multithreaded(settings):
    import threading

    from invest_edu_kg.services.walk_forward_runner import run_walk_forward_safely
    from invest_edu_kg.walk_forward import run_walk_forward

    out: dict[str, Any] = {}

    def worker():
        out["threaded"] = run_walk_forward_safely(settings, "BTC")

    t = threading.Thread(target=worker)
    t.start()
    t.join(timeout=600)
    assert not t.is_alive()
    direct = run_walk_forward(settings, asset="BTC")

    def strip(d):
        d = dict(d)
        d.pop("generated_at_utc", None)
        d.pop("execution_time_ms", None)
        return d

    assert strip(out["threaded"]) == strip(direct)


# --- Thread-limit environment and MCP cache ---

THREAD_VARS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)


def test_subprocess_sets_thread_limits(settings, monkeypatch: pytest.MonkeyPatch):
    import subprocess as sp

    from invest_edu_kg.services import walk_forward_runner as runner

    seen: dict[str, Any] = {}

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"engine": "walk_forward_lab_v1", "asset_requested": "ALL", "assets": {}})
        stderr = ""

    def fake_run(cmd, **kwargs):
        seen.update(kwargs.get("env") or {})
        seen["stdin"] = kwargs.get("stdin")
        return FakeProc()

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    for var in THREAD_VARS:
        monkeypatch.setenv(var, "8")  # inherited values must be overridden
    body = runner._run_in_subprocess(settings, "ALL")
    assert body["engine"] == "walk_forward_lab_v1"
    for var in THREAD_VARS:
        assert seen[var] == "1", var
    assert seen["stdin"] == sp.DEVNULL
    assert "INVEST_EDU_KG_PAPER_DB_PATH" not in seen


def test_in_process_path_limits_threads(settings, monkeypatch: pytest.MonkeyPatch):
    import invest_edu_kg.walk_forward as wf
    from invest_edu_kg.services import walk_forward_runner as runner

    observed: dict[str, Any] = {}

    def fake(settings=None, *, asset="ALL", **kwargs):
        from threadpoolctl import threadpool_info

        observed["limits"] = [d["num_threads"] for d in threadpool_info()]
        return {"asset_requested": asset}

    monkeypatch.setattr(wf, "run_walk_forward", fake)
    monkeypatch.setattr(runner.threading, "active_count", lambda: 1)
    assert runner.run_walk_forward_safely(settings, "BTC") == {"asset_requested": "BTC"}
    assert observed["limits"] and all(n == 1 for n in observed["limits"])


class _RunnerSpy:
    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, settings=None, asset="ALL"):
        self.calls.append(asset)
        return {"engine": "walk_forward_lab_v1", "asset_requested": asset,
                "assets": {}, "call_number": len(self.calls)}


@pytest.fixture()
def runner_spy(monkeypatch: pytest.MonkeyPatch) -> _RunnerSpy:
    import invest_edu_kg.services.walk_forward_runner as runner

    spy = _RunnerSpy()
    monkeypatch.setattr(runner, "run_walk_forward_safely", spy)
    return spy


def test_mcp_walk_forward_cache_per_normalized_asset(mcp, runner_spy: _RunnerSpy):
    tools = mcp.invest_lab_tools
    first = tools.get_walk_forward_benchmark("ALL")
    assert tools.get_walk_forward_benchmark(" all ") == first
    assert tools.get_walk_forward_benchmark() == first
    btc = tools.get_walk_forward_benchmark("BTC")
    assert tools.get_walk_forward_benchmark("btc") == btc
    xau = tools.get_walk_forward_benchmark(" Xau ")
    assert tools.get_walk_forward_benchmark("XAU") == xau
    assert runner_spy.calls == ["ALL", "BTC", "XAU"]
    assert btc["asset_requested"] == "BTC" and xau["asset_requested"] == "XAU"
    assert tools.get_walk_forward_benchmark("ETH")["code"] == "INVALID_ASSET"
    assert runner_spy.calls == ["ALL", "BTC", "XAU"]


def test_mcp_walk_forward_cache_via_tool_call(mcp, runner_spy: _RunnerSpy):
    a = _call(mcp, "get_walk_forward_benchmark", {"asset": "btc"})
    b = _call(mcp, "get_walk_forward_benchmark", {"asset": "BTC"})
    assert a == b and runner_spy.calls == ["BTC"]


def test_mcp_walk_forward_errors_are_not_cached(mcp, monkeypatch: pytest.MonkeyPatch):
    import invest_edu_kg.services.walk_forward_runner as runner

    calls: list[str] = []

    def flaky(settings=None, asset="ALL"):
        calls.append(asset)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return {"asset_requested": asset}

    monkeypatch.setattr(runner, "run_walk_forward_safely", flaky)
    tools = mcp.invest_lab_tools
    assert tools.get_walk_forward_benchmark("BTC")["code"] == "WALK_FORWARD_FAILED"
    assert tools.get_walk_forward_benchmark("BTC") == {"asset_requested": "BTC"}
    assert calls == ["BTC", "BTC"]


def test_mcp_refresh_invalidates_walk_forward_cache(mcp, runner_spy: _RunnerSpy, monkeypatch: pytest.MonkeyPatch):
    import invest_edu_kg.mcp_server as mcp_server

    tools = mcp.invest_lab_tools
    tools.get_walk_forward_benchmark("ALL")
    tools.get_walk_forward_benchmark("BTC")
    assert runner_spy.calls == ["ALL", "BTC"]

    guarded = tools.refresh_data(confirm=False)
    assert guarded["refreshed"] is False
    tools.get_walk_forward_benchmark("ALL")
    assert runner_spy.calls == ["ALL", "BTC"]  # confirm=False keeps the cache

    def failing_refresh(settings=None, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(mcp_server, "refresh_incremental", failing_refresh)
    assert tools.refresh_data(confirm=True)["code"] == "REFRESH_FAILED"
    tools.get_walk_forward_benchmark("BTC")
    assert runner_spy.calls == ["ALL", "BTC"]  # failed refresh keeps the cache

    monkeypatch.setattr(
        mcp_server, "refresh_incremental",
        lambda settings=None, **kwargs: {"mocked": True, "any_source_fetched": False},
    )
    ok = tools.refresh_data(confirm=True)
    assert ok["status"] == "ok" and ok["refreshed"] is True
    tools.get_walk_forward_benchmark("ALL")
    tools.get_walk_forward_benchmark("btc")
    assert runner_spy.calls == ["ALL", "BTC", "ALL", "BTC"]
    tools.get_walk_forward_benchmark("ALL")
    assert runner_spy.calls == ["ALL", "BTC", "ALL", "BTC"]
