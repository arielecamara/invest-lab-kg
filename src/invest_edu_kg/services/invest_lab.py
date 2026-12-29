"""Invest Lab Stage 2 services: grounded Ask answers, news scenario cards, and macro series.

All market reads go through the strict read-only repository (mode=ro, query_only=ON).
Every retrieval is cut off at the replay day (as_of_date) so no future price, movement,
news article, or ALFRED vintage can leak into an answer.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

from invest_edu_kg.config import Settings, load_macro_series
from invest_edu_kg.services.direct_answer import (
    DirectionReader,
    build_details,
    build_sources,
    classify_probabilities,
    decision_asset,
    decision_summary,
    information_summary,
    is_decision_question,
    is_single_sentence,
    remove_disclaimers,
)
from invest_edu_kg.services.news_relevance import (
    TIER_ORDER,
    clean_llm_note,
    rank_articles,
    relevance_fields,
)
from invest_edu_kg.storage.readonly import ReadOnlyMarketRepository, readonly_session

SUPPORTED_ASSETS = ("BTC", "XAU")
SUPPORTED_MACRO_SERIES = ("CPIAUCSL", "DFF", "DTWEXBGS")
ASSET_NAMES = {"BTC": "Bitcoin", "XAU": "Gold"}

ARTICLE_ID_RE = re.compile(r"\bna_[0-9a-fA-F]{6,}\b")
ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CODE_FENCE = chr(96) * 3

BOILERPLATE_OPENERS = (
    "this app is educational",
    "this is educational",
    "disclaimer",
    "please note",
    "note:",
    "as an ai",
    "i cannot",
    "i can't",
    "this application",
    "educational simulation",
)

ASK_NOTICE = (
    "Educational context only, not personalized investment advice. Timing between news, macro "
    "releases, and prices shows context, not proven cause. Historical frequencies are not guarantees."
)
SCENARIO_NOTICE = (
    "Scenarios are educational possibilities grounded in stored news published before the end of the "
    "selected day. They are not forecasts, and timing does not prove cause."
)


def is_valid_date(value: str | None) -> bool:
    if not value or not DATE_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def end_of_day_utc(day: str) -> str:
    return f"{day}T23:59:59Z"


def safe_http_url(url: Any) -> str | None:
    """Return the URL only if it uses the http or https scheme."""
    if not isinstance(url, str):
        return None
    text = url.strip()
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return text
    return None


def starts_with_boilerplate(text: str) -> bool:
    head = re.sub(r"^[\W_]+", "", text or "").lower()
    return any(head.startswith(p) for p in BOILERPLATE_OPENERS)


def _parse_llm_json(text: str) -> dict[str, Any] | None:
    """Parse the structured LLM answer, allowing an optional Markdown code fence."""
    body = text.strip()
    if body.startswith(CODE_FENCE) and body.endswith(CODE_FENCE) and len(body) >= 2 * len(CODE_FENCE):
        body = body[len(CODE_FENCE):-len(CODE_FENCE)].strip()
        if body.lower().startswith("json"):
            body = body[4:].strip()
    if not body.startswith("{"):
        return None
    try:
        value = json.loads(body)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    details = value.get("details")
    if not isinstance(details, str) or not details.strip():
        summary = value.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            return None
        details = summary
    result = dict(value)
    result["details"] = details.strip()
    return result


def _parse_utc(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _fmt_utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _pct(v: float) -> str:
    return f"{v:+.2f}%"


def clean_title(title: str) -> str:
    """Tidy tokenizer spacing in stored headlines (e.g. 'Gold , silver' -> 'Gold, silver')."""
    text = " ".join((title or "").split())
    text = re.sub(r"\s+([,.;:!?%)])", r"\1", text)
    text = re.sub(r"([(\$])\s+", r"\1", text)
    text = re.sub(r"(\d),\s+(?=\d{3}\b)", r"\1,", text)
    text = re.sub(r"\b([A-Z])\.\s+(?=[A-Z]\.)", r"\1.", text)
    return text


def _usd(v: float) -> str:
    return "$" + format(v, ",.2f")


class InvestLabService:
    """Grounded, anti-leakage Invest Lab endpoints with optional LLM synthesis."""

    def __init__(
        self,
        market_repo: ReadOnlyMarketRepository,
        settings: Settings,
        categories_config: dict[str, Any] | None = None,
    ) -> None:
        self.repo = market_repo
        self.settings = settings
        self.categories_config = categories_config or {}
        self.direction_reader = DirectionReader(settings, market_repo.db_path)
        try:
            self.macro_config = load_macro_series(settings.config_dir)
        except Exception:
            self.macro_config = {}

    def category_label(self, key: str) -> str:
        spec = (self.categories_config.get("categories") or {}).get(key) or {}
        return str(spec.get("label") or key.replace("_", " ").title())

    def relevant_categories(self, asset_id: str) -> set[str]:
        out: set[str] = set()
        for key, spec in (self.categories_config.get("categories") or {}).items():
            if asset_id in (spec.get("relevant_assets") or []):
                out.add(key)
        return out

    def llm_available(self) -> bool:
        s = self.settings
        return bool(s.llm_synthesis_enabled and s.llm_model and s.llm_api_key)

    def _articles_query(
        self,
        conn: Any,
        *,
        start_utc: str | None,
        end_utc: str,
        movement_id: str | None = None,
        categories: set[str] | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = ["na.published_at_utc <= ?"]
        params: list[Any] = [end_utc]
        if start_utc:
            clauses.append("na.published_at_utc >= ?")
            params.append(start_utc)
        if movement_id:
            clauses.append(
                "na.article_id IN (SELECT article_id FROM article_movement_links WHERE movement_id = ?)"
            )
            params.append(movement_id)
        sql = f"""
            SELECT na.article_id, na.title, na.primary_category, na.published_at_utc, na.url,
                   (SELECT s.publisher FROM article_sources ars
                      JOIN sources s ON s.source_id = ars.source_id
                     WHERE ars.article_id = na.article_id ORDER BY s.source_id LIMIT 1) AS publisher,
                   (SELECT s.trust_tier FROM article_sources ars
                      JOIN sources s ON s.source_id = ars.source_id
                     WHERE ars.article_id = na.article_id ORDER BY s.source_id LIMIT 1) AS trust_tier
            FROM news_articles na
            WHERE {' AND '.join(clauses)}
            ORDER BY na.published_at_utc DESC, na.article_id ASC
            LIMIT ?
        """
        rows = conn.execute(sql, [*params, limit]).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            art_id = str(r["article_id"])
            cats = [
                str(c["category"])
                for c in conn.execute(
                    "SELECT category FROM article_categories WHERE article_id = ? ORDER BY category",
                    (art_id,),
                ).fetchall()
            ] or [str(r["primary_category"])]
            if categories is not None and not (set(cats) & categories):
                continue
            out.append(
                {
                    "article_id": art_id,
                    "title": clean_title(str(r["title"])),
                    "primary_category": str(r["primary_category"]),
                    "categories": cats,
                    "published_at_utc": str(r["published_at_utc"]),
                    "url": str(r["url"]),
                    "publisher": r["publisher"] or None,
                    "trust_tier": int(r["trust_tier"]) if r["trust_tier"] is not None else None,
                }
            )
        return out

    def prices_up_to(self, asset_id: str, as_of: str, limit: int = 31) -> list[dict[str, Any]]:
        with readonly_session(self.repo.db_path) as conn:
            rows = conn.execute(
                """
                SELECT observed_at_utc, price FROM prices
                WHERE asset_id = ? AND granularity = '1d' AND observed_at_utc <= ?
                ORDER BY observed_at_utc DESC LIMIT ?
                """,
                (asset_id, end_of_day_utc(as_of), limit),
            ).fetchall()
        return [
            {"date": str(r["observed_at_utc"])[:10], "price": float(r["price"])} for r in reversed(rows)
        ]

    def movement_for(
        self, asset_id: str, as_of: str, movement_id: str | None
    ) -> dict[str, Any] | None:
        """Requested movement if it belongs to the asset and ended on/before as_of; otherwise the
        latest notable move of the asset ending on/before as_of (only when none was requested)."""
        cutoff = end_of_day_utc(as_of)
        with readonly_session(self.repo.db_path) as conn:
            if movement_id:
                row = conn.execute(
                    """SELECT * FROM price_movements
                       WHERE movement_id = ? AND asset_id = ? AND window_end_utc <= ?""",
                    (movement_id, asset_id, cutoff),
                ).fetchone()
            else:
                row = conn.execute(
                    """SELECT * FROM price_movements
                       WHERE asset_id = ? AND window_end_utc <= ?
                       ORDER BY window_end_utc DESC LIMIT 1""",
                    (asset_id, cutoff),
                ).fetchone()
            if row is None:
                return None
            return {
                "movement_id": str(row["movement_id"]),
                "asset_id": str(row["asset_id"]),
                "date": str(row["window_end_utc"])[:10],
                "window_start_utc": str(row["window_start_utc"]),
                "window_end_utc": str(row["window_end_utc"]),
                "return_pct": float(row["return_pct"]),
                "direction": str(row["direction"]),
                "on_as_of_day": str(row["window_end_utc"])[:10] == as_of,
            }

    def movement_history(self, asset_id: str, as_of: str) -> dict[str, Any]:
        """Historical frequency facts from notable moves and next-day closes up to as_of."""
        cutoff = end_of_day_utc(as_of)
        with readonly_session(self.repo.db_path) as conn:
            moves = conn.execute(
                """SELECT movement_id, window_end_utc, direction, return_pct FROM price_movements
                   WHERE asset_id = ? AND window_end_utc <= ? ORDER BY window_end_utc""",
                (asset_id, cutoff),
            ).fetchall()
            prices = conn.execute(
                """SELECT observed_at_utc, price FROM prices
                   WHERE asset_id = ? AND granularity = '1d' AND observed_at_utc <= ?
                   ORDER BY observed_at_utc""",
                (asset_id, cutoff),
            ).fetchall()
        dates = [str(p["observed_at_utc"])[:10] for p in prices]
        vals = [float(p["price"]) for p in prices]
        idx = {d: i for i, d in enumerate(dates)}
        stats: dict[str, dict[str, int]] = {
            "up": {"n": 0, "reversed": 0},
            "down": {"n": 0, "reversed": 0},
        }
        for m in moves:
            d = str(m["window_end_utc"])[:10]
            i = idx.get(d)
            if i is None or i + 1 >= len(vals):
                continue  # next close not yet known as of this day: never look ahead
            nxt = vals[i + 1] - vals[i]
            direction = str(m["direction"])
            stats[direction]["n"] += 1
            if (direction == "down" and nxt > 0) or (direction == "up" and nxt < 0):
                stats[direction]["reversed"] += 1
        return {
            "notable_moves": len(moves),
            "up_moves": sum(1 for m in moves if m["direction"] == "up"),
            "down_moves": sum(1 for m in moves if m["direction"] == "down"),
            "next_day": stats,
        }

    def macro_latest_as_of(self, as_of: str) -> list[dict[str, Any]]:
        out = []
        for sid in SUPPORTED_MACRO_SERIES:
            series = self.macro_series(sid, as_of=as_of)
            obs = series["observations"]
            if not obs:
                continue
            last = obs[-1]
            prev = obs[-2] if len(obs) > 1 else None
            out.append(
                {
                    "series_id": sid,
                    "name": series["name"],
                    "unit": series["unit"],
                    "date": last["date"],
                    "value": last["value"],
                    "previous_value": prev["value"] if prev else None,
                    "released_at_utc": last.get("released_at_utc"),
                    "url": f"https://fred.stlouisfed.org/series/{sid}",
                }
            )
        return out

    def macro_series(
        self,
        series_id: str,
        *,
        from_date: str | None = None,
        to_date: str | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """Latest ALFRED vintage per observation date.

        as_of given: observation_date <= as_of AND realtime_start <= as_of (no future vintage).
        as_of omitted: latest vintage per date within [from_date, to_date].
        """
        upper = [d for d in (to_date, as_of) if d]
        clauses = ["series_id = ?"]
        params: list[Any] = [series_id]
        if from_date:
            clauses.append("observation_date >= ?")
            params.append(from_date)
        if upper:
            clauses.append("observation_date <= ?")
            params.append(min(upper))
        if as_of:
            clauses.append("realtime_start <= ?")
            params.append(as_of)
        sql = f"""
            SELECT observation_date, value, released_at_utc, realtime_start, name, unit
            FROM macro_observations
            WHERE {' AND '.join(clauses)}
            ORDER BY observation_date ASC, realtime_start ASC
        """
        latest: dict[str, dict[str, Any]] = {}
        name = unit = None
        with readonly_session(self.repo.db_path) as conn:
            for r in conn.execute(sql, params).fetchall():
                d = str(r["observation_date"])[:10]
                name = name or r["name"]
                unit = unit or r["unit"]
                if r["value"] is None:
                    continue
                latest[d] = {
                    "date": d,
                    "value": float(r["value"]),
                    "released_at_utc": str(r["released_at_utc"]) if r["released_at_utc"] else None,
                }
        cfg = ((self.macro_config.get("series") or {}).get(series_id)) or {}
        return {
            "series_id": series_id,
            "name": str(cfg.get("name") or name or series_id),
            "unit": str(cfg.get("unit") or unit or ""),
            "source": "FRED/ALFRED",
            "observations": [latest[d] for d in sorted(latest)],
        }

    def _llm_chat(self, system: str, user: str, *, json_mode: bool = False) -> str | None:
        if not self.llm_available():
            return None
        base_url = (self.settings.llm_api_base or "https://openrouter.ai/api/v1").rstrip("/")
        body: dict[str, Any] = {
            "model": self.settings.llm_model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            resp = httpx.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.settings.llm_api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=20.0,
            )
            resp.raise_for_status()
            data = resp.json()
            text = ((data.get("choices") or [{}])[0].get("message", {}) or {}).get("content", "")
            text = (text or "").strip()
            return text or None
        except Exception:
            return None

    def build_ask_context(
        self,
        *,
        asset_id: str,
        as_of: str,
        movement_id: str | None,
        lookback_hours: float = 72.0,
    ) -> dict[str, Any]:
        cutoff = end_of_day_utc(as_of)
        prices = self.prices_up_to(asset_id, as_of)
        movement = self.movement_for(asset_id, as_of, movement_id)
        start = _fmt_utc(_parse_utc(cutoff) - timedelta(hours=lookback_hours))
        relevant = self.relevant_categories(asset_id) or None
        with readonly_session(self.repo.db_path) as conn:
            recent = self._articles_query(
                conn, start_utc=start, end_utc=cutoff, categories=relevant, limit=60
            )
            linked: list[dict[str, Any]] = []
            if movement:
                linked = self._articles_query(
                    conn,
                    start_utc=None,
                    end_utc=cutoff,
                    movement_id=movement["movement_id"],
                    limit=20,
                )
        seen: set[str] = set()
        news: list[dict[str, Any]] = []
        for art in linked + recent:
            if art["article_id"] in seen:
                continue
            seen.add(art["article_id"])
            news.append(art)
        # Shared asset-relevance ranking before slicing the top items.
        news = rank_articles(news, asset_id)
        return {
            "asset_id": asset_id,
            "asset_name": ASSET_NAMES.get(asset_id, asset_id),
            "as_of_date": as_of,
            "cutoff_utc": cutoff,
            "prices": prices,
            "movement": movement,
            "news": news[:12],
            "macro": self.macro_latest_as_of(as_of),
            "history": self.movement_history(asset_id, as_of),
        }

    def deterministic_answer(
        self, question: str, ctx: dict[str, Any], practice: dict[str, Any] | None
    ) -> str:
        name = ctx["asset_name"]
        as_of = ctx["as_of_date"]
        prices = ctx["prices"]
        parts: list[str] = []

        if prices:
            last = prices[-1]
            line = (
                f"On {last['date']}, the latest stored {name} ({ctx['asset_id']}) close up to {as_of} "
                f"was {_usd(last['price'])}"
            )
            if len(prices) > 1:
                prev = prices[-2]
                chg = (last["price"] / prev["price"] - 1) * 100 if prev["price"] else 0.0
                line += f", {_pct(chg)} versus the previous close on {prev['date']}"
            if len(prices) > 7:
                wk = prices[-8]
                chg7 = (last["price"] / wk["price"] - 1) * 100 if wk["price"] else 0.0
                line += f", and {_pct(chg7)} compared with the close on {wk['date']}"
            parts.append(line + ".")
        else:
            parts.append(f"No stored {name} prices are available on or before {as_of}.")

        mv = ctx["movement"]
        if mv:
            when = "that day" if mv["on_as_of_day"] else f"on {mv['date']}"
            label = "selected" if mv["on_as_of_day"] else "most recent"
            parts.append(
                f"The {label} notable {name} move {when} was {_pct(mv['return_pct'])} ({mv['direction']})."
            )

        news = ctx["news"]
        if news:
            counts: dict[str, int] = {}
            for a in news:
                counts[a["primary_category"]] = counts.get(a["primary_category"], 0) + 1
            themes = ", ".join(
                f"{self.category_label(k)} ({v})"
                for k, v in sorted(counts.items(), key=lambda x: (-x[1], x[0]))
            )
            heads = "; ".join(
                f"\"{a['title']}\" ({a['publisher'] or 'source'}, {a['published_at_utc'][:10]})"
                for a in news[:3]
            )
            parts.append(
                f"Stored news up to {as_of} near this point covers {themes}. Examples: {heads}. "
                "These headlines give timing and context; they do not prove what caused the price move."
            )
        else:
            parts.append(f"No stored trusted-source news was found in the days up to {as_of}.")

        if ctx["macro"]:
            bits = []
            for m in ctx["macro"]:
                b = f"{m['name']} ({m['series_id']}) {m['value']:g} {m['unit']} for {m['date']}"
                if m.get("previous_value") is not None:
                    b += f", previously {m['previous_value']:g}"
                bits.append(b)
            parts.append("Latest macro releases known by then: " + "; ".join(bits) + ".")

        h = ctx["history"]
        if h["notable_moves"]:
            freq = (
                f"Historical frequency (not a guarantee): up to {as_of}, {name} had {h['notable_moves']} "
                f"notable moves ({h['up_moves']} up, {h['down_moves']} down)."
            )
            direction = mv["direction"] if mv else None
            if direction and h["next_day"][direction]["n"]:
                st = h["next_day"][direction]
                freq += (
                    f" After {st['n']} earlier notable {direction} moves with a known next close, the next "
                    f"close moved the other way {st['reversed']} "
                    f"{'time' if st['reversed'] == 1 else 'times'}.")
            parts.append(freq)

        parts.append(
            "Different perspectives: a cautious investor may focus on how large the swings are and on "
            "keeping a cash buffer; a long-term investor may weigh one day's move against a multi-year "
            "horizon and diversification; an investor comfortable with higher volatility may accept bigger "
            "swings in exchange for larger possible gains or losses. Which lens fits depends on personal "
            "goals, time horizon, and risk tolerance."
        )

        if practice:
            hv = practice.get("holdings_usd")
            cv = practice.get("cash_usd")
            if hv is not None and cv is not None and (hv + cv) > 0:
                share = hv / (hv + cv) * 100
                parts.append(
                    f"In the practice portfolio, about {_usd(hv)} is in {name} and {_usd(cv)} is in "
                    f"practice cash, so roughly {share:.0f}% of this slice is invested in {name}."
                )

        if re.search(r"\b(buy|sell|hold)\b", question.lower()):
            parts.append(
                "Whether to buy, sell, or hold is a personal decision this educational tool does not make; "
                "the facts above are there to help compare the options."
            )
        return "\n\n".join(parts)

    def ask(
        self,
        *,
        question: str,
        asset_id: str,
        as_of_date: str,
        movement_id: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if is_decision_question(question):
            chosen = decision_asset(question, asset_id)
            if chosen != asset_id:
                asset_id = chosen
                movement_id = None
        ctx = self.build_ask_context(asset_id=asset_id, as_of=as_of_date, movement_id=movement_id)
        practice = None
        if context and isinstance(context.get("practice_portfolio"), dict):
            practice = context["practice_portfolio"]
        deterministic = self.deterministic_answer(question, ctx, practice)

        citations: list[dict[str, Any]] = []
        for a in ctx["news"][:6]:
            url = safe_http_url(a["url"])
            if url:
                citations.append(
                    {"title": a["title"], "url": url, "publisher": a["publisher"], **relevance_fields(a)}
                )
        for m in ctx["macro"]:
            citations.append(
                {"title": f"{m['name']} ({m['series_id']}), FRED", "url": m["url"], "publisher": "FRED"}
            )

        is_decision = is_decision_question(question)
        model = None
        decision = None
        if is_decision:
            try:
                model = self.direction_reader.get(asset_id, as_of_date)
            except Exception as exc:
                logging.getLogger(__name__).warning("Chat direction lookup failed: %s", type(exc).__name__)
            if model:
                probs = model["probabilities"]
                decision = classify_probabilities(
                    probs["logistic_l2"], probs["hist_gb_shallow"], model["margin"]
                )
            else:
                decision = "Wait"
            summary = decision_summary(ctx["asset_name"], model)
        else:
            summary = information_summary(question, ctx, practice, self.category_label)

        mode = "deterministic"
        answer = deterministic
        llm_details = None
        if self.llm_available():
            llm_ctx = {**ctx, "direct_answer": {"decision": decision, "summary": summary, "model": model}}
            synthesized = self._llm_ask(question, llm_ctx, deterministic, practice)
            if synthesized:
                mode = "llm_synthesis"
                parsed = _parse_llm_json(synthesized)
                if parsed is not None:
                    llm_details = parsed["details"]
                    answer = llm_details
                    candidate = parsed.get("summary")
                    if not is_decision and isinstance(candidate, str):
                        candidate = " ".join(candidate.split())
                        cleaned = remove_disclaimers(candidate)
                        if cleaned == candidate and is_single_sentence(candidate) and not starts_with_boilerplate(candidate):
                            summary = candidate
                else:
                    answer = synthesized
                    llm_details = synthesized

        return {
            "status": "ok",
            "mode": mode,
            "answer": answer,
            "citations": citations,
            "notice": ASK_NOTICE,
            "decision": decision,
            "summary": summary,
            "sources": build_sources(self.repo.db_path, ctx, model),
            "details": build_details(deterministic, llm_details, ctx["asset_name"], model, is_decision),
            "asset_id": asset_id,
            "model_reading": model,
            "as_of_date": as_of_date,
            "anti_leakage": {
                "cutoff_utc": ctx["cutoff_utc"],
                "rule": (
                    "prices/movements <= as_of_date; news published_at_utc <= cutoff; "
                    "macro observation_date and realtime_start <= as_of_date"
                ),
            },
        }

    def _llm_ask(
        self,
        question: str,
        ctx: dict[str, Any],
        deterministic: str,
        practice: dict[str, Any] | None,
    ) -> str | None:
        evidence = {
            "asset": ctx["asset_name"],
            "as_of_date": ctx["as_of_date"],
            "recent_closes": ctx["prices"][-10:],
            "movement": ctx["movement"],
            "news": [
                {
                    "article_id": a["article_id"],
                    "title": a["title"],
                    "category": a["primary_category"],
                    "publisher": a["publisher"],
                    "published_at_utc": a["published_at_utc"],
                    "relevance_tier": a.get("relevance_tier"),
                    "relevance_label": a.get("relevance_label"),
                    "why_it_matters": a.get("why_it_matters"),
                }
                for a in ctx["news"]
            ],
            "macro": ctx["macro"],
            "historical_frequency": ctx["history"],
            "practice_portfolio": practice,
        }
        direct = ctx.get("direct_answer") or {}
        model = direct.get("model")
        if model:
            evidence["direction_model"] = {
                "origin_date": model["origin_date"],
                "target": model["target"],
                "probabilities": model["probabilities"],
            }
        evidence["decision"] = direct.get("decision")
        evidence["reference_summary"] = direct.get("summary")
        system = (
            "You are a financial literacy tutor for beginners. Answer only from the JSON evidence provided, "
            "which contains nothing after as_of_date. Write short, clear, direct, plain English. "
            "Return only a JSON object with three keys: "
            "'decision' must copy the decision provided in the evidence exactly (Buy, Sell, or Wait, "
            "or null for informational questions); never invent or change it. "
            "'summary' must be exactly one plain sentence explaining the answer with the key number(s); "
            "when a decision is provided, use reference_summary. "
            "'details' must be 2-4 short paragraphs with the supporting evidence and temporal context, "
            "stating once that links between news, macro releases, and prices are temporal or contextual, never causal. "
            "Do not repeat educational or speculative disclaimers or caveats; the chat panel shows one disclaimer "
            "in its footer. Do not include a source list; sources with links are displayed separately."
        )
        user = (
            f"Question: {question}\n\nEvidence (nothing after {ctx['as_of_date']}):\n{json.dumps(evidence)}"
            f"\n\nReference factual summary:\n{deterministic}"
        )
        text = self._llm_chat(system, user)
        if not text or len(text) < 20 or starts_with_boilerplate(text):
            return None
        parsed = _parse_llm_json(text)
        if parsed is not None:
            # Decode JSON before validating so escaped text cannot hide unknown references.
            text_to_check = json.dumps(parsed, ensure_ascii=False)
            valid_ids = {a["article_id"] for a in ctx["news"]}
            if not set(ARTICLE_ID_RE.findall(text_to_check)).issubset(valid_ids):
                return None
            if any(d > ctx["as_of_date"] for d in ISO_DATE_RE.findall(text_to_check)):
                return None
            return json.dumps(parsed, ensure_ascii=False)
        unfenced = text.strip()
        if unfenced.startswith("{") or unfenced.startswith(CODE_FENCE):
            return None
        valid_ids = {a["article_id"] for a in ctx["news"]}
        if not set(ARTICLE_ID_RE.findall(text)).issubset(valid_ids):
            return None
        for d in ISO_DATE_RE.findall(text):
            if d > ctx["as_of_date"]:
                return None
        return text

    def scenario_articles(
        self,
        *,
        asset_id: str,
        as_of: str,
        movement_id: str | None,
        lookback_hours: float,
    ) -> tuple[list[dict[str, Any]], str, str]:
        cutoff = end_of_day_utc(as_of)
        start = _fmt_utc(_parse_utc(cutoff) - timedelta(hours=lookback_hours))
        relevant = self.relevant_categories(asset_id) or None
        with readonly_session(self.repo.db_path) as conn:
            window = self._articles_query(
                conn, start_utc=start, end_utc=cutoff, categories=relevant, limit=300
            )
            linked: list[dict[str, Any]] = []
            if movement_id:
                mv = conn.execute(
                    "SELECT asset_id, window_end_utc FROM price_movements WHERE movement_id = ?",
                    (movement_id,),
                ).fetchone()
                if mv and str(mv["asset_id"]) == asset_id and str(mv["window_end_utc"]) <= cutoff:
                    linked = self._articles_query(
                        conn, start_utc=None, end_utc=cutoff, movement_id=movement_id, limit=50
                    )
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for a in linked + window:
            if a["article_id"] in seen or a["published_at_utc"] > cutoff:
                continue
            seen.add(a["article_id"])
            out.append(a)
        # Shared asset-relevance ranking before any card/evidence slicing.
        return rank_articles(out, asset_id), start, cutoff

    def _evidence(self, arts: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
        ev = []
        for a in arts:
            url = safe_http_url(a["url"])
            if not url:
                continue
            ev.append(
                {
                    "title": a["title"],
                    "url": url,
                    "publisher": a["publisher"],
                    "published_at_utc": a["published_at_utc"],
                    "article_id": a["article_id"],
                    **relevance_fields(a),
                }
            )
            if len(ev) >= limit:
                break
        return ev

    _MECHANISMS = {
        "central_banks_rates": (
            "Interest-rate expectations affect the opportunity cost of holding assets that pay no yield, "
            "such as gold, and the appetite for riskier assets such as Bitcoin."
        ),
        "inflation": (
            "Inflation data shapes expectations for central-bank policy and for the purchasing power of cash, "
            "which investors often weigh when looking at gold and other assets."
        ),
        "geopolitics": (
            "Geopolitical shocks can raise demand for perceived safe havens and change risk appetite, "
            "though the size and direction of reactions vary."
        ),
        "crypto_regulation": (
            "Regulatory news can change how easily institutions and individuals can access or trade crypto "
            "assets, which can shift demand."
        ),
        "etfs_institutional": (
            "ETF and institutional flows reflect money moving into or out of an asset through investment products."
        ),
        "hacks_incidents": (
            "Hacks and operational incidents can dent confidence in crypto platforms and trigger short-term selling."
        ),
    }

    def deterministic_scenarios(
        self, articles: list[dict[str, Any]], asset_id: str, max_scenarios: int
    ) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for a in articles:
            groups.setdefault(a["primary_category"], []).append(a)
        ordered = sorted(
            groups.items(),
            key=lambda kv: (
                min(TIER_ORDER.get(a.get("relevance_tier", "C"), 2) for a in kv[1]),
                -len(kv[1]),
                kv[0],
            ),
        )
        total = len(articles)
        name = ASSET_NAMES.get(asset_id, asset_id)
        cards = []
        for cat, arts in ordered[:max_scenarios]:
            label = self.category_label(cat)
            heads = "; ".join(f"\"{a['title']}\"" for a in arts[:3])
            share = len(arts) / total * 100 if total else 0.0
            mechanism = self._MECHANISMS.get(
                cat, "News of this type can shift expectations and risk appetite."
            )
            plural = "s" if len(arts) != 1 else ""
            summary = (
                f"What happened: {len(arts)} stored article{plural} on {label.lower()} appeared before the "
                f"end of the selected day, for example {heads}. "
                f"Market mechanism: {mechanism} "
                f"Possible scenarios: {name} could react to follow-up news on this theme, the theme could fade "
                f"as attention moves elsewhere, or other factors could dominate. Timing shows context, not proof of cause."
            )
            cards.append(
                {
                    "title": label,
                    "summary": summary,
                    "likelihood": f"{len(arts)} of {total} articles ({share:.0f}% of retrieved news)",
                    "evidence": self._evidence(arts),
                }
            )
        return cards

    def scenarios(
        self,
        *,
        asset_id: str,
        as_of_date: str,
        movement_id: str | None = None,
        lookback_hours: float = 72.0,
        max_scenarios: int = 3,
    ) -> dict[str, Any]:
        articles, start, cutoff = self.scenario_articles(
            asset_id=asset_id,
            as_of=as_of_date,
            movement_id=movement_id,
            lookback_hours=lookback_hours,
        )
        base = {
            "status": "ok",
            "mode": "deterministic",
            "asset_id": asset_id,
            "as_of_date": as_of_date,
            "anti_leakage": {
                "window_start_utc": start,
                "cutoff_utc": cutoff,
                "rule": (
                    "window_start_utc <= published_at_utc <= as_of_date T23:59:59Z "
                    "(linked articles also capped at cutoff)"
                ),
                "articles_used": len(articles),
            },
        }
        if not articles:
            return {
                **base,
                "scenarios": [],
                "notice": (
                    f"No stored trusted-source news for {ASSET_NAMES.get(asset_id, asset_id)} was published in "
                    f"the {lookback_hours:g} hours before the end of {as_of_date}."
                ),
            }
        cards = self.deterministic_scenarios(articles, asset_id, max_scenarios)
        if self.llm_available():
            llm_cards = self._llm_scenarios(articles, asset_id, as_of_date, max_scenarios)
            if llm_cards:
                return {**base, "mode": "llm_synthesis", "scenarios": llm_cards, "notice": SCENARIO_NOTICE}
        return {**base, "scenarios": cards, "notice": SCENARIO_NOTICE}

    def _llm_scenarios(
        self, articles: list[dict[str, Any]], asset_id: str, as_of: str, max_scenarios: int
    ) -> list[dict[str, Any]] | None:
        by_id = {a["article_id"]: a for a in articles}
        evidence = [
            {
                "article_id": a["article_id"],
                "title": a["title"],
                "category": a["primary_category"],
                "publisher": a["publisher"],
                "published_at_utc": a["published_at_utc"],
                "relevance_tier": a.get("relevance_tier"),
                "relevance_label": a.get("relevance_label"),
                "why_it_matters": a.get("why_it_matters"),
            }
            for a in articles[:40]
        ]
        system = (
            "You write concise educational news scenario cards for beginner investors, grounded only in the "
            "provided articles. Never give investment advice or price predictions. Return JSON only."
        )
        user = (
            f"Asset: {ASSET_NAMES.get(asset_id, asset_id)}. As of {as_of} (no later articles exist in the evidence).\n"
            f"Create up to {max_scenarios} scenario cards grouped by theme. Each card: title, summary (cover what "
            "happened, the market mechanism, and possible scenarios; say timing is context, not proof of cause), "
            "likelihood (short qualitative label), evidence_ids (article_id values from the JSON only, at least one). "
            "You may optionally add evidence_notes, an object mapping article_id to one short plain-English sentence "
            "explaining how this type of news can affect the asset directly or indirectly (educational mechanism only, "
            "no predictions or advice).\n"
            'Format: {"scenarios": [{"title": str, "summary": str, "likelihood": str, "evidence_ids": [str]}], '
            '"evidence_notes": {"article_id": str}}\n\n'
            + json.dumps(evidence)
        )
        text = self._llm_chat(system, user, json_mode=True)
        if not text:
            return None
        try:
            cleaned = text.strip()
            if cleaned.startswith(CODE_FENCE):
                cleaned = cleaned[len(CODE_FENCE):]
                if cleaned[:4].lower() == "json":
                    cleaned = cleaned[4:]
                if cleaned.endswith(CODE_FENCE):
                    cleaned = cleaned[: -len(CODE_FENCE)]
            data = json.loads(cleaned.strip())
            raw = data.get("scenarios") if isinstance(data, dict) else data
            if not isinstance(raw, list):
                return None
            notes_raw = data.get("evidence_notes") if isinstance(data, dict) else None
        except Exception:
            return None
        notes: dict[str, str] = {}
        if isinstance(notes_raw, dict):
            for k, v in notes_raw.items():
                cleaned_note = clean_llm_note(v, as_of)
                if isinstance(k, str) and k in by_id and cleaned_note:
                    notes[k] = cleaned_note
        cards = []
        for item in raw[:max_scenarios]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            summary = str(item.get("summary") or "").strip()
            ids = [i for i in (item.get("evidence_ids") or []) if isinstance(i, str)]
            if not title or not summary or not ids or any(i not in by_id for i in ids):
                continue
            if any(d > as_of for d in ISO_DATE_RE.findall(summary + " " + title)):
                continue
            ev = self._evidence([by_id[i] for i in ids])
            if not ev:
                continue
            for e in ev:
                # Tailored LLM note when valid; otherwise keep the deterministic mechanism note.
                if e.get("article_id") in notes:
                    e["why_it_matters"] = notes[e["article_id"]]
                    e["impact_note"] = notes[e["article_id"]]
            card: dict[str, Any] = {"title": title, "summary": summary, "evidence": ev}
            if item.get("likelihood"):
                card["likelihood"] = str(item["likelihood"])
            cards.append(card)
        return cards or None

