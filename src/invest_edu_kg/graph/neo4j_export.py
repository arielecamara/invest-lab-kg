"""Neo4j CSV + import.cypher + manifest.json exporter from kg.json / SQLite (Decision 6)."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any

import networkx as nx

from invest_edu_kg.graph.build import KG_SCHEMA_VERSION, build_networkx_graph, load_graph_json
from invest_edu_kg.timeutil import now_utc

NODE_SPECS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "Asset": (
        "nodes_Asset.csv",
        [
            ("id:ID", "id"),
            ("asset_id", "asset_id"),
            ("name", "name"),
            ("asset_class", "asset_class"),
            ("quote_currency", "quote_currency"),
            (":LABEL", "label"),
        ],
    ),
    "PriceMovement": (
        "nodes_PriceMovement.csv",
        [
            ("id:ID", "id"),
            ("asset_id", "asset_id"),
            ("window_start_utc", "window_start_utc"),
            ("window_end_utc", "window_end_utc"),
            ("start_price:double", "start_price"),
            ("end_price:double", "end_price"),
            ("return_pct:double", "return_pct"),
            ("direction", "direction"),
            ("threshold_pct:double", "threshold_pct"),
            ("detection_rule", "detection_rule"),
            (":LABEL", "label"),
        ],
    ),
    "NewsArticle": (
        "nodes_NewsArticle.csv",
        [
            ("id:ID", "id"),
            ("title", "title"),
            ("primary_category", "primary_category"),
            ("categories:string[]", "categories"),
            ("published_at_utc", "published_at_utc"),
            ("occurred_at_utc", "occurred_at_utc"),
            ("url", "url"),
            ("language", "language"),
            ("summary", "summary"),
            (":LABEL", "label"),
        ],
    ),
    "MacroObservation": (
        "nodes_MacroObservation.csv",
        [
            ("id:ID", "id"),
            ("series_id", "series_id"),
            ("name", "name"),
            ("observation_date", "observation_date"),
            ("realtime_start", "realtime_start"),
            ("realtime_end", "realtime_end"),
            ("observed_at_utc", "observed_at_utc"),
            ("released_at_utc", "released_at_utc"),
            ("release_estimated:boolean", "release_estimated"),
            ("value:double", "value"),
            ("unit", "unit"),
            ("change_value:double", "change_value"),
            (":LABEL", "label"),
        ],
    ),
    "Source": (
        "nodes_Source.csv",
        [
            ("id:ID", "id"),
            ("source_type", "source_type"),
            ("publisher", "publisher"),
            ("trust_tier:int", "trust_tier"),
            ("title", "title"),
            ("url", "url"),
            ("published_at_utc", "published_at_utc"),
            (":LABEL", "label"),
        ],
    ),
}

REL_SPECS: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "OF_ASSET": (
        "rels_OF_ASSET.csv",
        [
            (":START_ID", "source"),
            (":END_ID", "target"),
            (":TYPE", "type"),
        ],
    ),
    "ASSOCIATED_WITH": (
        "rels_ASSOCIATED_WITH.csv",
        [
            (":START_ID", "source"),
            (":END_ID", "target"),
            (":TYPE", "type"),
            ("lag_hours:double", "lag_hours"),
            ("in_window:boolean", "in_window"),
            ("category_match:boolean", "category_match"),
            ("link_rule", "link_rule"),
            ("window", "window"),
            ("buildup_ratio:double", "buildup_ratio"),
            ("days_elevated:int", "days_elevated"),
            ("baseline_30d_avg:double", "baseline_30d_avg"),
            ("buildup_category", "buildup_category"),
        ],
    ),
    "CITED_IN": (
        "rels_CITED_IN.csv",
        [
            (":START_ID", "source"),
            (":END_ID", "target"),
            (":TYPE", "type"),
        ],
    ),
}


def _fmt_csv_val(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, list):
        return ";".join(str(x) for x in val)
    return str(val)


def _generate_import_cypher() -> str:
    return """// Idempotent Neo4j 5 import script for invest-edu-kg (Schema v1.2 — Decision 6)
// Copy all CSV files from data/neo4j_export/ into your Neo4j import/ directory, then run this script.

