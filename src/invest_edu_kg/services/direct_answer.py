"""Direct chat answers: a model-derived decision, one summary sentence, and dated sources."""

from __future__ import annotations

import math
import re
import threading
from collections import OrderedDict
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from invest_edu_kg.config import CHAT_DECISION_MARGIN, Settings
from invest_edu_kg.storage.readonly import readonly_session

ASSET_NAMES = {"BTC": "Bitcoin", "XAU": "Gold"}
TEMPORAL_CONTEXT = "Links between news, macro releases, and price movements are temporal or contextual, never causal."


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


_ASSET_RES = {
    "XAU": _rx(r"\b(gold|xau(?:usd)?|bullion|ouro)\b"),
    "BTC": _rx(r"\b(bitcoin|btc(?:usd)?|bitcoins)\b"),
}
_OTHER_ASSET_RE = _rx(r"\b(ethereum|ether|eth|solana|silver|oil|stocks|equities|nvidia|apple)\b")

_ACTION_RE = _rx(
    r"\b("
    r"(?:should|shall|could|can|do|would)\s+(?:i|we|you)\b.{0,60}\b(?:buy|sell|hold|invest|keep|enter|exit|trade|do)"
    r"|what\s+(?:should|shall|can|do)\s+(?:i|we)\s+do"
    r"|what\s+to\s+do"
    r"|recommend\w*|suggest\w*"
    r"|(?:buy|purchase|sell|hold|invest|trade)\b.{0,25}\b(?:now|today|tomorrow|this week|next week)"
    r"|(?:time|moment|opportunity|idea)\s+to\s+(?:buy|sell|hold|invest|enter|exit)"
    r"|worth\s+(?:buying|selling|holding|investing)"
    r"|(?:buy|buying)\s+or\s+(?:sell|selling|hold|holding|wait)"
    r"|sell\s+or\s+(?:buy|hold)"
    r"|(?:comprar|vender|compro|vendo|o que fa[cç]o|o que fazer|vale a pena)"
    r")"
)
_FORWARD_RE = _rx(
    r"\b("
    r"will|going\s+to|gonna|expect\w*|predict\w*|forecast\w*|outlook|projection\w*|prospect\w*"
    r"|next\s+(?:week|days|month|7\s*days|seven\s+days)|tomorrow|future|ahead"
    r"|vai|v[aã]o|previs[aã]o|prev[eê]\w*|pr[oó]xim[oa]s?|amanh[aã]|futuro"
    r")\b"
)
_DIRECTION_RE = _rx(
    r"\b("
    r"direction|trend|rise|rising|rises|fall|falling|falls|drop|dropping|drops|increase\w*|decrease\w*"
    r"|up|down|upside|downside|bullish|bearish|rally\w*|decline\w*|crash\w*|grow\w*|recover\w*"
    r"|climb\w*|higher|lower|perform\w*|go|goes|head\w*"
    r"|alta|baixa|subir|subindo|subida|cair|caindo|queda|descer|descida|dire[cç][aã]o|tend[eê]ncia"
    r")\b"
)
_EXPLICIT_DIRECTION_RE = _rx(
    r"\b("
    r"forecast\w*|predict\w*|prediction|outlook|projection\w*|prospects"
    r"|up\s+or\s+down|rise\s+or\s+(?:fall|drop)|bullish|bearish"
    r"|(?:which|what)\s+(?:way|direction)|direction"
    r"|previs[aã]o|prev[eê]\w*|alta\s+ou\s+baixa"
    r"|(?:current|latest|next)\s+trend"
    r"|where\s+is\b.{0,30}\b(?:heading|going)"
    r"|what\s+(?:happens|will\s+happen)\s+next"
    r")"
)
_CURRENT_DIRECTION_RE = _rx(
    r"\b(?:is|are)\s+(?:it|the\s+price|prices|gold|bitcoin|btc|xau|the\s+market|the\s+trend)\b.{0,30}"
    r"\b(?:rising|falling|going\s+up|going\s+down|heading|up|down|increasing|decreasing)\b"
)
_PAST_RE = _rx(
    r"^\s*(?:why|what\s+(?:caused|happened|made)|how\s+much\s+(?:did|has)|when\s+did|"
    r"which\s+news|what\s+news|did|has|have|had|was|were|por\s*que|porque|o\s+que\s+aconteceu)\b"
)
_DEFINITION_RE = _rx(
    r"^\s*(?:what\s+(?:is|are|does)\b|what\s+does\b|define\b|explain\b|how\s+(?:does|do|to|can)\b|"
    r"o\s+que\s+[eé]\b|como\b)"
)


