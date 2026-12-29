"""Phase 3.1: Decision 6 schema invariants on the graph builder and on the rebuilt
data/graph/kg.json + data/exports/neo4j artefacts (read-only checks; skipped if absent)."""

from __future__ import annotations

import csv
import json
import shutil
import sqlite3
from collections import Counter
from pathlib import Path

import pytest

from invest_edu_kg.config import find_project_root
from invest_edu_kg.graph.build import build_networkx_graph
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session

ROOT = find_project_root()
KG_JSON = ROOT / "data" / "graph" / "kg.json"
NEO4J_DIR = ROOT / "data" / "exports" / "neo4j"
REAL_DB = ROOT / "data" / "sqlite" / "invest_edu.db"

EXPECTED_NODES = {"Asset": 2, "PriceMovement": 230, "NewsArticle": 3476, "MacroObservation": 2726, "Source": 3483}
EXPECTED_EDGES = {"OF_ASSET": 230, "ASSOCIATED_WITH": 6810, "CITED_IN": 6203}
NEWS_FIELDS = {"id", "label", "title", "primary_category", "categories", "published_at_utc", "url", "language"}

needs_kg = pytest.mark.skipif(not KG_JSON.exists(), reason="data/graph/kg.json not present")
needs_neo4j = pytest.mark.skipif(not (NEO4J_DIR / "manifest.json").exists(), reason="Neo4j export not present")
needs_db = pytest.mark.skipif(not REAL_DB.exists(), reason="data/sqlite/invest_edu.db not present")


def _load_kg() -> dict:
    return json.loads(KG_JSON.read_text(encoding="utf-8"))


def _csv_rows(name: str) -> list[dict[str, str]]:
    with (NEO4J_DIR / name).open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _snapshot_db(tmp_path: Path) -> Path:
    """Copy the real DB (+ WAL/SHM) into tmp_path so the original is never opened."""
    dst = tmp_path / REAL_DB.name
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(REAL_DB) + suffix)
        if src.exists():
            shutil.copy2(src, Path(str(dst) + suffix))
    return dst


# ---------------------------------------------------------------------------
# Graph builder (unit level)
# ---------------------------------------------------------------------------

def test_builder_decision6_invariants(tmp_path: Path) -> None:
    db_path = tmp_path / "kg.db"
    init_db(db_path)
    with session(db_path) as conn:
        repo.upsert_asset(conn, asset_id="XAU", name="Gold", asset_class="commodity", quote_currency="USD", price_source="test")
        repo.upsert_source(conn, source_id="src_fred", source_type="macro_provider", publisher="FRED / ALFRED",
                           url="https://fred.stlouisfed.org/", retrieved_at_utc="2026-02-11T00:00:00Z")
        repo.upsert_source(conn, source_id="src_news", source_type="news_article", publisher="reuters.com", trust_tier=1,
                           title="Inflation and Fed", url="https://www.reuters.com/x",
                           published_at_utc="2026-02-10T10:00:00Z", retrieved_at_utc="2026-02-11T00:00:00Z")
        repo.upsert_news_article(conn, article_id="na_multi", title="Inflation and Fed", primary_category="inflation",
                                 categories=["inflation", "central_banks_rates"], published_at_utc="2026-02-10T10:00:00Z",
                                 url="https://www.reuters.com/x", classifier="test", ingested_at_utc="2026-02-11T00:00:00Z")
        repo.link_article_source(conn, "na_multi", "src_news")
        repo.upsert_price_movement(conn, {
            "movement_id": "pm_XAU_20260210T235959Z", "asset_id": "XAU",
            "window_start_utc": "2026-02-09T23:59:59Z", "window_end_utc": "2026-02-10T23:59:59Z",
            "start_price": 2800.0, "end_price": 2850.0, "return_pct": 1.7857, "direction": "up",
            "threshold_pct": 1.5, "detection_rule": "daily_close_to_close_abs_return_v1",
            "detected_at_utc": "2026-02-11T00:00:00Z"})
        for rt in ("2026-02-10", "2026-03-10"):
            repo.upsert_macro_observation(conn, {
                "macro_id": f"mo_CPIAUCSL_20260101_{rt.replace('-', '')}", "series_id": "CPIAUCSL", "name": "US CPI",
                "observation_date": "2026-01-01", "realtime_start": rt, "realtime_end": "9999-12-31",
                "observed_at_utc": "2026-01-01T00:00:00Z", "released_at_utc": f"{rt}T00:00:00Z",
                "release_estimated": 0, "value": 3.1, "unit": "index", "source_id": "src_fred",
                "ingested_at_utc": "2026-03-11T00:00:00Z"})
        repo.upsert_macro_movement_link(conn, macro_id="mo_CPIAUCSL_20260101_20260210",
                                        movement_id="pm_XAU_20260210T235959Z", lag_hours=23.9,
                                        link_rule="strict_utc_macro_lookback_72h_v1")
        g = build_networkx_graph(conn)

    labels = {n: d["label"] for n, d in g.nodes(data=True)}
    assert sorted(g.nodes["article:na_multi"]["categories"]) == ["central_banks_rates", "inflation"]
    for mid in ("macro:mo_CPIAUCSL_20260101_20260210", "macro:mo_CPIAUCSL_20260101_20260310"):
        assert g.nodes[mid]["realtime_start"] and g.nodes[mid]["realtime_end"]
    # Macro nodes never point to an Asset, and OF_ASSET is only PriceMovement -> Asset.
    for u, v, _k, d in g.edges(keys=True, data=True):
        assert not (labels[u] == "MacroObservation" and labels[v] == "Asset")
        if d.get("type") == "OF_ASSET":
            assert (labels[u], labels[v]) == ("PriceMovement", "Asset")
    macro_targets = {labels[v] for _u, v in g.out_edges("macro:mo_CPIAUCSL_20260101_20260210")}
    assert macro_targets <= {"PriceMovement", "Source"}


