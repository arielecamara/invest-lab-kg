"""Unit tests for Decision 6 NetworkX KG (NewsArticle, MacroObservation vintages, no macro OF_ASSET) & Neo4j export."""

import csv

from invest_edu_kg.graph.build import build_and_save_graph, load_graph_json
from invest_edu_kg.graph.neo4j_export import export_neo4j
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.storage.db import init_db, session


def test_decision6_graph_and_neo4j_export(tmp_path):
    db_path = tmp_path / "kg.db"
    init_db(db_path)

    with session(db_path) as conn:
        repo.upsert_asset(conn, asset_id="BTC", name="Bitcoin", asset_class="crypto", quote_currency="USD", price_source="coingecko")
        repo.upsert_source(
            conn,
            source_id="src_gdelt_abc",
            source_type="news_article",
            publisher="coindesk.com",
            trust_tier=3,
            title="Bitcoin ETF inflows surge amid SEC regulation shift",
            url="https://coindesk.com/btc-etf",
            published_at_utc="2026-02-10T10:00:00Z",
            retrieved_at_utc="2026-02-11T00:00:00Z",
        )
        repo.upsert_source(
            conn,
            source_id="src_fred",
            source_type="macro_provider",
            publisher="FRED / ALFRED",
            url="https://fred.stlouisfed.org/",
            retrieved_at_utc="2026-02-11T00:00:00Z",
        )
        repo.upsert_news_article(
            conn,
            article_id="na_abc",
            title="Bitcoin ETF inflows surge amid SEC regulation shift",
            primary_category="crypto_regulation",
            categories=["crypto_regulation", "etfs_institutional"],
            published_at_utc="2026-02-10T10:00:00Z",
            url="https://coindesk.com/btc-etf",
            classifier="test",
            ingested_at_utc="2026-02-11T00:00:00Z",
        )
        repo.link_article_source(conn, "na_abc", "src_gdelt_abc")
        repo.upsert_price_movement(
            conn,
            {
                "movement_id": "pm_BTC_20260210T235959Z",
                "asset_id": "BTC",
                "window_start_utc": "2026-02-09T23:59:59Z",
                "window_end_utc": "2026-02-10T23:59:59Z",
                "start_price": 90000.0,
                "end_price": 95400.0,
                "return_pct": 6.0,
                "direction": "up",
                "threshold_pct": 5.0,
                "detection_rule": "daily_close_to_close_abs_return_v1",
                "detected_at_utc": "2026-02-11T00:00:00Z",
            },
        )
        repo.upsert_article_movement_link(
            conn,
            article_id="na_abc",
            movement_id="pm_BTC_20260210T235959Z",
            lag_hours=13.9997,
            in_window=1,
            category_match=1,
            link_rule="strict_utc_lookback_24h_v1",
        )

        # ALFRED vintage test: two vintages for the same (series_id, observation_date) must both persist
        for rt_start, rt_end, val in [("2026-02-10", "2026-03-09", 3.1), ("2026-03-10", "9999-12-31", 3.2)]:
            mid = f"mo_CPIAUCSL_20260101_{rt_start.replace('-', '')}"
            repo.upsert_macro_observation(
                conn,
                {
                    "macro_id": mid,
                    "series_id": "CPIAUCSL",
                    "name": "US CPI",
                    "observation_date": "2026-01-01",
                    "realtime_start": rt_start,
                    "realtime_end": rt_end,
                    "observed_at_utc": "2026-01-01T00:00:00Z",
                    "released_at_utc": f"{rt_start}T00:00:00Z",
                    "release_estimated": 0,
                    "value": val,
                    "unit": "index",
                    "source_id": "src_fred",
                    "ingested_at_utc": "2026-03-11T00:00:00Z",
                },
            )
        repo.upsert_macro_movement_link(
            conn,
            macro_id="mo_CPIAUCSL_20260101_20260210",
            movement_id="pm_BTC_20260210T235959Z",
            lag_hours=23.9997,
            link_rule="strict_utc_macro_lookback_72h_v1",
        )

        g1_path = tmp_path / "kg1.json"
        g2_path = tmp_path / "kg2.json"
        summary1 = build_and_save_graph(conn, g1_path)
        summary2 = build_and_save_graph(conn, g2_path)

        assert g1_path.read_bytes() == g2_path.read_bytes()
        assert summary1["nodes_by_label"] == {
            "Asset": 1,
            "MacroObservation": 2,
            "NewsArticle": 1,
            "PriceMovement": 1,
            "Source": 2,
        }
        # Strictly 1 OF_ASSET (PriceMovement -> Asset only; NO MacroObservation -> Asset!)
        assert summary2["edges_by_type"] == {"ASSOCIATED_WITH": 2, "CITED_IN": 3, "OF_ASSET": 1}

    g = load_graph_json(g1_path)
    assert g.nodes["article:na_abc"]["categories"] == ["crypto_regulation", "etfs_institutional"]
    assert g.nodes["macro:mo_CPIAUCSL_20260101_20260210"]["realtime_start"] == "2026-02-10"
    assert g.nodes["macro:mo_CPIAUCSL_20260101_20260310"]["realtime_end"] == "9999-12-31"
    for u, _v, d in g.edges(data=True):
        if d.get("type") == "OF_ASSET":
            assert g.nodes[u]["label"] == "PriceMovement"

    export_dir = tmp_path / "neo4j_export"
    manifest = export_neo4j(export_dir, graph_path=g1_path)
    assert manifest["files"]["nodes_NewsArticle.csv"] == 1
    assert manifest["files"]["nodes_MacroObservation.csv"] == 2
    assert manifest["files"]["rels_OF_ASSET.csv"] == 1
    assert manifest["files"]["rels_ASSOCIATED_WITH.csv"] == 2

    with (export_dir / "nodes_NewsArticle.csv").open("r", encoding="utf-8") as fh:
        art_rows = list(csv.DictReader(fh))
    assert art_rows[0]["id:ID"] == "article:na_abc"
    assert art_rows[0]["categories:string[]"] == "crypto_regulation;etfs_institutional"
    assert art_rows[0][":LABEL"] == "NewsArticle"

    with (export_dir / "nodes_MacroObservation.csv").open("r", encoding="utf-8") as fh:
        mac_rows = list(csv.DictReader(fh))
    assert len(mac_rows) == 2
    assert {r["realtime_start"] for r in mac_rows} == {"2026-02-10", "2026-03-10"}

    cypher = (export_dir / "import.cypher").read_text(encoding="utf-8")
    assert "CREATE CONSTRAINT news_article_id" in cypher
    assert "CREATE CONSTRAINT macro_observation_id" in cypher
    assert "nodes_NewsArticle.csv" in cypher
    assert "nodes_MacroObservation.csv" in cypher