def mentioned_assets(question: str) -> list[str]:
    return [a for a, pattern in _ASSET_RES.items() if pattern.search(question)]


def is_decision_question(question: str) -> bool:
    """True for questions about future direction or what to do; false for informational ones."""
    q = " ".join(question.replace("’", "'").split()).strip()
    low = q.lower().rstrip("?!. ")
    if not mentioned_assets(q) and _OTHER_ASSET_RE.search(q):
        return False
    if low in {"buy", "sell", "hold", "buy or sell", "buy or sell or hold", "the forecast"}:
        return True

    if _DEFINITION_RE.search(q):
        specific = _rx(
            r"\bshould\s+(?:i|we)\b|\bwhat\s+to\s+do\b"
            r"|\b(?:forecast|outlook|prediction|trend|direction|prospects)\b.*\b(?:gold|bitcoin|btc|xau|ouro|today|now|this week|next week)?\s*[?!.]*$"
            r"|^what\s+(?:is|are)\s+(?:the\s+)?(?:(?:gold|bitcoin|btc|xau)\s+)?(?:forecast|outlook|prediction|trend|direction|prospects)\b"
            r"|^what\s+(?:is|are)\b.{0,40}\b(?:for|of)\s+(?:gold|bitcoin|btc|xau)\b"
        )
        asks_outlook = bool(
            _rx(r"\b(forecast|outlook|prediction|trend|direction|prospects)\b").search(q)
        ) and not bool(
            _rx(r"^what\s+(?:is|are)\s+(?:a|an)\b|^what\s+does\b|\bdefine\b|\bexplain\s+what\b").search(q)
        )
        if not (asks_outlook and specific.search(q)) and not _rx(r"\bshould\s+(?:i|we)\b|\bwhat\s+to\s+do\b").search(q):
            return False

    if _PAST_RE.search(q):
        # A past-oriented question may still add a forward-looking clause.
        return bool(
            not _rx(r"^\s*(?:why|por\s*que|porque)\b").search(q)
            and _rx(r"\b(?:will|going\s+to|should\s+i)\b").search(q)
            and (_DIRECTION_RE.search(q) or _ACTION_RE.search(q))
        )

    if _ACTION_RE.search(q):
        return True
    if _EXPLICIT_DIRECTION_RE.search(q) or _CURRENT_DIRECTION_RE.search(q):
        return True
    if _FORWARD_RE.search(q) and (
        _DIRECTION_RE.search(q)
        or _rx(r"\b(?:what\s+will\s+happen|what\s+happens|what's\s+next|what\s+is\s+next|price|do)\b").search(q)
    ):
        return True
    if _rx(r"\bwhat(?:'s| is) next\b|\b(?:good|bad) (?:investment|buy|time)\b|\b(?:next week|tomorrow)\s*[?!.]*$").search(q):
        return True
    return low in {"what's next", "what is next", "what next"}


def decision_asset(question: str, selected: str) -> str:
    """Use the asset named in the question when exactly one is named."""
    assets = mentioned_assets(question)
    return assets[0] if len(assets) == 1 else selected


