"""Phase 5B shared helpers: narrative buildup enrichment, day context and temporal subgraph.

All reads go through the read-only market repository (SQLite URI mode=ro). Nothing here
writes to invest_edu.db or kg.json, and nothing calls an external API.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from invest_edu_kg.config import Settings, load_event_categories
from invest_edu_kg.narrative_buildup import (
    WINDOW_BUILDUP,
    WINDOW_IMMEDIATE,
    WINDOW_MACRO,
    get_narrative_buildup,
)
from invest_edu_kg.services.invest_lab import (
    ASSET_NAMES,
    SUPPORTED_ASSETS,
    SUPPORTED_MACRO_SERIES,
    InvestLabService,
    end_of_day_utc,
    is_valid_date,
    safe_http_url,
)
from invest_edu_kg.services.news_relevance import annotate_article, rank_articles
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository, readonly_session

BUILDUP_NOTICE = (
    "Narrative buildup describes news volume in the 7 days before a movement. "
    "It shows timing only and never proves causation or predicts future prices."
)


def _categories_config(settings: Settings, categories_config: dict[str, Any] | None) -> dict[str, Any] | None:
    if categories_config is not None:
        return categories_config
    try:
        return load_event_categories(settings.config_dir)
    except Exception:
        return None


def narrative_buildup_payload(
    repo: ReadOnlyMarketRepository,
    movement_id: str,
    *,
    settings: Settings,
    categories_config: dict[str, Any] | None = None,
    cutoff_utc: str | None = None,
) -> dict[str, Any]:
    """get_narrative_buildup(...) plus additive relevance fields on each article.

    Core Phase 5A fields are preserved unchanged. Each article gains relevance_tier,
    relevance_tier_key, relevance_label, why_it_matters, impact_note and safe_url
    (the URL only when it uses http/https). cutoff_utc drops any article published after it.
    """
    try:
        payload = get_narrative_buildup(
            repo.db_path, movement_id, categories_config=_categories_config(settings, categories_config)
        )
    except (sqlite3.Error, FileNotFoundError, OSError) as exc:
        return {
            "movement_id": movement_id,
            "found": False,
            "detected": False,
            "categories": [],
            "elevated_categories": [],
            "articles": [],
            "article_count": 0,
            "summary": "Narrative buildup is not available for this movement.",
            "error": str(exc)[:200],
            "notice": BUILDUP_NOTICE,
        }
    asset_id = str(payload.get("asset_id") or "")
    articles: list[dict[str, Any]] = []
    for art in payload.get("articles") or []:
        if cutoff_utc and str(art.get("published_at_utc") or "") > cutoff_utc:
            continue
        enriched = annotate_article(art, asset_id) if asset_id in SUPPORTED_ASSETS else dict(art)
        enriched["safe_url"] = safe_http_url(art.get("url"))
        articles.append(enriched)
    out = dict(payload)
    out["articles"] = articles
    out["article_count"] = len(articles)
    out.setdefault("window", WINDOW_BUILDUP)
    out["notice"] = BUILDUP_NOTICE
    return out


def _movements_on_day(repo: ReadOnlyMarketRepository, asset_id: str, day: str) -> list[dict[str, Any]]:
    with readonly_session(repo.db_path) as conn:
        rows = conn.execute(
            """SELECT movement_id FROM price_movements
               WHERE asset_id = ? AND substr(window_end_utc, 1, 10) = ?
               ORDER BY window_end_utc ASC, movement_id ASC""",
            (asset_id, day),
        ).fetchall()
    out = []
    for r in rows:
        mv = repo.get_movement(str(r["movement_id"]))
        if mv:
            out.append(mv)
    return out


def _linked_news(repo: ReadOnlyMarketRepository, movement_ids: list[str], cutoff_utc: str) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for mid in movement_ids:
        arts, _ = repo.get_movement_linked_articles(mid)
        for a in arts:
            if str(a["published_at_utc"]) > cutoff_utc:
                continue
            item = seen.setdefault(a["article_id"], dict(a, movement_ids=[], window=WINDOW_IMMEDIATE))
            item["movement_ids"].append(mid)
    return list(seen.values())


def get_day_context(
    repo: ReadOnlyMarketRepository,
    invest_lab: InvestLabService,
    settings: Settings,
    *,
    asset_id: str,
    day: str,
    categories_config: dict[str, Any] | None = None,
    max_news: int = 12,
) -> dict[str, Any]:
    """Prices, movements, ranked news, 7-day narrative buildup and macro strictly up to day."""
    aid = (asset_id or "").strip().upper()
    if aid not in SUPPORTED_ASSETS:
        return {"status": "error", "code": "ASSET_NOT_FOUND",
                "message": f"Unsupported asset '{asset_id}'. Choose BTC or XAU."}
    if not is_valid_date(day):
        return {"status": "error", "code": "INVALID_DATE", "message": "date must be a valid YYYY-MM-DD date."}
    cutoff = end_of_day_utc(day)

    prices = invest_lab.prices_up_to(aid, day)
    movements_on_day = _movements_on_day(repo, aid, day)
    recent_movements = [
        m for m in repo.list_movements(asset_id=aid, to_utc=cutoff)
    ][:10]

    target_ids = [m["movement_id"] for m in movements_on_day]
    news_scope = "movements_on_day"
    if not target_ids:
        latest = invest_lab.movement_for(aid, day, None)
        if latest:
            target_ids = [latest["movement_id"]]
            news_scope = "latest_movement_up_to_day"
    news = rank_articles(_linked_news(repo, target_ids, cutoff), aid)
    news_out = []
    for rank, a in enumerate(news[:max_news], start=1):
        news_out.append({
            "rank": rank,
            "article_id": a["article_id"],
            "title": a["title"],
            "category": a["primary_category"],
            "categories": a["categories"],
            "published_at_utc": a["published_at_utc"],
            "publisher": a["publisher"],
            "trust_tier": a["trust_tier"],
            "url": a["url"],
            "safe_url": safe_http_url(a["url"]),
            "movement_ids": a["movement_ids"],
            "window": a["window"],
            "relevance_tier": a["relevance_tier"],
            "relevance_tier_key": a["relevance_tier_key"],
            "relevance_label": a["relevance_label"],
            "why_it_matters": a["why_it_matters"],
            "impact_note": a["impact_note"],
        })

    buildups = [
        narrative_buildup_payload(repo, m["movement_id"], settings=settings,
                                  categories_config=categories_config, cutoff_utc=cutoff)
        for m in movements_on_day
    ]

    macro = []
    for sid in SUPPORTED_MACRO_SERIES:
        series = invest_lab.macro_series(sid, as_of=day)
        obs = series.get("observations") or []
        if obs:
            last = obs[-1]
            macro.append({
                "series_id": sid,
                "name": series.get("name"),
                "unit": series.get("unit"),
                "date": last.get("date"),
                "value": last.get("value"),
                "released_at_utc": last.get("released_at_utc"),
            })

    day_change = None
    if len(prices) >= 2 and prices[-1]["date"] == day and prices[-2]["price"]:
        day_change = round((prices[-1]["price"] / prices[-2]["price"] - 1.0) * 100.0, 4)

    return {
        "status": "ok",
        "asset_id": aid,
        "asset_name": ASSET_NAMES.get(aid, aid),
        "date": day,
        "prices": prices,
        "latest_price": prices[-1] if prices else None,
        "day_change_pct": day_change,
        "movements_on_day": movements_on_day,
        "recent_movements_up_to_day": recent_movements,
        "news_scope": news_scope,
        "news_movement_ids": target_ids,
        "news": news_out,
        "narrative_buildup": buildups,
        "macro": macro,
        "anti_leakage": {
            "cutoff_utc": cutoff,
            "rule": (
                "prices and movements window_end_utc <= cutoff; news published_at_utc <= cutoff; "
                "macro observation_date and realtime_start <= date"
            ),
        },
        "notice": BUILDUP_NOTICE,
    }


def _load_graph(repo: ReadOnlyMarketRepository) -> dict[str, Any] | None:
    if not repo.graph_path or not repo.graph_path.exists():
        return None
    try:
        return json.loads(repo.graph_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def get_temporal_subgraph(
    repo: ReadOnlyMarketRepository,
    settings: Settings,
    *,
    movement_id: str,
    categories_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Mini-graph of one movement: asset, movement, 24h_immediate news, 7d_buildup news,
    72h_macro observations, cited sources, and verifiable http/https source URLs."""
    mv = repo.get_movement(movement_id)
    if not mv:
        return {"status": "error", "code": "MOVEMENT_NOT_FOUND",
                "message": f"Movement '{movement_id}' not found.", "movement_id": movement_id,
                "nodes": [], "edges": [], "source_urls": []}
    win_end = str(mv["window_end_utc"])
    asset_node = f"asset:{mv['asset_id']}"
    mv_node = f"movement:{movement_id}"

    nodes: dict[str, dict[str, Any]] = {
        asset_node: {"id": asset_node, "label": "Asset", "asset_id": mv["asset_id"],
                     "title": f"{mv['asset_name']} ({mv['asset_id']})"},
        mv_node: {"id": mv_node, "label": "PriceMovement", "movement_id": movement_id,
                  "title": f"{win_end[:10]} ({mv['return_pct']:+.2f}%)", "direction": mv["direction"],
                  "return_pct": mv["return_pct"], "window_start_utc": mv["window_start_utc"],
                  "window_end_utc": win_end},
    }
    edges: list[dict[str, Any]] = [{"source": mv_node, "target": asset_node, "type": "OF_ASSET"}]
    source_urls: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def add_url(url: Any, *, kind: str, ref_id: str, title: str | None, publisher: Any) -> None:
        safe = safe_http_url(url)
        if safe and safe not in seen_urls:
            seen_urls.add(safe)
            source_urls.append({"url": safe, "kind": kind, "ref_id": ref_id,
                                "title": title, "publisher": publisher})

    immediate, filtered_future = repo.get_movement_linked_articles(movement_id)
    immediate = rank_articles([a for a in immediate if str(a["published_at_utc"]) <= win_end], str(mv["asset_id"]))
    buildup = narrative_buildup_payload(repo, movement_id, settings=settings,
                                        categories_config=categories_config, cutoff_utc=win_end)
    macros, filtered_future_macros = repo.get_movement_linked_macros(movement_id)

    graph = _load_graph(repo)
    cited: dict[str, list[str]] = {}
    graph_nodes: dict[str, dict[str, Any]] = {}
    if graph:
        for n in graph.get("nodes") or []:
            graph_nodes[str(n.get("id"))] = n
        for e in graph.get("links") or graph.get("edges") or []:
            if e.get("type") == "CITED_IN":
                cited.setdefault(str(e.get("source")), []).append(str(e.get("target")))

    def add_sources_for(article_node: str, citations: list[dict[str, Any]]) -> None:
        for sid in cited.get(article_node, []):
            src = graph_nodes.get(sid)
            if not src:
                continue
            nodes.setdefault(sid, {"id": sid, "label": "Source", "title": src.get("title"),
                                   "publisher": src.get("publisher"), "trust_tier": src.get("trust_tier"),
                                   "url": src.get("url"), "safe_url": safe_http_url(src.get("url"))})
            edge = {"source": article_node, "target": sid, "type": "CITED_IN"}
            if edge not in edges:
                edges.append(edge)
            add_url(src.get("url"), kind="source", ref_id=sid, title=src.get("title"),
                    publisher=src.get("publisher"))
        for c in citations:
            add_url(c.get("url"), kind="citation", ref_id=article_node.split(":", 1)[-1],
                    title=None, publisher=c.get("publisher"))

    counts = {WINDOW_IMMEDIATE: 0, WINDOW_BUILDUP: 0, WINDOW_MACRO: 0}
    for a in immediate:
        nid = f"article:{a['article_id']}"
        nodes[nid] = {"id": nid, "label": "NewsArticle", "title": a["title"], "categories": a["categories"],
                      "published_at_utc": a["published_at_utc"], "publisher": a["publisher"],
                      "trust_tier": a["trust_tier"], "url": a["url"], "safe_url": safe_http_url(a["url"]),
                      "window": WINDOW_IMMEDIATE, "relevance_tier": a["relevance_tier"],
                      "relevance_label": a["relevance_label"], "why_it_matters": a["why_it_matters"]}
        edges.append({"source": nid, "target": mv_node, "type": "ASSOCIATED_WITH",
                      "window": WINDOW_IMMEDIATE, "lag_hours": a["lag_hours"], "in_window": a["in_window"]})
        counts[WINDOW_IMMEDIATE] += 1
        add_url(a["url"], kind="news_article", ref_id=a["article_id"], title=a["title"], publisher=a["publisher"])
        add_sources_for(nid, a.get("citations") or [])

    for a in buildup.get("articles") or []:
        nid = f"article:{a['article_id']}"
        if nid not in nodes:
            nodes[nid] = {"id": nid, "label": "NewsArticle", "title": a["title"], "categories": a["categories"],
                          "published_at_utc": a["published_at_utc"], "publisher": a["publisher"],
                          "trust_tier": a["trust_tier"], "url": a["url"], "safe_url": safe_http_url(a["url"]),
                          "window": WINDOW_BUILDUP, "relevance_tier": a.get("relevance_tier"),
                          "relevance_label": a.get("relevance_label"), "why_it_matters": a.get("why_it_matters")}
        edges.append({"source": nid, "target": mv_node, "type": "ASSOCIATED_WITH", "window": WINDOW_BUILDUP,
                      "lag_hours": a["lag_hours"], "buildup_category": a["buildup_category"],
                      "buildup_ratio": a["buildup_ratio"]})
        counts[WINDOW_BUILDUP] += 1
        add_url(a["url"], kind="news_article", ref_id=a["article_id"], title=a["title"], publisher=a["publisher"])
        add_sources_for(nid, [])

    for m in macros:
        nid = f"macro:{m['macro_id']}"
        nodes[nid] = {"id": nid, "label": "MacroObservation", "series_id": m["series_id"],
                      "title": f"{m['series_id']}: {m['value']} {m['unit']}".strip(),
                      "observation_date": m["observation_date"], "realtime_start": m["realtime_start"],
                      "realtime_end": m["realtime_end"], "released_at_utc": m["released_at_utc"],
                      "url": m["citation"]["url"]}
        # Decision 6: MacroObservation connects only to PriceMovement, never to Asset.
        edges.append({"source": nid, "target": mv_node, "type": "ASSOCIATED_WITH",
                      "window": WINDOW_MACRO, "lag_hours": m["lag_hours"]})
        counts[WINDOW_MACRO] += 1
        add_url(m["citation"]["url"], kind="macro_series", ref_id=m["macro_id"],
                title=m["name"], publisher=m["citation"]["publisher"])

    return {
        "status": "ok",
        "movement_id": movement_id,
        "movement": mv,
        "nodes": list(nodes.values()),
        "edges": edges,
        "edge_counts_by_window": counts,
        "source_urls": source_urls,
        "narrative_buildup": {k: buildup.get(k) for k in
                              ("detected", "buildup_window", "baseline_window", "elevated_categories",
                               "article_count", "summary")},
        "graph_source": "kg.json+sqlite" if graph else "sqlite",
        "anti_leakage": {
            "cutoff_utc": win_end,
            "rule": "published_at_utc <= window_end_utc AND released_at_utc <= window_end_utc",
            "filtered_future_articles": filtered_future,
            "filtered_future_macros": filtered_future_macros,
        },
        "notice": BUILDUP_NOTICE,
    }