CREATE CONSTRAINT asset_id IF NOT EXISTS FOR (n:Asset) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT price_movement_id IF NOT EXISTS FOR (n:PriceMovement) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT news_article_id IF NOT EXISTS FOR (n:NewsArticle) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT macro_observation_id IF NOT EXISTS FOR (n:MacroObservation) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT source_id IF NOT EXISTS FOR (n:Source) REQUIRE n.id IS UNIQUE;

CREATE INDEX article_published IF NOT EXISTS FOR (n:NewsArticle) ON (n.published_at_utc);
CREATE INDEX article_primary_category IF NOT EXISTS FOR (n:NewsArticle) ON (n.primary_category);
CREATE INDEX movement_end IF NOT EXISTS FOR (n:PriceMovement) ON (n.window_end_utc);
CREATE INDEX macro_released IF NOT EXISTS FOR (n:MacroObservation) ON (n.released_at_utc);
CREATE INDEX macro_vintage IF NOT EXISTS FOR (n:MacroObservation) ON (n.series_id, n.observation_date, n.realtime_start);

LOAD CSV WITH HEADERS FROM 'file:///nodes_Asset.csv' AS row
MERGE (n:Asset {id: row.`id:ID`})
SET n.asset_id = row.asset_id,
    n.name = row.name,
    n.asset_class = row.asset_class,
    n.quote_currency = row.quote_currency;

LOAD CSV WITH HEADERS FROM 'file:///nodes_PriceMovement.csv' AS row
MERGE (n:PriceMovement {id: row.`id:ID`})
SET n.asset_id = row.asset_id,
    n.window_start_utc = row.window_start_utc,
    n.window_end_utc = row.window_end_utc,
    n.start_price = toFloat(row.`start_price:double`),
    n.end_price = toFloat(row.`end_price:double`),
    n.return_pct = toFloat(row.`return_pct:double`),
    n.direction = row.direction,
    n.threshold_pct = toFloat(row.`threshold_pct:double`),
    n.detection_rule = row.detection_rule;

LOAD CSV WITH HEADERS FROM 'file:///nodes_NewsArticle.csv' AS row
MERGE (n:NewsArticle {id: row.`id:ID`})
SET n.title = row.title,
    n.primary_category = row.primary_category,
    n.categories = CASE WHEN row.`categories:string[]` = '' THEN [] ELSE split(row.`categories:string[]`, ';') END,
    n.published_at_utc = row.published_at_utc,
    n.occurred_at_utc = CASE WHEN row.occurred_at_utc = '' THEN NULL ELSE row.occurred_at_utc END,
    n.url = row.url,
    n.language = row.language,
    n.summary = CASE WHEN row.summary = '' THEN NULL ELSE row.summary END;

LOAD CSV WITH HEADERS FROM 'file:///nodes_MacroObservation.csv' AS row
MERGE (n:MacroObservation {id: row.`id:ID`})
SET n.series_id = row.series_id,
    n.name = row.name,
    n.observation_date = row.observation_date,
    n.realtime_start = row.realtime_start,
    n.realtime_end = row.realtime_end,
    n.observed_at_utc = row.observed_at_utc,
    n.released_at_utc = row.released_at_utc,
    n.release_estimated = (row.`release_estimated:boolean` = 'true'),
    n.value = CASE WHEN row.`value:double` = '' THEN NULL ELSE toFloat(row.`value:double`) END,
    n.unit = row.unit,
    n.change_value = CASE WHEN row.`change_value:double` = '' THEN NULL ELSE toFloat(row.`change_value:double`) END;

LOAD CSV WITH HEADERS FROM 'file:///nodes_Source.csv' AS row
MERGE (n:Source {id: row.`id:ID`})
SET n.source_type = row.source_type,
    n.publisher = row.publisher,
    n.trust_tier = CASE WHEN row.`trust_tier:int` = '' THEN NULL ELSE toInteger(row.`trust_tier:int`) END,
    n.title = row.title,
    n.url = row.url,
    n.published_at_utc = CASE WHEN row.published_at_utc = '' THEN NULL ELSE row.published_at_utc END;

LOAD CSV WITH HEADERS FROM 'file:///rels_OF_ASSET.csv' AS row
MATCH (a {id: row.`:START_ID`}), (b {id: row.`:END_ID`})
MERGE (a)-[r:OF_ASSET]->(b);