def classify_probabilities(logistic: float, boosting: float, margin: float = CHAT_DECISION_MARGIN) -> str:
    upper = round(0.5 + margin, 9)
    lower = round(0.5 - margin, 9)
    if logistic >= upper and boosting >= upper:
        return "Buy"
    if logistic <= lower and boosting <= lower:
        return "Sell"
    return "Wait"


def _percent(p: float) -> str:
    return str(int(math.floor(p * 100 + 0.5)))


def decision_summary(name: str, model: dict[str, Any] | None) -> str:
    if not model:
        return f"There are not enough stored Walk-Forward Lab results to give {name} a direction on this day."
    probs = model["probabilities"]
    a, b = probs["logistic_l2"], probs["hist_gb_shallow"]
    pa, pb = _percent(a), _percent(b)
    decision = classify_probabilities(a, b, model["margin"])
    if decision != "Wait":
        low, high = sorted((int(pa), int(pb)))
        value = f"{low}%" if low == high else f"{low}–{high}%"
        article = "an" if value.startswith("8") or value.split("–")[0].rstrip("%") in {"11", "18"} else "a"
        return f"Both models give {article} {value} chance of a rise over the next 7 days."
    prefix = (
        "The models disagree"
        if (a > 0.5 and b < 0.5) or (a < 0.5 and b > 0.5)
        else "At least one model is close to an even chance"
    )
    return (
        f"{prefix}, with logistic regression giving {pa}% and gradient boosting giving {pb}% "
        "chance of a rise over the next 7 days."
    )


class DirectionReader:
    """Predict from the latest close on or before the requested day, without using future labels."""

    def __init__(self, settings: Settings, db_path: Path) -> None:
        self.settings = settings
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
        self._fingerprint: tuple[Any, ...] | None = None

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._fingerprint = None

    def _snapshot(self) -> tuple[Any, ...]:
        out: list[Any] = []
        for p in (
            self.db_path,
            Path(str(self.db_path) + "-wal"),
            self.settings.config_dir / "pipeline.yaml",
            self.settings.config_dir / "event_categories.yaml",
        ):
            try:
                st = p.stat()
                # SQLite read-only connections can create an empty WAL file; it holds no new data.
                if p.name.endswith("-wal") and st.st_size == 0:
                    out.append(None)
                else:
                    out.append((st.st_mtime_ns, st.st_size, st.st_ino))
            except FileNotFoundError:
                out.append(None)
        return tuple(out)

    def get(self, asset: str, as_of: str) -> dict[str, Any] | None:
        import numpy as np

        from invest_edu_kg import walk_forward as wf
        from invest_edu_kg.timeutil import parse_utc

        with self._lock:
            snapshot = self._snapshot()
            if snapshot != self._fingerprint:
                self._cache.clear()
                self._fingerprint = snapshot

            with readonly_session(self.db_path) as conn:
                latest = conn.execute(
                    """SELECT COUNT(*) AS n, MAX(observed_at_utc) AS latest
                       FROM prices WHERE asset_id = ? AND granularity = '1d' AND observed_at_utc <= ?""",
                    (asset, f"{as_of}T23:59:59Z"),
                ).fetchone()
            if int(latest["n"]) < 60 or latest["latest"] is None:
                return None

            origin = parse_utc(str(latest["latest"])).date().isoformat()
            key = (asset, origin)
            if key in self._cache:
                self._cache.move_to_end(key)
                cached = self._cache[key]
                return None if cached is None else self._copy(cached)

            # Load scikit-learn before limiting threads: limits only affect already loaded libraries.
            import sklearn.ensemble  # noqa: F401
            import sklearn.impute  # noqa: F401
            import sklearn.linear_model  # noqa: F401
            import sklearn.preprocessing  # noqa: F401
            from threadpoolctl import threadpool_limits

            with threadpool_limits(limits=1):
                prep = wf._prepare_asset(self.settings, asset, self.db_path, 90, 7, 60)
                rows = prep["rows"]
                eligible = [i for i, row in enumerate(rows) if row["date"] <= as_of]
                if not eligible:
                    return None
                oi = eligible[-1]
                origin = rows[oi]["date"]
                key = (asset, origin)
                train_idx = np.array(
                    [
                        j
                        for j in range(oi)
                        if rows[j]["target_complete"]
                        and rows[j]["target_end_date"] <= origin
                        and rows[j]["targets"]["direction_up_7d"] is not None
                    ],
                    dtype=int,
                )
                first_day = date.fromisoformat(rows[0]["date"])
                warmed_up = date.fromisoformat(origin) >= first_day + timedelta(days=90)
                if len(train_idx) < 60 or not warmed_up:
                    self._remember(key, None)
                    return None

                x = prep["x_all"]
                y = np.array(
                    [rows[j]["targets"]["direction_up_7d"] for j in train_idx], dtype=int
                )
                probabilities: dict[str, float] = {}
                for name in ("logistic_l2", "hist_gb_shallow"):
                    p, _, _ = wf._fit_predict(name, x[train_idx], y, x[oi : oi + 1])
                    value = wf._r(float(p[0]))
                    if value is None:
                        raise ValueError("Walk-forward model returned no probability.")
                    probabilities[name] = value
                result = {
                    "asset_id": asset,
                    "target": "direction_up_7d",
                    "origin_date": origin,
                    "horizon_days": wf.HORIZON_DAYS,
                    "train_size": int(len(train_idx)),
                    "probabilities": probabilities,
                    "margin": CHAT_DECISION_MARGIN,
                }
                self._remember(key, result)
            return self._copy(result)

    def _remember(self, key: tuple[Any, ...], value: Any) -> None:
        self._cache[key] = value
        self._cache.move_to_end(key)
        while len(self._cache) > 128:
            self._cache.popitem(last=False)

    @staticmethod
    def _copy(value: dict[str, Any]) -> dict[str, Any]:
        return {**value, "probabilities": dict(value["probabilities"])}


