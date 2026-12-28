"""Shared asset-relevance ranking and per-article educational mechanism notes.

Used by the GraphRAG explainer (/api/v1/explain) and the Invest Lab services
(/api/v1/ask, /api/v1/news/scenarios) so all three endpoints order news the same way:

  Tier A (direct_asset)      - the headline names the asset itself.
  Tier B (global_macro)      - global high-impact US / macro driver (Fed, CPI, USD, ...).
  Tier C (general_category)  - regional or general category context (ranked last).

Matching is case-insensitive and word-boundary safe, so "fed" does not match
"federalism" or "buffed", and "etf" does not match arbitrary substrings.

The why_it_matters / impact_note text is an educational description of a possible
market mechanism. It is never a prediction or advice.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

TIER_A = "A"
TIER_B = "B"
TIER_C = "C"
TIER_ORDER = {TIER_A: 0, TIER_B: 1, TIER_C: 2}
TIER_KEYS = {TIER_A: "direct_asset", TIER_B: "global_macro", TIER_C: "general_category"}
TIER_LABELS = {
    TIER_A: "Direct asset mention",
    TIER_B: "Global macro driver",
    TIER_C: "General category context",
}

ASSET_NAMES = {"BTC": "Bitcoin", "XAU": "Gold"}

DIRECT_TERMS: dict[str, tuple[str, ...]] = {
    "BTC": (
        "bitcoin", "btc", "crypto", "cryptos", "cryptocurrency", "cryptocurrencies",
        "etf", "etfs", "digital asset", "digital assets", "stablecoin", "stablecoins",
        "blockchain", "spot bitcoin",
    ),
    "XAU": (
        "gold", "xau", "bullion", "precious metal", "precious metals",
        "spot gold", "gold bar", "gold bars", "gold reserve", "gold reserves",
    ),
}

GLOBAL_MACRO_TERMS: tuple[str, ...] = (
    "fed", "federal reserve", "fomc", "powell", "treasury", "treasuries", "cpi",
    "inflation", "dollar", "dxy", "us rates", "u.s. rates", "interest rate",
    "interest rates", "rate cut", "rate cuts", "rate hike", "rate hikes",
    "yield", "yields", "tariff", "tariffs", "recession", "geopolitical",
    "sanctions",
)

# Keyword groups used to pick the most fitting educational mechanism note.
_RATE_TERMS = (
    "fed", "federal reserve", "fomc", "powell", "interest rate", "interest rates",
    "rate cut", "rate cuts", "rate hike", "rate hikes", "us rates", "u.s. rates",
    "treasury", "treasuries", "yield", "yields", "monetary policy",
)
_INFLATION_TERMS = ("cpi", "inflation", "consumer price", "consumer prices", "pce")
_DOLLAR_TERMS = ("dollar", "dxy", "greenback")
_GEO_TERMS = (
    "tariff", "tariffs", "sanction", "sanctions", "geopolitical", "war", "conflict",
    "invasion", "missile", "escalation",
)
_ETF_FLOW_TERMS = (
    "etf", "etfs", "inflow", "inflows", "outflow", "outflows", "institutional",
    "blackrock", "fidelity", "grayscale", "microstrategy", "strategy",
)
_REGULATION_TERMS = (
    "regulation", "regulatory", "regulator", "regulators", "sec", "cftc", "mica",
    "law", "bill", "ban", "lawsuit", "enforcement", "license", "congress",
)
_HACK_TERMS = ("hack", "hacked", "exploit", "stolen", "breach", "heist", "drained", "drain")
_GOLD_DEMAND_TERMS = (
    "reserve", "reserves", "central bank", "central banks", "bullion", "demand",
    "etf", "etfs", "buying", "purchases",
)


def _compile(terms: Iterable[str]) -> re.Pattern[str]:
    parts = []
    for t in sorted(set(terms), key=len, reverse=True):
        # Allow flexible whitespace inside multi-word phrases.
        parts.append(r"\s+".join(re.escape(w) for w in t.split()))
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(parts) + r")(?![a-z0-9])", re.IGNORECASE)


_DIRECT_RE = {asset: _compile(terms) for asset, terms in DIRECT_TERMS.items()}
# Non-US regions / central banks. A Tier B match that is only a generic macro term
# (e.g. "rate cut", "inflation") in a headline about one of these is regional context,
# unless the headline also names a US driver (Fed, Treasury, US dollar, CPI, ...).
REGIONAL_TERMS: tuple[str, ...] = (
    "ecb", "european central bank", "euro area", "eurozone", "euro zone", "europe",
    "bulgaria", "india", "rbi", "banxico", "mexico", "bank of england", "boe", "uk",
    "britain", "japan", "boj", "ueda", "china", "pboc", "colombia", "turkey",
    "korea", "bank of korea", "brazil", "canada", "australia", "rba", "swiss",
    "snb", "lagarde", "germany", "france", "south africa",
)
US_DRIVER_TERMS: tuple[str, ...] = (
    "fed", "federal reserve", "fomc", "powell", "treasury", "treasuries", "cpi",
    "dollar", "dxy", "us", "u.s.", "united states", "america", "american", "warsh",
)

_MACRO_RE = _compile(GLOBAL_MACRO_TERMS)
_REGIONAL_RE = _compile(REGIONAL_TERMS)
_US_RE = _compile(US_DRIVER_TERMS)
_GROUP_RE = {
    "rates": _compile(_RATE_TERMS),
    "inflation": _compile(_INFLATION_TERMS),
    "dollar": _compile(_DOLLAR_TERMS),
    "geo": _compile(_GEO_TERMS),
    "etf_flow": _compile(_ETF_FLOW_TERMS),
    "regulation": _compile(_REGULATION_TERMS),
    "hack": _compile(_HACK_TERMS),
    "gold_demand": _compile(_GOLD_DEMAND_TERMS),
}


def _norm(text: str) -> str:
    # Stored GDELT headlines use tokenizer spacing such as "U . S ."; collapse it.
    text = text or ""
    # Join spaced initials ("U . S ." -> "U.S.") without gluing them to the next word.
    text = re.sub(r"\b([A-Za-z])\s+\.\s+(?=[A-Za-z]\s+\.)", r"\1.", text)
    text = re.sub(r"\b([A-Za-z])\s+\.\s+(?=[A-Za-z]\b)", r"\1.", text)
    text = re.sub(r"\b([A-Za-z]\.[A-Za-z])\s+\.", r"\1.", text)
    return " ".join(text.split()).lower()


def article_text(article: dict[str, Any]) -> str:
    """Title plus optional snippet/text/classifier terms when present."""
    bits = [str(article.get("title") or "")]
    for key in ("snippet", "text", "summary"):
        if article.get(key):
            bits.append(str(article[key]))
    terms = article.get("classifier_terms")
    if terms:
        if isinstance(terms, str):
            bits.append(terms.replace('"', " ").replace("[", " ").replace("]", " "))
        elif isinstance(terms, (list, tuple)):
            bits.append(" ".join(str(t) for t in terms))
    return _norm(" ".join(bits))


def _distinct(pattern: re.Pattern[str], text: str) -> list[str]:
    return sorted({" ".join(m.group(0).lower().split()) for m in pattern.finditer(text)})


def score_relevance(article: dict[str, Any], asset_id: str) -> dict[str, Any]:
    """Return tier, label, match counts, and matched terms for one article."""
    text = article_text(article)
    direct = _distinct(_DIRECT_RE.get(asset_id, _DIRECT_RE["BTC"]), text) if asset_id in _DIRECT_RE else []
    macro = _distinct(_MACRO_RE, text)
    if direct:
        tier = TIER_A
    elif macro:
        tier = TIER_B
        if _REGIONAL_RE.search(text) and not _US_RE.search(text):
            tier = TIER_C
    else:
        tier = TIER_C
    return {
        "relevance_tier": tier,
        "relevance_tier_key": TIER_KEYS[tier],
        "relevance_label": TIER_LABELS[tier],
        "relevance_match_count": len(direct) if tier == TIER_A else len(macro),
        "relevance_terms": direct if tier == TIER_A else macro,
        "_text": text,
    }


# --------------------------------------------------------------------------- mechanism notes
_NOTES: dict[tuple[str, str], str] = {
    ("BTC", "direct_etf"): (
        "Direct link: headlines about Bitcoin, crypto ETFs, or institutional flows relate to demand and "
        "liquidity for Bitcoin, because ETFs and large investors are a main channel through which money "
        "moves into or out of it. The size and direction of any reaction vary."
    ),
    ("BTC", "direct_regulation"): (
        "Direct link: crypto regulation news can change how easily people and institutions can buy, hold, "
        "or trade Bitcoin, and can shift confidence in the market. Effects depend on what is actually decided."
    ),
    ("BTC", "direct_hack"): (
        "Direct link: hacks or failures at crypto platforms can dent confidence and prompt short-term "
        "selling, which can add to Bitcoin's volatility."
    ),
    ("BTC", "direct"): (
        "Direct link: news that mentions Bitcoin or crypto directly can shape sentiment, trading activity, "
        "and liquidity for Bitcoin. Timing shows context, not proof of cause."
    ),
    ("XAU", "direct_demand"): (
        "Direct link: news about gold, bullion, or central-bank gold reserves relates to physical and "
        "institutional demand for Gold, a key driver of its price. Effects vary with other market conditions."
    ),
    ("XAU", "direct"): (
        "Direct link: news that mentions Gold directly can reflect or influence demand from investors, "
        "central banks, and industry. Timing shows context, not proof of cause."
    ),
    ("BTC", "rates"): (
        "Indirect link: higher US interest rates or Treasury yields can tighten financial conditions and "
        "liquidity, which often weighs on higher-volatility assets such as Bitcoin; rate cuts can have the "
        "opposite effect. This is a common mechanism, not a rule."
    ),
    ("XAU", "rates"): (
        "Indirect link: higher US interest rates or Treasury yields raise the opportunity cost of holding "
        "Gold, which pays no interest, and can support the US dollar; lower rates can work the other way. "
        "This is a common mechanism, not a rule."
    ),
    ("BTC", "inflation"): (
        "Indirect link: inflation data can change expectations for central-bank rate moves and for the "
        "purchasing power of cash. Bitcoin is sometimes discussed as a hedge against currency debasement, "
        "but rate expectations often matter more in the short term."
    ),
    ("XAU", "inflation"): (
        "Indirect link: inflation news matters for Gold because some investors use Gold as a store of value "
        "against falling purchasing power, while higher inflation can also lead to higher interest rates, "
        "which can weigh on Gold. These forces can pull in different directions."
    ),
    ("BTC", "dollar"): (
        "Indirect link: a stronger US dollar often goes with tighter global financial conditions, which can "
        "reduce appetite for riskier assets such as Bitcoin; a weaker dollar can ease those conditions."
    ),
    ("XAU", "dollar"): (
        "Indirect link: Gold is priced in US dollars, so a stronger dollar tends to make Gold more expensive "
        "for buyers using other currencies, and a weaker dollar can support Gold. The relationship is not fixed."
    ),
    ("BTC", "geo"): (
        "Indirect link: geopolitical shocks, tariffs, or sanctions can trigger risk-off moves and swings in "
        "liquidity, which can increase Bitcoin's volatility in either direction."
    ),
    ("XAU", "geo"): (
        "Indirect link: geopolitical shocks, tariffs, or sanctions can increase demand for Gold as a "
        "perceived safe haven, though the size and timing of reactions vary."
    ),
    ("BTC", "regional"): (
        "Indirect or minor link: this headline does not mention Bitcoin or a major global macro driver. "
        "Regional central-bank, local macro, or other general category news usually has only a small "
        "spillover effect on global Bitcoin prices, unless it shifts broader global risk sentiment or "
        "major currency flows."
    ),
    ("XAU", "regional"): (
        "Indirect or minor link: this headline does not mention Gold or a major global macro driver. "
        "Regional central-bank, local macro, or other general category news usually has only a small "
        "spillover effect on global Gold prices, unless it shifts broader global risk sentiment or "
        "major currency flows."
    ),
}

_CATEGORY_FALLBACK = {
    "central_banks_rates": "rates",
    "inflation": "inflation",
    "geopolitics": "geo",
}


def mechanism_kind(article: dict[str, Any], asset_id: str, scored: dict[str, Any] | None = None) -> str:
    s = scored or score_relevance(article, asset_id)
    text = s["_text"]
    tier = s["relevance_tier"]
    cats = set(article.get("categories") or []) | {str(article.get("primary_category") or "")}
    if tier == TIER_A:
        if asset_id == "XAU":
            return "direct_demand" if _GROUP_RE["gold_demand"].search(text) else "direct"
        if "hacks_incidents" in cats or _GROUP_RE["hack"].search(text):
            return "direct_hack"
        if "crypto_regulation" in cats or _GROUP_RE["regulation"].search(text):
            return "direct_regulation"
        if "etfs_institutional" in cats or _GROUP_RE["etf_flow"].search(text):
            return "direct_etf"
        return "direct"
    if tier == TIER_B:
        # Prefer the most specific driver named in the headline.
        if _GROUP_RE["inflation"].search(text):
            return "inflation"
        if _GROUP_RE["rates"].search(text):
            return "rates"
        if _GROUP_RE["dollar"].search(text):
            return "dollar"
        if _GROUP_RE["geo"].search(text):
            return "geo"
        return "rates"
    # Tier C: regional or general category context.
    primary = str(article.get("primary_category") or "")
    if primary == "geopolitics":
        return "geo"
    return "regional"


def why_it_matters(article: dict[str, Any], asset_id: str, scored: dict[str, Any] | None = None) -> str:
    asset = asset_id if asset_id in ASSET_NAMES else "BTC"
    return _NOTES[(asset, mechanism_kind(article, asset, scored))]


def annotate_article(article: dict[str, Any], asset_id: str) -> dict[str, Any]:
    """Copy of the article with additive relevance metadata and educational note."""
    s = score_relevance(article, asset_id)
    note = why_it_matters(article, asset_id, s)
    out = dict(article)
    out["relevance_tier"] = s["relevance_tier"]
    out["relevance_tier_key"] = s["relevance_tier_key"]
    out["relevance_label"] = s["relevance_label"]
    out["relevance_match_count"] = s["relevance_match_count"]
    out["why_it_matters"] = note
    out["impact_note"] = note
    return out


def _trust(article: dict[str, Any]) -> int:
    t = article.get("trust_tier")
    try:
        return int(t) if t is not None else 9
    except (TypeError, ValueError):
        return 9


def rank_articles(articles: Iterable[dict[str, Any]], asset_id: str) -> list[dict[str, Any]]:
    """Annotate and sort: relevance tier, then match count, trust tier, recency (newest first)."""
    annotated = [annotate_article(a, asset_id) for a in articles]
    # Stable multi-pass sort, least significant key first.
    annotated.sort(key=lambda a: str(a.get("article_id") or ""))
    annotated.sort(key=lambda a: str(a.get("published_at_utc") or ""), reverse=True)
    annotated.sort(key=_trust)
    annotated.sort(key=lambda a: -int(a["relevance_match_count"]))
    annotated.sort(key=lambda a: TIER_ORDER[a["relevance_tier"]])
    return annotated


RELEVANCE_FIELDS = (
    "relevance_tier",
    "relevance_tier_key",
    "relevance_label",
    "why_it_matters",
    "impact_note",
)


def relevance_fields(article: dict[str, Any]) -> dict[str, Any]:
    return {k: article[k] for k in RELEVANCE_FIELDS if k in article}


_PREDICTION_RE = re.compile(
    r"\b(will (rise|fall|go up|go down|surge|crash|soar|drop)|guarantee[sd]?|"
    r"certainly|definitely|sure to|buy now|sell now|you should (buy|sell|hold))\b",
    re.IGNORECASE,
)


def clean_llm_note(value: Any, as_of: str | None = None) -> str | None:
    """Accept a tailored LLM note only if it is short, plain, and free of prediction/advice wording."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not (20 <= len(text) <= 400):
        return None
    if _PREDICTION_RE.search(text):
        return None
    if as_of and any(d > as_of for d in re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text)):
        return None
    return text
