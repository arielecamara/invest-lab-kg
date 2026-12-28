"""Deterministic GraphRAG ('Why Did It Move?') explainer + optional .env LLM synthesis hook."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from invest_edu_kg.compliance import (
    EDUCATIONAL_DISCLAIMER,
    FRED_ATTRIBUTION_TEXT,
    FRED_TERMS_URL,
)
from invest_edu_kg.config import Settings
from invest_edu_kg.services.news_relevance import rank_articles, relevance_fields
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository
from invest_edu_kg.timeutil import hours_between

ARTICLE_ID_RE = re.compile(r"\bna_[0-9a-fA-F]{6,}\b")
MACRO_ID_RE = re.compile(r"\bmo_[A-Za-z0-9_]+\b")


class GraphRAGExplainer:
    """Retrieves KG neighborhood for a PriceMovement and builds a grounded explanation."""

    def __init__(
        self,
        market_repo: ReadOnlyMarketRepository,
        settings: Settings,
        categories_config: dict[str, Any] | None = None,
    ) -> None:
        self.market_repo = market_repo
        self.settings = settings
        self.categories_config = categories_config or {}

    def _category_label(self, key: str) -> str:
        cats = self.categories_config.get("categories") or {}
        spec = cats.get(key) or {}
        return str(spec.get("label") or key.replace("_", " ").title())

    def explain(
        self,
        *,
        movement_id: str | None = None,
        asset_id: str | None = None,
        at_utc: str | None = None,
        max_events: int = 8,
        lookback_hours: float = 24.0,
    ) -> dict[str, Any]:
        mv: dict[str, Any] | None = None
        if movement_id:
            mv = self.market_repo.get_movement(movement_id)
        elif asset_id and at_utc:
            mv = self.market_repo.resolve_movement_at(asset_id, at_utc)

        if mv is None:
            return {
                "status": "movement_not_found",
                "mode": "deterministic",
                "llm_synthesis_available": False,
                "movement": None,
                "explanation": "No matching price movement was found for the requested selection.",
                "events": [],
                "macro_context": [],
                "graph": {"nodes": [], "edges": []},
                "anti_leakage": {
                    "lookback_hours": lookback_hours,
                    "rule": "strict_utc_no_future_leakage",
                    "filtered_future_articles": 0,
                    "filtered_future_macros": 0,
                },
                "notice": "Select an available movement day from the dropdown to inspect its Knowledge Graph neighborhood.",
                "disclaimer": EDUCATIONAL_DISCLAIMER,
                "fred_attribution": {"text": FRED_ATTRIBUTION_TEXT, "url": FRED_TERMS_URL},
            }

        win_start = mv["window_start_utc"]
        win_end = mv["window_end_utc"]

        raw_articles, filtered_future_articles = self.market_repo.get_movement_linked_articles(
            mv["movement_id"]
        )
        raw_macros, filtered_future_macros = self.market_repo.get_movement_linked_macros(
            mv["movement_id"]
        )

        # Enforce strict lookback window [window_start - lookback_hours, window_end]
        filtered_articles: list[dict[str, Any]] = []
        for art in raw_articles:
            pre_win_h = hours_between(art["published_at_utc"], win_start)
            if pre_win_h <= lookback_hours + 1e-6:
                filtered_articles.append(art)

        # Base deterministic order: in_window DESC, category_match DESC, lag_hours ASC, article_id ASC
        filtered_articles.sort(
            key=lambda a: (
                0 if a["in_window"] else 1,
                0 if a["category_match"] else 1,
                a["lag_hours"],
                a["article_id"],
            )
        )
        # Asset-relevance ranking first (Tier A direct asset > Tier B global macro > Tier C regional),
        # keeping the base order as the final tie-breaker (stable sort).
        filtered_articles = rank_articles(filtered_articles, str(mv["asset_id"]))
        top_articles = filtered_articles[:max_events]

        events_out: list[dict[str, Any]] = []
        for rank, art in enumerate(top_articles, start=1):
            events_out.append(
                {
                    "rank": rank,
                    "event_id": art["article_id"],
                    "article_id": art["article_id"],
                    "title": art["title"],
                    "category": art["primary_category"],
                    "category_label": self._category_label(art["primary_category"]),
                    "categories": art["categories"],
                    "category_labels": [self._category_label(c) for c in art["categories"]],
                    "published_at_utc": art["published_at_utc"],
                    "lag_hours": round(art["lag_hours"], 2),
                    "in_window": art["in_window"],
                    "category_match": art["category_match"],
                    "trust_tier": art["trust_tier"],
                    "publisher": art["publisher"],
                    "url": art["url"],
                    "relation": "ASSOCIATED_WITH",
                    "citations": art["citations"],
                    **relevance_fields(art),
                }
            )

        macros_out = raw_macros[:6]

        direction_verb = "rose" if mv["direction"] == "up" else "fell"
        abs_ret = abs(mv["return_pct"])
        start_day = win_start[:10]
        end_day = win_end[:10]

        if not events_out and not macros_out:
            status = "no_recorded_events"
            notice = (
                "No recorded trusted-source news articles or FRED macro releases were linked "
                f"within the {int(lookback_hours)}h anti-leakage window. This does not mean nothing "
                "happened; our local snapshot may not cover every market catalyst."
            )
            explanation = (
                f"Between {start_day} and {end_day} (UTC close), {mv['asset_name']} ({mv['asset_id']}) "
                f"{direction_verb} by {abs_ret:.2f}% (from ${mv['start_price']:,.2f} to ${mv['end_price']:,.2f}). "
                f"No trusted-source news articles or macro observations were recorded inside the strict "
                f"{int(lookback_hours)}h pre-close window."
            )
        else:
            status = "ok"
            notice = None
            parts = [
                f"Between {start_day} and {end_day} (UTC close), {mv['asset_name']} ({mv['asset_id']}) "
                f"{direction_verb} by {abs_ret:.2f}% (from ${mv['start_price']:,.2f} to ${mv['end_price']:,.2f}, "
                f"exceeding its {mv['threshold_pct']:.1f}% daily movement threshold)."
            ]
            if events_out:
                unique_cat_labels = list(dict.fromkeys(e["category_label"] for e in events_out))
                cat_str = ", ".join(unique_cat_labels[:3])
                parts.append(
                    f"{len(events_out)} trusted-source news article(s) were recorded in or within "
                    f"{int(lookback_hours)} hours before this window, covering {cat_str}."
                )
            else:
                parts.append(
                    f"No trusted-source news articles were recorded within the {int(lookback_hours)}h lookback window."
                )
            if macros_out:
                macro_names = list(dict.fromkeys(m["series_id"] for m in macros_out))
                parts.append(
                    f"{len(macros_out)} ALFRED-vintaged macro release(s) ({', '.join(macro_names)}) "
                    "were also released at or before the movement close."
                )
            parts.append(
                "All links reflect strict UTC timing and contextual association only—never proven causation."
            )
            explanation = " ".join(parts)

        graph_payload = self._build_kg_neighborhood(mv, events_out, macros_out)

        result: dict[str, Any] = {
            "status": status,
            "mode": "deterministic",
            "llm_synthesis_available": bool(
                self.settings.llm_synthesis_enabled
                and self.settings.llm_provider
                and self.settings.llm_model
                and self.settings.llm_api_key
            ),
            "movement": mv,
            "explanation": explanation,
            "events": events_out,
            "macro_context": macros_out,
            "graph": graph_payload,
            "anti_leakage": {
                "lookback_hours": lookback_hours,
                "window_start_utc": win_start,
                "window_end_utc": win_end,
                "cutoff_utc": win_end,
                "rule": "published_at_utc <= window_end_utc AND released_at_utc <= window_end_utc",
                "filtered_future_articles": filtered_future_articles,
                "filtered_future_macros": filtered_future_macros,
            },
            "notice": notice,
            "disclaimer": EDUCATIONAL_DISCLAIMER,
            "fred_attribution": {"text": FRED_ATTRIBUTION_TEXT, "url": FRED_TERMS_URL},
        }

        if (
            status == "ok"
            and self.settings.llm_synthesis_enabled
            and self.settings.llm_provider
            and self.settings.llm_model
            and self.settings.llm_api_key
        ):
            synthesized = self._try_llm_synthesis(result)
            if synthesized:
                result["explanation"] = synthesized
                result["mode"] = "llm_synthesis"

        return result

    def _build_kg_neighborhood(
        self,
        mv: dict[str, Any],
        events: list[dict[str, Any]],
        macros: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Build visual KG neighborhood adhering strictly to Decision 6 (no MacroObservation -> Asset edge)."""
        asset_node_id = f"asset:{mv['asset_id']}"
        mv_node_id = f"movement:{mv['movement_id']}"

        nodes: list[dict[str, Any]] = [
            {
                "id": asset_node_id,
                "label": "Asset",
                "title": f"{mv['asset_name']} ({mv['asset_id']})",
                "asset_id": mv["asset_id"],
            },
            {
                "id": mv_node_id,
                "label": "PriceMovement",
                "title": f"{mv['window_end_utc'][:10]} ({mv['return_pct']:+.2f}%)",
                "direction": mv["direction"],
                "return_pct": mv["return_pct"],
                "window_end_utc": mv["window_end_utc"],
            },
        ]
        edges: list[dict[str, Any]] = [
            {
                "source": mv_node_id,
                "target": asset_node_id,
                "type": "OF_ASSET",
            }
        ]

        for ev in events:
            art_node_id = f"article:{ev['article_id']}"
            nodes.append(
                {
                    "id": art_node_id,
                    "label": "NewsArticle",
                    "title": ev["title"],
                    "categories": ev["categories"],
                    "category_labels": ev["category_labels"],
                    "trust_tier": ev["trust_tier"],
                    "publisher": ev["publisher"],
                    "url": ev["url"],
                    "published_at_utc": ev["published_at_utc"],
                    "in_window": ev["in_window"],
                    "lag_hours": ev["lag_hours"],
                }
            )
            edges.append(
                {
                    "source": art_node_id,
                    "target": mv_node_id,
                    "type": "ASSOCIATED_WITH",
                    "lag_hours": ev["lag_hours"],
                    "in_window": ev["in_window"],
                }
            )

        for mac in macros:
            mac_node_id = f"macro:{mac['macro_id']}"
            nodes.append(
                {
                    "id": mac_node_id,
                    "label": "MacroObservation",
                    "title": f"{mac['series_id']}: {mac['value']} {mac['unit']}".strip(),
                    "series_id": mac["series_id"],
                    "name": mac["name"],
                    "observation_date": mac["observation_date"],
                    "realtime_start": mac["realtime_start"],
                    "realtime_end": mac["realtime_end"],
                    "released_at_utc": mac["released_at_utc"],
                    "url": mac["citation"]["url"],
                }
            )
            # Decision 6: MacroObservation connects ONLY to PriceMovement (NEVER to Asset)
            edges.append(
                {
                    "source": mac_node_id,
                    "target": mv_node_id,
                    "type": "ASSOCIATED_WITH",
                    "lag_hours": mac["lag_hours"],
                }
            )

        return {"nodes": nodes, "edges": edges}

    def _validate_citations(
        self,
        text: str,
        valid_article_ids: set[str],
        valid_macro_ids: set[str],
    ) -> bool:
        """Ensure cited IDs belong to the retrieved set and at least one retrieved ID is cited."""
        cited_articles = set(ARTICLE_ID_RE.findall(text))
        cited_macros = set(MACRO_ID_RE.findall(text))
        if not cited_articles.issubset(valid_article_ids):
            return False
        if not cited_macros.issubset(valid_macro_ids):
            return False
        # When retrieved evidence exists, the LLM text must cite at least one retrieved ID;
        # zero-citation outputs are rejected so the deterministic explanation is kept.
        if (valid_article_ids or valid_macro_ids) and not (cited_articles or cited_macros):
            return False
        return True

    def _try_llm_synthesis(self, deterministic_payload: dict[str, Any]) -> str | None:
        """Optional .env-configured OpenAI-compatible LLM rewrite with strict citation check."""
        base_url = (self.settings.llm_api_base or "https://api.openai.com/v1").rstrip("/")
        evidence = {
            "movement": deterministic_payload["movement"],
            "events": [
                {
                    "article_id": e["article_id"],
                    "title": e["title"],
                    "categories": e["categories"],
                    "publisher": e["publisher"],
                    "published_at_utc": e["published_at_utc"],
                    "lag_hours": e["lag_hours"],
                }
                for e in deterministic_payload["events"]
            ],
            "macro_context": [
                {
                    "macro_id": m["macro_id"],
                    "series_id": m["series_id"],
                    "name": m["name"],
                    "value": m["value"],
                    "unit": m["unit"],
                    "realtime_start": m["realtime_start"],
                    "realtime_end": m["realtime_end"],
                }
                for m in deterministic_payload["macro_context"]
            ],
        }
        prompt = (
            "Rewrite the retrieved market evidence below into 3-4 plain-English educational sentences. "
            "Rules: strictly factual, no investment advice, no predictions, describe links as timing/context "
            "not proven cause, and only cite article_id or macro_id values present in the JSON.\n\n"
            + json.dumps(evidence)
        )
        try:
            resp = httpx.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.settings.llm_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.settings.llm_model,
                    "temperature": 0.0,
                    "messages": [
                        {
                            "role": "system",
                            "content": "You are an educational financial literacy explainer.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                },
                timeout=12.0,
            )
            resp.raise_for_status()
            data = resp.json()
            text = (
                (data.get("choices") or [{}])[0]
                .get("message", {})
                .get("content", "")
                .strip()
            )
            if not text:
                return None
            valid_articles = {e["article_id"] for e in deterministic_payload["events"]}
            valid_macros = {m["macro_id"] for m in deterministic_payload["macro_context"]}
            if not self._validate_citations(text, valid_articles, valid_macros):
                return None
            return text
        except Exception:
            return None