LOAD CSV WITH HEADERS FROM 'file:///rels_ASSOCIATED_WITH.csv' AS row
MATCH (a {id: row.`:START_ID`}), (b {id: row.`:END_ID`})
MERGE (a)-[r:ASSOCIATED_WITH]->(b)
SET r.lag_hours = toFloat(row.`lag_hours:double`),
    r.in_window = CASE WHEN row.`in_window:boolean` = '' THEN NULL ELSE (row.`in_window:boolean` = 'true') END,
    r.category_match = CASE WHEN row.`category_match:boolean` = '' THEN NULL ELSE (row.`category_match:boolean` = 'true') END,
    r.link_rule = row.link_rule,
    r.window = CASE WHEN row.window = '' THEN NULL ELSE row.window END,
    r.buildup_ratio = CASE WHEN row.`buildup_ratio:double` = '' THEN NULL ELSE toFloat(row.`buildup_ratio:double`) END,
    r.days_elevated = CASE WHEN row.`days_elevated:int` = '' THEN NULL ELSE toInteger(row.`days_elevated:int`) END,
    r.baseline_30d_avg = CASE WHEN row.`baseline_30d_avg:double` = '' THEN NULL ELSE toFloat(row.`baseline_30d_avg:double`) END,
    r.buildup_category = CASE WHEN row.buildup_category = '' THEN NULL ELSE row.buildup_category END;

LOAD CSV WITH HEADERS FROM 'file:///rels_CITED_IN.csv' AS row
MATCH (a {id: row.`:START_ID`}), (b {id: row.`:END_ID`})
MERGE (a)-[r:CITED_IN]->(b);
"""


def export_graph_to_neo4j(
    g: nx.MultiDiGraph,
    export_dir: Path,
) -> dict[str, Any]:
    """Write Neo4j CSV files, import.cypher, and manifest.json to export_dir."""
    export_dir.mkdir(parents=True, exist_ok=True)
    file_counts: dict[str, int] = {}

    for label, (filename, cols) in NODE_SPECS.items():
        rows = []
        for node_id in sorted(g.nodes()):
            attrs = g.nodes[node_id]
            if attrs.get("label") != label:
                continue
            record = {"id": node_id, **attrs}
            rows.append([_fmt_csv_val(record.get(attr_key)) for _, attr_key in cols])

        out_path = export_dir / filename
        with out_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh, quoting=csv.QUOTE_MINIMAL)
            writer.writerow([header for header, _ in cols])
            writer.writerows(rows)
        file_counts[filename] = len(rows)

    for rel_type, (filename, cols) in REL_SPECS.items():
        edges = []
        for u, v, _k, attrs in g.edges(keys=True, data=True):
            if attrs.get("type") != rel_type:
                continue
            edges.append({"source": u, "target": v, **attrs})
        edges.sort(key=lambda e: (str(e["source"]), str(e["target"]), str(e.get("link_rule", ""))))

        out_path = export_dir / filename
        with out_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh, quoting=csv.QUOTE_MINIMAL)
            writer.writerow([header for header, _ in cols])
            for e in edges:
                writer.writerow([_fmt_csv_val(e.get(attr_key)) for _, attr_key in cols])
        file_counts[filename] = len(edges)

    cypher_path = export_dir / "import.cypher"
    cypher_path.write_text(_generate_import_cypher(), encoding="utf-8")

    manifest = {
        "schema_version": KG_SCHEMA_VERSION,
        "exported_at_utc": now_utc(),
        "export_dir": str(export_dir),
        "files": file_counts,
        "cypher_script": "import.cypher",
    }
    manifest_path = export_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def export_neo4j(
    export_dir: Path,
    *,
    graph_path: Path | None = None,
    conn: sqlite3.Connection | None = None,
    macro_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export Neo4j bundle from kg.json if available, otherwise directly from SQLite."""
    if graph_path is not None and graph_path.exists():
        g = load_graph_json(graph_path)
    elif conn is not None:
        g = build_networkx_graph(conn, macro_config=macro_config)
    else:
        raise ValueError("Provide either an existing graph_path or a SQLite connection.")
    return export_graph_to_neo4j(g, export_dir)
