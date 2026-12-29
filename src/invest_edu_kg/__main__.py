"""CLI entry point for invest-edu-kg (ingestion, graph build, Neo4j export, web server)."""

from __future__ import annotations

import argparse
import json
import os
import sys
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

    p_fair = sub.add_parser(
        "export-fair",
        help="FAIR export of kg.json (read-only) to JSON-LD 1.1, RDF Turtle and DCAT metadata",
    )
    p_fair.add_argument("--kg-path", default=None, help="Input kg.json (default: settings graph path, data/graph/kg.json)")
    p_fair.add_argument(
        "--output-dir", default=None, help="Output directory (default: <data dir>/exports/fair/)"
    )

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

    p_bf = sub.add_parser(
        "backfill-3y",
        help="Phase 7: local 3-year batched, checkpointed backfill (Yahoo XAU/BTC, FRED, GDELT, RSS, KG v1.2)",
    )
    p_bf.add_argument("--start-date", default="2023-11-10", help="Backfill start date YYYY-MM-DD")
    p_bf.add_argument("--end-date", default=None, help="Backfill end date YYYY-MM-DD (default: today UTC)")
    p_bf.add_argument("--slice-days", type=int, default=30, help="GDELT batch slice size in days")
    p_bf.add_argument("--gdelt-delay", type=float, default=16.0, help="Seconds between GDELT requests")
    p_bf.add_argument("--gdelt-429-cooldown", type=float, default=65.0, help="Cooldown seconds on HTTP 429 before retry")
    p_bf.add_argument("--max-batches", type=int, default=None, help="Maximum GDELT batches to attempt in this run")
    p_bf.add_argument("--max-consecutive-429", type=int, default=4, help="Circuit breaker threshold for consecutive HTTP 429s")
    p_bf.add_argument("--gdelt-only", action="store_true", help="Run only GDELT backfill batches (skip Yahoo/FRED/RSS)")
    p_bf.add_argument("--no-rebuild-graph", action="store_true", help="Skip movement/linking/KG/Neo4j rebuild after batches")
    p_bf.add_argument("--no-rss", action="store_true", help="Skip RSS feed ingestion")
    p_bf.add_argument("--no-export-neo4j", action="store_true", help="Skip Neo4j CSV export")

    p_adv = sub.add_parser(
        "advice-precompute",
        help="Compute the daily point-in-time advice history and track record into data/cache/advice (read-only on the database)",
    )
    p_adv.add_argument("--force", action="store_true", help="Recompute even if the cache is up to date")
    p_adv.add_argument("--max-new", type=int, default=None, help="Stop after this many newly computed closes (checkpointed; rerun to resume)")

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

    if args.command == "export-fair":
        from invest_edu_kg.graph.fair_export import export_fair

        kg_path = Path(args.kg_path).resolve() if args.kg_path else settings.graph_path
        out_dir = Path(args.output_dir).resolve() if args.output_dir else settings.data_dir / "exports" / "fair"
        if not kg_path.is_file():
            print(json.dumps({"error": "kg_not_found", "kg_path": str(kg_path)}, indent=2))
            return 2
        print(json.dumps(export_fair(kg_path, out_dir), indent=2))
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

    if args.command == "backfill-3y":
        from invest_edu_kg.backfill import DEFAULT_BACKFILL_START, run_backfill_3y

        start_d = _parse_date(args.start_date) or DEFAULT_BACKFILL_START
        end_d = _parse_date(args.end_date)
        result = run_backfill_3y(
            settings,
            start_date=start_d,
            end_date=end_d,
            slice_days=int(args.slice_days),
            min_delay_sec=float(args.gdelt_delay),
            rate_limit_cooldown_sec=float(args.gdelt_429_cooldown),
            max_batches=args.max_batches,
            max_consecutive_rate_limits=int(args.max_consecutive_429),
            gdelt_only=bool(args.gdelt_only),
            include_rss=not args.no_rss,
            rebuild_graph=not args.no_rebuild_graph,
            export_neo4j_files=not args.no_export_neo4j,
        )
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "advice-precompute":
        from invest_edu_kg.services import advice

        result = advice.precompute(
            settings,
            force=bool(args.force),
            max_new=args.max_new,
            progress=lambda a, d, n: print(f"{a}: {d}/{n}", file=sys.stderr),
        )
        if result.get("status") == "ready":
            result["track_record"] = {
                a: advice.track_record(settings, a).get("verdict") for a in advice.ADVICE_ASSETS
            }
        print(json.dumps(result, indent=2))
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