# ---------------------------------------------------------------------------
# Rebuilt kg.json
# ---------------------------------------------------------------------------

@needs_kg
def test_kg_json_schema_version_and_counts() -> None:
    d = _load_kg()
    assert d["graph"]["schema_version"] == "1.2"
    nodes, links = d["nodes"], d["links"]
    assert len({n["id"] for n in nodes}) == len(nodes), "duplicate node ids"
    assert dict(Counter(n["label"] for n in nodes)) == EXPECTED_NODES
    assert len(nodes) == sum(EXPECTED_NODES.values()) == 9917
    assert dict(Counter(e["type"] for e in links)) == EXPECTED_EDGES
    assert len(links) == sum(EXPECTED_EDGES.values()) == 13243


@needs_kg
def test_kg_json_newsarticle_fields_and_multi_category() -> None:
    news = [n for n in _load_kg()["nodes"] if n["label"] == "NewsArticle"]
    assert news
    for n in news:
        assert NEWS_FIELDS <= set(n), f"missing fields on {n['id']}: {NEWS_FIELDS - set(n)}"
        assert isinstance(n["categories"], list) and n["categories"]
        assert n["primary_category"] in n["categories"]
        assert n["published_at_utc"].endswith("Z")
    assert sum(1 for n in news if len(n["categories"]) > 1) > 0, "no multi-category article found"


@needs_kg
def test_kg_json_macro_vintages_and_no_macro_of_asset() -> None:
    d = _load_kg()
    lab = {n["id"]: n["label"] for n in d["nodes"]}
    macros = [n for n in d["nodes"] if n["label"] == "MacroObservation"]
    assert macros
    for m in macros:
        assert m.get("realtime_start") and m.get("realtime_end")
        assert m["realtime_end"] >= m["realtime_start"]
    for e in d["links"]:
        s, t = lab.get(e["source"]), lab.get(e["target"])
        assert not (s == "MacroObservation" and t == "Asset")
        assert not (s == "Asset" and t == "MacroObservation")
        if e["type"] == "OF_ASSET":
            assert (s, t) == ("PriceMovement", "Asset")
        if s == "MacroObservation":
            assert (e["type"], t) in {("ASSOCIATED_WITH", "PriceMovement"), ("CITED_IN", "Source")}


@needs_kg
def test_kg_json_associated_with_has_no_future_leakage() -> None:
    d = _load_kg()
    byid = {n["id"]: n for n in d["nodes"]}
    leaks = []
    for e in d["links"]:
        if e["type"] != "ASSOCIATED_WITH":
            continue
        src, tgt = byid[e["source"]], byid[e["target"]]
        assert tgt["label"] == "PriceMovement"
        ts = src["published_at_utc"] if src["label"] == "NewsArticle" else src["released_at_utc"]
        if ts > tgt["window_end_utc"]:
            leaks.append((e["source"], e["target"]))
        if src["label"] == "MacroObservation" and src["realtime_start"] > tgt["window_end_utc"][:10]:
            leaks.append((e["source"], e["target"], "vintage"))
    assert leaks == []