def safe_url(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    try:
        p = urlparse(text)
    except ValueError:
        return None
    return text if p.scheme.lower() in {"http", "https"} and p.netloc else None


def price_source(db_path: Path, asset: str, day: str | None) -> dict[str, Any] | None:
    if not day:
        return None
    with readonly_session(db_path) as conn:
        row = conn.execute(
            """SELECT p.observed_at_utc, s.publisher, s.title, s.url
               FROM prices p JOIN sources s ON s.source_id = p.source_id
               WHERE p.asset_id = ? AND p.granularity = '1d' AND p.observed_at_utc <= ?
               ORDER BY p.observed_at_utc DESC LIMIT 1""",
            (asset, f"{day}T23:59:59Z"),
        ).fetchone()
    if row is None:
        return None
    url = safe_url(row["url"])
    if not url:
        return None
    publisher = str(row["publisher"] or row["title"] or "Price data")
    # Yahoo's stored URL returns raw JSON; link readers to the same symbol's public quote page.
    parsed = urlparse(url)
    match = re.match(r"/v8/finance/chart/([^/]+)$", parsed.path)
    if (parsed.hostname or "").lower().endswith(".finance.yahoo.com") and match:
        url = f"https://finance.yahoo.com/quote/{quote(match.group(1), safe='%-')}/history/"
    return {
        "type": "price",
        "title": f"{publisher} — {ASSET_NAMES.get(asset, asset)} daily prices",
        "url": url,
        "date": str(row["observed_at_utc"])[:10],
        "publisher": row["publisher"],
    }


def build_sources(db_path: Path, ctx: dict[str, Any], model: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    asset = ctx["asset_id"]
    prices = ctx["prices"]
    if model:
        model_price = price_source(db_path, asset, model["origin_date"])
        if model_price:
            model_price["model_origin_date"] = model["origin_date"]
            sources.append(model_price)
    if prices:
        latest = price_source(db_path, asset, prices[-1]["date"])
        if latest:
            sources.append(latest)

    for a in ctx["news"][:6]:
        url = safe_url(a["url"])
        if url and a["published_at_utc"] <= ctx["cutoff_utc"]:
            sources.append(
                {
                    "type": "news",
                    "title": a["title"],
                    "url": url,
                    "date": a["published_at_utc"][:10],
                    "publisher": a.get("publisher"),
                }
            )
    for m in ctx["macro"]:
        url = safe_url(m["url"])
        if url:
            sources.append(
                {
                    "type": "macro",
                    "title": f"{m['name']} ({m['series_id']}), FRED",
                    "url": url,
                    "date": (m.get("released_at_utc") or m["date"])[:10],
                    "publisher": "FRED",
                }
            )
    by_url: dict[str, dict[str, Any]] = {}
    for s in sources:
        previous = by_url.get(s["url"])
        if previous is None:
            by_url[s["url"]] = s
        elif previous["type"] == s["type"] == "price":
            # Keep the model's origin date and show the latest price date for the same provider.
            previous["date"] = max(previous["date"], s["date"])
    return list(by_url.values())


_DISCLAIMER_RE = _rx(
    r"(educational (?:simulation|context|purpose|tool|only)|this (?:app|application|tool) is educational"
    r"|not (?:financial|investment|personalized)\b.{0,30}\badvice|not a (?:forecast|recommendation|guarantee)"
    r"|for (?:informational|educational) purposes|do your own research|consult (?:a|your) (?:financial|professional)"
    r"|only speculation|purely speculative|this is (?:just |only )?speculative|past (?:performance|results) do(?:es)? not"
    r"|^disclaimer\b)"
)


def split_sentences(text: str) -> list[str]:
    protected = re.sub(
        r"\b(?:U\.S\.|U\.K\.|e\.g\.|i\.e\.|Inc\.|Mr\.|Dr\.)",
        lambda m: m.group(0).replace(".", "\x00"),
        text,
    )
    parts = re.split(r"""(?<=[.!?])\s+(?=[A-Z0-9"“‘(*])""", protected)
    return [p.replace("\x00", ".").strip() for p in parts if p and p.strip()]


def remove_disclaimers(text: str) -> str:
    """Remove repeated educational caveats, keeping factual and temporal-context statements."""
    text = text.replace("Historical frequency (not a guarantee):", "Historical frequency:")
    text = re.sub(r"historical frequency,\s*not a guarantee", "historical frequency", text, flags=re.IGNORECASE)
    paragraphs = []
    for para in re.split(r"\n\s*\n", text):
        lines = []
        for line in para.split("\n"):
            kept = [
                s
                for s in split_sentences(line)
                if (not _DISCLAIMER_RE.search(s) or "never causal" in s.lower())
            ]
            if kept:
                lines.append(" ".join(kept))
        if lines:
            paragraphs.append("\n".join(lines))
    return "\n\n".join(paragraphs).strip()


def is_single_sentence(text: str) -> bool:
    return bool(text) and len(text) <= 400 and "\n" not in text and len(split_sentences(text)) == 1


def _plain(value: Any) -> str:
    return re.sub(r"[.!?]+(?:\s+|$)", " ", str(value)).strip(" .!?")


def information_summary(question: str, ctx: dict[str, Any], practice: dict[str, Any] | None, label) -> str:
    q = question.lower()
    name = ctx["asset_name"]
    prices = ctx["prices"]
    news = ctx["news"]
    macro = ctx["macro"]
    mv = ctx["movement"]

    if practice and re.search(r"\b(portfolio|holdings|my cash|my balance|carteira)\b", q):
        hv, cv = practice.get("holdings_usd"), practice.get("cash_usd")
        if hv is not None and cv is not None:
            return "The practice portfolio holds " + f"{hv:,.2f} USD in {name} and {cv:,.2f} USD in practice cash."

    macro_terms = (
        ("CPIAUCSL", r"\b(inflation|cpi)\b"),
        ("DFF", r"\b(fed|federal reserve|interest rates?|fed funds|fomc)\b"),
        ("DTWEXBGS", r"\b(dollar|dxy)\b"),
    )
    for sid, pattern in macro_terms:
        if re.search(pattern, q):
            for m in macro:
                if m["series_id"] == sid:
                    unit = f" {_plain(m['unit'])}" if m.get("unit") else ""
                    return f"The latest {_plain(m['name'])} reading is {m['value']:g}{unit} for {m['date']}."
    if re.search(r"\b(macro|economic data|macroeconomic)\b", q) and macro:
        bits = ", ".join(f"{_plain(m['name'])} {m['value']:g}" for m in macro)
        return f"The latest macro readings are {bits}."

    if re.search(r"\b(news|headlines?|articles?|not[ií]cias?)\b", q):
        if not news:
            return f"No stored news about {name} or the wider market was found near {ctx['as_of_date']}."
        top = news[0]
        headline = _plain(top["title"])
        count = len(news)
        noun = "article is" if count == 1 else "articles are"
        return f"{count} relevant news {noun} stored for this period, led by “{headline}”."

    if re.search(r"\b(volatil\w*|swing\w*|so much)\b", q) or (re.search(r"\bwhy\b", q) and mv):
        if mv:
            count = len(news)
            noun = "article was" if count == 1 else "articles were"
            return (
                f"The latest notable {name} move was {mv['return_pct']:+.2f}% on {mv['date']}, "
                f"and {count} relevant news {noun} found for the surrounding context."
            )
        changes = [
            abs(prices[i]["price"] / prices[i - 1]["price"] - 1) * 100
            for i in range(1, len(prices)) if prices[i - 1]["price"]
        ]
        if changes:
            return (
                f"{name} moved by an average of {sum(changes) / len(changes):.2f}% per daily close "
                f"over the last {len(changes)} price changes."
            )

    if prices:
        last = prices[-1]
        line = f"{name} closed at " + f"{last['price']:,.2f} USD on {last['date']}"
        if len(prices) > 1 and prices[-2]["price"]:
            change = (last["price"] / prices[-2]["price"] - 1) * 100
            line += f", {change:+.2f}% from the previous close"
        if news and re.search(r"\b(what happened|today|yesterday|happen\w*)\b", q):
            counts: dict[str, int] = {}
            for a in news:
                k = a["primary_category"]
                counts[k] = counts.get(k, 0) + 1
            main = sorted(counts, key=lambda k: (-counts[k], k))[0]
            theme = _plain(label(main))
            line += f", with most related news covering {theme}"
        return line + "."
    if news:
        return f"There are {len(news)} stored news articles up to {ctx['as_of_date']}, but no stored {name} price for that day."
    return f"No stored {name} prices or news are available on or before {ctx['as_of_date']}."


def build_details(
    deterministic: str,
    llm_details: str | None,
    name: str,
    model: dict[str, Any] | None,
    is_decision: bool,
) -> str:
    parts: list[str] = []
    if is_decision:
        if model:
            p = model["probabilities"]
            parts.append(
                f"Walk-Forward Lab direction_up_7d for {name}, origin date {model['origin_date']}: "
                f"logistic regression {p['logistic_l2'] * 100:.1f}% and gradient boosting "
                f"{p['hist_gb_shallow'] * 100:.1f}% for a higher close over the following 7 days, "
                f"trained on {model['train_size']} earlier daily observations."
            )
        else:
            parts.append(decision_summary(name, None))
    if llm_details:
        parts.append(remove_disclaimers(llm_details))
    parts.append(remove_disclaimers(deterministic))
    parts.append(TEMPORAL_CONTEXT)
    return "\n\n".join(p for p in parts if p)
