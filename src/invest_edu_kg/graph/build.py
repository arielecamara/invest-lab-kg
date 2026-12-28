"""Build deterministic embedded NetworkX MultiDiGraph from SQLite and persist as kg.json (Decision 6)."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import networkx as nx

from invest_edu_kg.narrative_buildup import WINDOW_BUILDUP, WINDOW_IMMEDIATE, WINDOW_MACRO
from invest_edu_kg.storage import repositories as repo

KG_SCHEMA_VERSION = "1.2"
from invest_edu_kg.timeutil import now_utc


def build_networkx_graph(
    conn: sqlite3.Connection,
    macro_config: dict[str, Any] | None = None,
) -> nx.MultiDiGraph:
    """Construct a MultiDiGraph from SQLite tables (single source of truth).

    Node labels (Decision 6): Asset, PriceMovement, NewsArticle, MacroObservation, Source.
    Relations:
      - (PriceMovement)-[:OF_ASSET]->(Asset)   [strictly PriceMovement -> Asset; NO MacroObservation -> Asset]
      - (NewsArticle)-[:ASSOCIATED_WITH]->(PriceMovement)
      - (MacroObservation)-[:ASSOCIATED_WITH]->(PriceMovement)
      - (NewsArticle)-[:CITED_IN]->(Source)
      - (MacroObservation)-[:CITED_IN]->(Source)
    """
    g = nx.MultiDiGraph()

    # 1. Asset nodes
    for row in conn.execute("SELECT * FROM assets ORDER BY asset_id ASC"):
        node_id = f"asset:{row['asset_id']}"
        g.add_node(
            node_id,
            label="Asset",
            asset_id=row["asset_id"],
            name=row["name"],
            asset_class=row["asset_class"],
            quote_currency=row["quote_currency"],
        )

    # 2. Source nodes
    for row in conn.execute("SELECT * FROM sources ORDER BY source_id ASC"):
        node_id = f"source:{row['source_id']}"
        g.add_node(
            node_id,
            label="Source",
            source_type=row["source_type"],
            publisher=row["publisher"],
            trust_tier=row["trust_tier"],
            title=row["title"],
            url=row["url"],
            published_at_utc=row["published_at_utc"],
        )

    # 3. PriceMovement nodes + OF_ASSET edges
    for row in conn.execute("SELECT * FROM price_movements ORDER BY movement_id ASC"):
        node_id = f"movement:{row['movement_id']}"
        g.add_node(
            node_id,
            label="PriceMovement",
            asset_id=row["asset_id"],
            window_start_utc=row["window_start_utc"],
            window_end_utc=row["window_end_utc"],
            start_price=row["start_price"],
            end_price=row["end_price"],
            return_pct=row["return_pct"],
            direction=row["direction"],
            threshold_pct=row["threshold_pct"],
            detection_rule=row["detection_rule"],
        )
        asset_node = f"asset:{row['asset_id']}"
        if g.has_node(asset_node):
            g.add_edge(node_id, asset_node, key="OF_ASSET", type="OF_ASSET")

    # 4. NewsArticle nodes (with multi-category list)
    cats_by_article: dict[str, list[str]] = {}
    for row in conn.execute(
        "SELECT article_id, category FROM article_categories ORDER BY article_id ASC, category ASC"
    ):
        cats_by_article.setdefault(str(row["article_id"]), []).append(str(row["category"]))

    for row in conn.execute("SELECT * FROM news_articles ORDER BY article_id ASC"):
        art_id = str(row["article_id"])
        node_id = f"article:{art_id}"
        cats = cats_by_article.get(art_id) or [str(row["primary_category"])]
        g.add_node(
            node_id,
            label="NewsArticle",
            title=row["title"],
            primary_category=row["primary_category"],
            categories=cats,
            published_at_utc=row["published_at_utc"],
            occurred_at_utc=row["occurred_at_utc"],
            url=row["url"],
            language=row["language"],
            summary=(row["summary"] if "summary" in row.keys() else None) or None,
        )

    # 5. MacroObservation nodes + CITED_IN edges (NO OF_ASSET edge per Decision 6)
    for row in conn.execute("SELECT * FROM macro_observations ORDER BY macro_id ASC"):
        node_id = f"macro:{row['macro_id']}"
        g.add_node(
            node_id,
            label="MacroObservation",
            series_id=row["series_id"],
            name=row["name"],
            observation_date=row["observation_date"],
            realtime_start=row["realtime_start"],
            realtime_end=row["realtime_end"],
            observed_at_utc=row["observed_at_utc"],
            released_at_utc=row["released_at_utc"],
            release_estimated=bool(row["release_estimated"]),
            value=row["value"],
            unit=row["unit"],
            change_value=row["change_value"],
        )
        src_node = f"source:{row['source_id']}"
        if g.has_node(src_node):
            g.add_edge(node_id, src_node, key="CITED_IN", type="CITED_IN")

    # 6. NewsArticle -> Source CITED_IN edges
    for row in conn.execute(
        "SELECT article_id, source_id FROM article_sources ORDER BY article_id ASC, source_id ASC"
    ):
        art_node = f"article:{row['article_id']}"
        src_node = f"source:{row['source_id']}"
        if g.has_node(art_node) and g.has_node(src_node):
            g.add_edge(art_node, src_node, key="CITED_IN", type="CITED_IN")

    # 7. NewsArticle -> PriceMovement ASSOCIATED_WITH edges
    has_window = "window" in {
        str(r[1]) for r in conn.execute("PRAGMA table_info(article_movement_links)")
    }
    window_col = "window" if has_window else f"'{WINDOW_IMMEDIATE}' AS window"
    for row in conn.execute(
        f"""
        SELECT article_id, movement_id, lag_hours, in_window, category_match, link_rule, {window_col}
        FROM article_movement_links
        ORDER BY article_id ASC, movement_id ASC
        """
    ):
        art_node = f"article:{row['article_id']}"
        mv_node = f"movement:{row['movement_id']}"
        if g.has_node(art_node) and g.has_node(mv_node):
            g.add_edge(
                art_node,
                mv_node,
                key="ASSOCIATED_WITH",
                type="ASSOCIATED_WITH",
                lag_hours=row["lag_hours"],
                in_window=bool(row["in_window"]),
                category_match=bool(row["category_match"]),
                link_rule=row["link_rule"],
                window=row["window"] or WINDOW_IMMEDIATE,
                buildup_ratio=None,
                days_elevated=None,
                baseline_30d_avg=None,
                buildup_category=None,
            )

    # 7b. NewsArticle -> PriceMovement ASSOCIATED_WITH edges for the 7-day narrative buildup (v1.2).
    # A buildup link never shares an (article, movement) pair with a 24h_immediate link, so the
    # MultiDiGraph edge key stays "ASSOCIATED_WITH".
    has_buildup = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'article_movement_buildup_links'"
    ).fetchone()
    if has_buildup:
        for row in conn.execute(
            """
            SELECT article_id, movement_id, buildup_category, lag_hours, in_window, category_match,
                   link_rule, window, buildup_ratio, days_elevated, baseline_30d_avg
            FROM article_movement_buildup_links
            ORDER BY article_id ASC, movement_id ASC
            """
        ):
            art_node = f"article:{row['article_id']}"
            mv_node = f"movement:{row['movement_id']}"
            if g.has_node(art_node) and g.has_node(mv_node):
                if g.has_edge(art_node, mv_node, key="ASSOCIATED_WITH"):
                    continue
                g.add_edge(
                    art_node,
                    mv_node,
                    key="ASSOCIATED_WITH",
                    type="ASSOCIATED_WITH",
                    lag_hours=row["lag_hours"],
                    in_window=bool(row["in_window"]),
                    category_match=bool(row["category_match"]),
                    link_rule=row["link_rule"],
                    window=row["window"] or WINDOW_BUILDUP,
                    buildup_ratio=row["buildup_ratio"],
                    days_elevated=int(row["days_elevated"]),
                    baseline_30d_avg=row["baseline_30d_avg"],
                    buildup_category=row["buildup_category"],
                )

    # 8. MacroObservation -> PriceMovement ASSOCIATED_WITH edges
    for row in conn.execute(
        """
        SELECT macro_id, movement_id, lag_hours, link_rule
        FROM macro_movement_links
        ORDER BY macro_id ASC, movement_id ASC
        """
    ):
        mi_node = f"macro:{row['macro_id']}"
        mv_node = f"movement:{row['movement_id']}"
        if g.has_node(mi_node) and g.has_node(mv_node):
            g.add_edge(
                mi_node,
                mv_node,
                key="ASSOCIATED_WITH",
                type="ASSOCIATED_WITH",
                lag_hours=row["lag_hours"],
                in_window=None,
                category_match=None,
                link_rule=row["link_rule"],
                window=WINDOW_MACRO,
                buildup_ratio=None,
                days_elevated=None,
                baseline_30d_avg=None,
                buildup_category=None,
            )

    return g


def serialize_graph_deterministic(g: nx.MultiDiGraph) -> dict[str, Any]:
    """Produce a deterministically sorted NetworkX node-link dictionary."""
    nodes = []
    for node_id in sorted(g.nodes()):
        attrs = dict(g.nodes[node_id])
        nodes.append({"id": node_id, **attrs})

    edges_raw = []
    for u, v, k, attrs in g.edges(keys=True, data=True):
        edge_dict = {"source": u, "target": v, "key": k, **dict(attrs)}
        edges_raw.append(edge_dict)

    edges_raw.sort(
        key=lambda e: (str(e["source"]), str(e.get("type", "")), str(e["target"]), str(e.get("key", "")))
    )

    return {
        "directed": True,
        "multigraph": True,
        "graph": {"schema_version": KG_SCHEMA_VERSION},
        "nodes": nodes,
        "links": edges_raw,
    }


def load_graph_json(graph_path: Path) -> nx.MultiDiGraph:
    """Load kg.json back into a NetworkX MultiDiGraph."""
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    return nx.node_link_graph(data, directed=True, multigraph=True, edges="links")


def build_and_save_graph(
    conn: sqlite3.Connection,
    graph_path: Path,
    *,
    macro_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rebuild MultiDiGraph from SQLite and write deterministically to kg.json."""
    g = build_networkx_graph(conn, macro_config=macro_config)
    payload = serialize_graph_deterministic(g)

    graph_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = graph_path.with_suffix(graph_path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, graph_path)

    node_counts: dict[str, int] = {}
    for n in payload["nodes"]:
        lbl = str(n.get("label", "Unknown"))
        node_counts[lbl] = node_counts.get(lbl, 0) + 1

    edge_counts: dict[str, int] = {}
    for e in payload["links"]:
        et = str(e.get("type", "Unknown"))
        edge_counts[et] = edge_counts.get(et, 0) + 1

    repo.set_checkpoint(
        conn,
        source="graph",
        cursor_or_window_utc="kg.json",
        status="done",
        updated_at_utc=now_utc(),
    )
    conn.commit()

    return {
        "graph_path": str(graph_path),
        "total_nodes": len(payload["nodes"]),
        "total_edges": len(payload["links"]),
        "nodes_by_label": node_counts,
        "edges_by_type": edge_counts,
    }