# ---------------------------------------------------------------------------
# Neo4j CSV export
# ---------------------------------------------------------------------------

@needs_neo4j
def test_neo4j_export_counts_match_manifest_and_expected() -> None:
    manifest = json.loads((NEO4J_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "1.2"
    for label, n in EXPECTED_NODES.items():
        assert len(_csv_rows(f"nodes_{label}.csv")) == n == manifest["files"][f"nodes_{label}.csv"]
    for rel, n in EXPECTED_EDGES.items():
        assert len(_csv_rows(f"rels_{rel}.csv")) == n == manifest["files"][f"rels_{rel}.csv"]


@needs_neo4j
def test_neo4j_export_decision6_invariants() -> None:
    macro_ids = {r["id:ID"] for r in _csv_rows("nodes_MacroObservation.csv")}
    asset_ids = {r["id:ID"] for r in _csv_rows("nodes_Asset.csv")}
    mv_ids = {r["id:ID"] for r in _csv_rows("nodes_PriceMovement.csv")}

    mac = _csv_rows("nodes_MacroObservation.csv")
    assert all(r["realtime_start"] and r["realtime_end"] for r in mac)
    assert all(r[":LABEL"] == "MacroObservation" for r in mac)

    news = _csv_rows("nodes_NewsArticle.csv")
    assert all(r["title"] and r["published_at_utc"] and r["url"] and r["primary_category"] for r in news)
    cats = [r["categories:string[]"].split(";") for r in news]
    assert all(c and c != [""] for c in cats)
    assert sum(1 for c in cats if len(c) > 1) > 0

    of_asset = _csv_rows("rels_OF_ASSET.csv")
    assert all(r[":START_ID"] in mv_ids and r[":END_ID"] in asset_ids for r in of_asset)
    assert not any(r[":START_ID"] in macro_ids or r[":END_ID"] in macro_ids for r in of_asset)
    for rel in ("rels_ASSOCIATED_WITH.csv", "rels_CITED_IN.csv"):
        assert not any(r[":END_ID"] in asset_ids for r in _csv_rows(rel))


@needs_kg
@needs_neo4j
def test_neo4j_export_ids_match_kg_json() -> None:
    d = _load_kg()
    kg_ids = {label: {n["id"] for n in d["nodes"] if n["label"] == label} for label in EXPECTED_NODES}
    for label in EXPECTED_NODES:
        assert {r["id:ID"] for r in _csv_rows(f"nodes_{label}.csv")} == kg_ids[label]


# ---------------------------------------------------------------------------
# SQLite source of truth (snapshot copy)
# ---------------------------------------------------------------------------

@needs_db
def test_sqlite_snapshot_matches_graph_counts_and_vintages(tmp_path: Path) -> None:
    db = _snapshot_db(tmp_path)
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        q = lambda s: conn.execute(s).fetchone()[0]
        assert q("SELECT COUNT(*) FROM assets") == EXPECTED_NODES["Asset"]
        assert q("SELECT COUNT(*) FROM price_movements") == EXPECTED_NODES["PriceMovement"]
        assert q("SELECT COUNT(*) FROM news_articles") == EXPECTED_NODES["NewsArticle"]
        assert q("SELECT COUNT(*) FROM macro_observations") == EXPECTED_NODES["MacroObservation"]
        assert q("SELECT COUNT(*) FROM sources") == EXPECTED_NODES["Source"]
        assert q("SELECT COUNT(*) FROM article_movement_links") + q("SELECT COUNT(*) FROM macro_movement_links") + q("SELECT COUNT(*) FROM article_movement_buildup_links") \
            == EXPECTED_EDGES["ASSOCIATED_WITH"]
        # released_at_utc derives from the ALFRED vintage: next UTC midnight after realtime_start.
        assert q("SELECT COUNT(*) FROM macro_observations WHERE date(released_at_utc) != date(realtime_start, '+1 day')") == 0
        assert q(
            "SELECT COUNT(*) FROM macro_movement_links l JOIN macro_observations m USING(macro_id) "
            "JOIN price_movements p USING(movement_id) WHERE m.realtime_start > substr(p.window_end_utc, 1, 10)"
        ) == 0
    finally:
        conn.close()
