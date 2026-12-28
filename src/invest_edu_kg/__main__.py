"""CLI entry point for invest-edu-kg (ingestion, graph build, Neo4j export, web server)."""

from __future__ import annotations

import argparse
import json
import os
from datetime import date
from pathlib import Path

from invest_edu_kg.config import load_macro_series, load_settings
from invest_edu_kg.graph.build import build_and_save_graph
from invest_edu_kg.graph.neo4j_export import export_neo4j
from invest_edu_kg.ingestion.base import CachedHttpClient
from invest_edu_kg.ingestion.coingecko import fetch_btc_spot_price
from invest_edu_kg.ingestion.pipeline import run_pipeline
from invest_edu_kg.storage.db import init_db, session


def _parse_date(val: str | None) -> date | None:
    if not val:
        return None
    return date.fromisoformat(val.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="invest_edu_kg")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ing = sub.add_parser("ingest", help="Run full or single-source ingestion pipeline")
    p_ing.add_argument(
        "--source",
        default="all",
        choices=["all", "coingecko", "yahoo_gold", "yahoo_finance_gc_f", "gdelt", "fred", "rss"],
    )
    p_ing.add_argument("--from", dest="from_date", default=None, help="YYYY-MM-DD")
    p_ing.add_argument("--to", dest="to_date", default=None, help="YYYY-MM-DD")
    p_ing.add_argument("--rebuild-movements", action="store_true")
    p_ing.add_argument("--export-neo4j", action="store_true")

    p_rss = sub.add_parser(
        "ingest-rss",
        help="Phase 4: ingest the official RSS 2.0 feeds in config/rss_feeds.yaml, then relink and rebuild kg.json",
    )
    p_rss.add_argument("--export-neo4j", action="store_true")

    sub.add_parser("build-graph", help="Rebuild data/graph/kg.json deterministically from SQLite")

    p_exp = sub.add_parser("export-neo4j", help="Export CSVs + import.cypher + manifest.json for Neo4j")
    p_exp.add_argument("--out", dest="out_dir", default=None, help="Optional export directory override")

    sub.add_parser("spot-btc", help="Fetch live BTC/USD spot price from CoinGecko")

    p_srv = sub.add_parser("serve", help="Run FastAPI REST API + 4-tab Web UI locally")
    p_srv.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    sub.add_parser("freshness", help="Report data and knowledge graph freshness (read-only)")
    p_ref = sub.add_parser(
        "refresh-incremental",
        help="Fetch only the missing delta per source, relink, rebuild kg.json and export Neo4j",
    )
    p_ref.add_argument("--no-export-neo4j", action="store_true")

    p_wf = sub.add_parser(
        "walk-forward",
        help="Phase 6A: expanding-window weekly walk-forward lab evaluation (read-only, educational)",
    )
    p_wf.add_argument("--asset", default="ALL", choices=["XAU", "BTC", "ALL"])

    p_srv.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))

    args = parser.parse_args(argv)
    settings = load_settings()

    if args.command in ("ingest", "ingest-rss"):
        source = "rss" if args.command == "ingest-rss" else args.source
        if source == "yahoo_gold":
            source = "yahoo_finance_gc_f"
        result = run_pipeline(
            settings,
            source=source,
            from_date=_parse_date(getattr(args, "from_date", None)),
            to_date=_parse_date(getattr(args, "to_date", None)),
            rebuild_movements=bool(getattr(args, "rebuild_movements", False)),
            run_export=args.export_neo4j,
        )
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "build-graph":
        init_db(settings.sqlite_path)
        macro_cfg = load_macro_series(settings.config_dir)
        with session(settings.sqlite_path) as conn:
            result = build_and_save_graph(conn, settings.graph_path, macro_config=macro_cfg)
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "export-neo4j":
        out_dir = Path(args.out_dir).resolve() if args.out_dir else settings.neo4j_export_dir
        manifest = export_neo4j(out_dir, graph_path=settings.graph_path)
        print(json.dumps(manifest, indent=2))
        return 0

    if args.command == "spot-btc":
        with CachedHttpClient() as client:
            spot = fetch_btc_spot_price(
                client, settings.cache_dir, api_key=settings.coingecko_demo_api_key
            )
        print(json.dumps(spot, indent=2))
        return 0

    if args.command == "freshness":
        from invest_edu_kg.refresh import get_data_freshness

        print(json.dumps(get_data_freshness(settings), indent=2))
        return 0

    if args.command == "refresh-incremental":
        from invest_edu_kg.refresh import refresh_incremental

        result = refresh_incremental(settings, export_neo4j_files=not args.no_export_neo4j)
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "walk-forward":
        from invest_edu_kg.walk_forward import run_walk_forward

        print(json.dumps(run_walk_forward(settings, asset=args.asset), indent=2))
        return 0

    if args.command == "serve":
        import uvicorn

        from invest_edu_kg.api.app import create_app

        app = create_app(settings)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
