"""Daily point-in-time agent advice (Buy / Sell / Wait) and its track record.

The advice for a stored close D is exactly the chat decision: logistic_l2 and
hist_gb_shallow are trained on every sample whose 7-day direction label was already
known at D (expanding window), both models predict D, and the two probabilities are
mapped with CHAT_DECISION_MARGIN. Models are retrained on every stored close.

Results are cached under data/cache/advice/ with a per-asset checkpoint so a run can
resume. The market database is only read (read-only SQLite session).
"""

from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
import threading
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.config import CHAT_DECISION_MARGIN, Settings
from invest_edu_kg.services.direct_answer import classify_probabilities
from invest_edu_kg.storage.readonly import readonly_session

ADVICE_ASSETS = ("BTC", "XAU")
ASSET_NAMES = {"BTC": "Bitcoin", "XAU": "Gold"}
CACHE_VERSION = 1
RETRAIN_EVERY_CLOSES = 1  # retrain on every stored close (daily), predict daily
WARMUP_DAYS = 90
MIN_TRAIN_SAMPLES = 60
START_VALUE = 10000.0
TRANSACTION_COST = 0.0
CHECKPOINT_EVERY = 25
WINDOWS = (("full", "Full history", None), ("12m", "Last 12 months", 12), ("3m", "Last 3 months", 3))

METHOD_NOTE = (
    "Each day's advice uses only 7-day outcomes that were already known on that day. "
    "Both models are retrained on every stored close (daily) and predict that close."
)
STRATEGY_NOTE = (
    "Follow the advice: hold the asset while the advice is Buy, hold cash while it is Sell, "
    "and keep the previous position on Wait. The position set by day D's advice is taken at the "
    "next close (D+1), starts in cash, and pays no transaction cost. Buy & hold buys at the first "
    "close of the period and holds to the last close."
)


# Old cached advice used these labels. Read them as the current English labels.
LEGACY_LABELS = {"Compra": "Buy", "Venda": "Sell", "Esperar": "Wait"}
LEGACY_STAT_KEYS = {
    "compra_scored": "buy_scored",
    "compra_hit_rate_pct": "buy_hit_rate_pct",
    "venda_scored": "sell_scored",
    "venda_hit_rate_pct": "sell_hit_rate_pct",
    "avg_7d_return_after_compra_pct": "avg_7d_return_after_buy_pct",
    "avg_7d_return_after_venda_pct": "avg_7d_return_after_sell_pct",
    "avg_7d_return_after_esperar_pct": "avg_7d_return_after_wait_pct",
}


def _normalize_cached_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for row in rows:
        value = row.get("advice")
        if isinstance(value, str) and value in LEGACY_LABELS:
            row["advice"] = LEGACY_LABELS[value]
    return rows


def _normalize_cached_history(data: dict[str, Any]) -> dict[str, Any]:
    legacy = False
    for rows in (data.get("assets") or {}).values():
        if any(isinstance(r.get("advice"), str) and r.get("advice") in LEGACY_LABELS for r in rows):
            legacy = True
        _normalize_cached_rows(rows)
    # Historical strategy note stored in caches written before the English labels.
    legacy_note = re.compile(
        r"(?:advice is |it is |previous position on )(Compra|Venda|Esperar)\b"
    )
    for record in (data.get("track_record") or {}).values():
        if not isinstance(record, dict):
            continue
        note = record.get("strategy_note")
        if isinstance(note, str) and (legacy or legacy_note.search(note)):
            record["strategy_note"] = legacy_note.sub(
                lambda m: m.group(0)[: m.start(1) - m.start()] + LEGACY_LABELS[m.group(1)], note
            )
        for window in (record.get("windows") or {}).values():
            if not isinstance(window, dict):
                continue
            counts = window.get("counts")
            if isinstance(counts, dict):
                window["counts"] = {LEGACY_LABELS.get(k, k): v for k, v in counts.items()}
            for old, new in LEGACY_STAT_KEYS.items():
                if old in window:
                    window[new] = window.pop(old)
    return data


def advice_cache_dir(settings: Settings) -> Path:
    return Path(settings.cache_dir) / "advice"


def _fmt_day(d: str) -> str:
    x = date.fromisoformat(d)
    return f"{x.day} {x.strftime('%b')} {x.year}"


def _pct_int(p: float) -> int:
    import math

    return int(math.floor(p * 100 + 0.5))


def reason_sentence(decision: str, logistic: float, boosting: float, trained_through: str) -> str:
    """One plain sentence with the reason and the key numbers."""
    a, b = _pct_int(logistic), _pct_int(boosting)
    tail = f"(trained on data up to {_fmt_day(trained_through)})."
    if decision != "Wait":
        low, high = sorted((a, b))
        value = f"{low}%" if low == high else f"{low}\u2013{high}%"
        first = value.split("\u2013")[0].rstrip("%")
        article = "an" if first.startswith("8") or first in {"11", "18"} else "a"
        return f"Both models gave {article} {value} chance of a rise over the next 7 days {tail}"
    prefix = (
        "The models disagreed"
        if (logistic > 0.5 and boosting < 0.5) or (logistic < 0.5 and boosting > 0.5)
        else "At least one model was close to an even chance"
    )
    return (
        f"{prefix}: logistic regression gave {a}% and gradient boosting gave {b}% "
        f"chance of a rise over the next 7 days {tail}"
    )


def data_fingerprint(settings: Settings, db_path: Path) -> str:
    """Hash of the inputs the advice depends on (prices, news, categories, sources, macro, config)."""
    h = hashlib.sha256()
    h.update(f"advice-v{CACHE_VERSION}|{CHAT_DECISION_MARGIN}|{RETRAIN_EVERY_CLOSES}".encode())
    with readonly_session(Path(db_path)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, cols in (
            ("prices", "asset_id, observed_at_utc, granularity, price"),
            ("news_articles", "article_id, primary_category, published_at_utc"),
            ("article_categories", "article_id, category"),
            ("article_sources", "article_id, source_id"),
            ("sources", "source_id, trust_tier"),
            ("macro_observations", "series_id, observation_date, realtime_start, released_at_utc, value"),
        ):
            h.update(table.encode())
            if table not in tables:
                continue
            for row in conn.execute(f"SELECT {cols} FROM {table} ORDER BY {cols}"):
                h.update(repr(tuple(row)).encode())
    for name in ("pipeline.yaml", "event_categories.yaml"):
        p = Path(settings.config_dir) / name
        if p.exists():
            h.update(p.read_bytes())
    return h.hexdigest()[:20]


def _atomic_write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}_{threading.get_ident()}_{uuid.uuid4().hex[:8]}")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _point_in_time_signatures(settings: Settings, asset: str, prep: dict[str, Any]) -> list[str]:
    """Cumulative signature of everything each day's prediction uses.

    Future outcomes are added only on the day their 7-day horizon is reached, matching
    the training rule. Appending later data therefore leaves earlier signatures unchanged.
    """
    h = hashlib.sha256()
    h.update(repr((CACHE_VERSION, asset, CHAT_DECISION_MARGIN, RETRAIN_EVERY_CLOSES,
                   WARMUP_DAYS, MIN_TRAIN_SAMPLES, prep["names"])).encode())
    for name in ("pipeline.yaml", "event_categories.yaml"):
        path = Path(settings.config_dir) / name
        h.update(name.encode())
        if path.exists():
            h.update(path.read_bytes())
    rows = prep["rows"]
    signatures: list[str] = []
    label_idx = 0
    for oi, row in enumerate(rows):
        d = row["date"]
        while label_idx < oi and rows[label_idx]["target_end_date"] <= d:
            label = rows[label_idx]
            if label["target_complete"] and label["targets"]["direction_up_7d"] is not None:
                h.update(repr(("label", label["date"], label["target_end_date"],
                               label["targets"]["direction_up_7d"])).encode())
            label_idx += 1
        h.update(repr(("day", d, row["close"], row["features"])).encode())
        signatures.append(h.hexdigest()[:24])
    return signatures


def _refresh_outcome(cached: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Keep the historical prediction and fill in outcomes that have since become known."""
    updated = dict(cached)
    updated["forward_return_pct"] = row["forward_return_pct"]
    updated["outcome_up"] = row["targets"]["direction_up_7d"] if row["target_complete"] else None
    updated["outcome_date"] = row["target_end_date"]
    return updated


def compute_asset_advice(
    settings: Settings,
    asset: str,
    db_path: Path,
    fingerprint: str,
    *,
    cache_dir: Path | None = None,
    max_new: int | None = None,
    progress=None,
    reuse_previous: bool = True,
) -> dict[str, Any]:
    """Compute daily advice for every stored close of one asset, resuming from a checkpoint.

    Returns {"complete": bool, "rows": [...], "done": int, "total": int}.
    """
    import numpy as np

    from invest_edu_kg import walk_forward as wf

    cache_dir = cache_dir or advice_cache_dir(settings)
    ckpt_path = cache_dir / f"checkpoint_{asset}.json"
    prep = wf._prepare_asset(settings, asset, db_path, WARMUP_DAYS, 7, MIN_TRAIN_SAMPLES)
    rows = prep["rows"]
    x = prep["x_all"]
    n = len(rows)

    signatures = _point_in_time_signatures(settings, asset, prep)
    sig_by_date = {r["date"]: signatures[i] for i, r in enumerate(rows)}
    done: dict[str, dict[str, Any]] = {}

    def collect(candidates: list[dict[str, Any]], same_snapshot: bool) -> None:
        for cached in candidates:
            d = cached.get("date")
            sig = cached.get("input_signature")
            if d not in sig_by_date:
                continue
            if (sig is not None and sig == sig_by_date[d]) or (sig is None and same_snapshot):
                done[d] = cached

    if reuse_previous:
        previous = _read_json(_result_path(cache_dir))
        if isinstance(previous, dict) and previous.get("version") == CACHE_VERSION:
            _normalize_cached_history(previous)
            collect((previous.get("assets") or {}).get(asset, []), previous.get("fingerprint") == fingerprint)
        ckpt = _read_json(ckpt_path)
        if isinstance(ckpt, dict):
            collect(_normalize_cached_rows(ckpt.get("rows", [])), ckpt.get("fingerprint") == fingerprint)
    for i, row in enumerate(rows):
        d = row["date"]
        if d in done:
            done[d] = _refresh_outcome(done[d], row)
            done[d]["input_signature"] = signatures[i]

    import sklearn.ensemble  # noqa: F401
    import sklearn.linear_model  # noqa: F401
    from threadpoolctl import threadpool_limits

    first_day = date.fromisoformat(rows[0]["date"]) if rows else None
    new_since_save = 0
    computed_now = 0
    out_rows: list[dict[str, Any]] = []
    with threadpool_limits(limits=1):
        for oi, row in enumerate(rows):
            d = row["date"]
            if d in done:
                out_rows.append(done[d])
                continue
            if max_new is not None and computed_now >= max_new:
                _atomic_write(ckpt_path, {"fingerprint": fingerprint, "asset": asset, "rows": out_rows})
                return {"complete": False, "rows": out_rows, "done": len(out_rows), "total": n}
            rec: dict[str, Any] = {
                "date": d,
                "close": row["close"],
                "input_signature": signatures[oi],
                "forward_return_pct": row["forward_return_pct"],
                "outcome_up": row["targets"]["direction_up_7d"] if row["target_complete"] else None,
                "outcome_date": row["target_end_date"],
            }
            train_idx = np.array(
                [
                    j
                    for j in range(oi)
                    if rows[j]["target_complete"]
                    and rows[j]["target_end_date"] <= d
                    and rows[j]["targets"]["direction_up_7d"] is not None
                ],
                dtype=int,
            )
            warmed = first_day is not None and date.fromisoformat(d) >= first_day + timedelta(days=WARMUP_DAYS)
            if len(train_idx) < MIN_TRAIN_SAMPLES or not warmed:
                rec.update({"advice": None, "probabilities": None, "train_size": int(len(train_idx)), "trained_through": None})
            else:
                y = np.array([rows[j]["targets"]["direction_up_7d"] for j in train_idx], dtype=int)
                probs: dict[str, float] = {}
                for name in ("logistic_l2", "hist_gb_shallow"):
                    p, _, _ = wf._fit_predict(name, x[train_idx], y, x[oi : oi + 1])
                    probs[name] = float(wf._r(float(p[0])))
                decision = classify_probabilities(probs["logistic_l2"], probs["hist_gb_shallow"])
                trained_through = max(rows[j]["target_end_date"] for j in train_idx)
                rec.update(
                    {
                        "advice": decision,
                        "probabilities": probs,
                        "train_size": int(len(train_idx)),
                        "trained_through": trained_through,
                        "reason": reason_sentence(decision, probs["logistic_l2"], probs["hist_gb_shallow"], d),
                    }
                )
            out_rows.append(rec)
            computed_now += 1
            new_since_save += 1
            if new_since_save >= CHECKPOINT_EVERY:
                _atomic_write(ckpt_path, {"fingerprint": fingerprint, "asset": asset, "rows": out_rows})
                new_since_save = 0
                if progress:
                    progress(asset, len(out_rows), n)
    _atomic_write(ckpt_path, {"fingerprint": fingerprint, "asset": asset, "rows": out_rows})
    return {"complete": True, "rows": out_rows, "done": n, "total": n}


# --------------------------------------------------------------------------- track record


def _months_before(d: date, months: int) -> date:
    y, m = d.year, d.month - months
    while m <= 0:
        m += 12
        y -= 1
    import calendar

    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _max_drawdown(values: list[float]) -> float:
    peak = values[0] if values else START_VALUE
    worst = 0.0
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            worst = min(worst, v / peak - 1.0)
    return worst * 100.0


def simulate_follow_advice(rows: list[dict[str, Any]], start_idx: int, end_idx: int) -> dict[str, Any]:
    """Follow-advice equity from rows[start_idx] to rows[end_idx] (inclusive), starting in cash.

    The advice of rows[k] sets the position held from the close of rows[k+1] to the close of
    rows[k+2]... i.e. a change decided at D is executed at the next close D+1.
    """
    closes = [float(r["close"]) for r in rows]
    equity = START_VALUE
    curve = [{"date": rows[start_idx]["date"], "value": round(equity, 2)}]
    position = 0
    changes = 0
    days_in_asset = 0
    for t in range(start_idx + 1, end_idx + 1):
        # Position held over (t-1, t] was set at close t-1 by the advice of close t-2.
        # Advice given before the period start is not used: the period starts in cash.
        if t - 2 >= start_idx:
            adv = rows[t - 2].get("advice")
            new_pos = 1 if adv == "Buy" else 0 if adv == "Sell" else position
            if new_pos != position:
                changes += 1
                equity *= 1.0 - TRANSACTION_COST
            position = new_pos
        if position:
            equity *= closes[t] / closes[t - 1]
            days_in_asset += 1
        curve.append({"date": rows[t]["date"], "value": round(equity, 2)})
    bh_curve = [
        {"date": rows[t]["date"], "value": round(START_VALUE * closes[t] / closes[start_idx], 2)}
        for t in range(start_idx, end_idx + 1)
    ]
    values = [p["value"] for p in curve]
    bh_values = [p["value"] for p in bh_curve]
    return {
        "follow_advice": {
            "total_return_pct": round((values[-1] / START_VALUE - 1.0) * 100.0, 2),
            "final_value": round(values[-1], 2),
            "max_drawdown_pct": round(_max_drawdown(values), 2),
            "position_changes": changes,
            "days_holding_asset": days_in_asset,
        },
        "buy_and_hold": {
            "total_return_pct": round((bh_values[-1] / START_VALUE - 1.0) * 100.0, 2),
            "final_value": round(bh_values[-1], 2),
            "max_drawdown_pct": round(_max_drawdown(bh_values), 2),
        },
        "curve": curve,
        "buy_and_hold_curve": bh_curve,
    }


def _window_stats(rows: list[dict[str, Any]], start: str | None) -> dict[str, Any]:
    idx = [i for i, r in enumerate(rows) if start is None or r["date"] >= start]
    # Skip the warm-up closes before the first advice, so the comparison starts when advice exists.
    idx = [i for i in idx if rows[i].get("advice")] or idx
    if not idx:
        return {"available": False}
    s, e = idx[0], idx[-1]
    period_rows = rows[s : e + 1]
    advised = [r for r in period_rows if r.get("advice")]
    counts = {k: sum(1 for r in advised if r["advice"] == k) for k in ("Buy", "Sell", "Wait")}
    scored = [r for r in advised if r.get("outcome_up") is not None]
    buy = [r for r in scored if r["advice"] == "Buy"]
    sell = [r for r in scored if r["advice"] == "Sell"]
    hits = sum(1 for r in buy if r["outcome_up"] == 1) + sum(1 for r in sell if r["outcome_up"] == 0)

    def _avg(lst):
        vals = [r["forward_return_pct"] for r in lst if r.get("forward_return_pct") is not None]
        return round(sum(vals) / len(vals), 3) if vals else None

    sim = simulate_follow_advice(rows, s, e)
    diff = round(sim["follow_advice"]["total_return_pct"] - sim["buy_and_hold"]["total_return_pct"], 2)
    return {
        "available": True,
        "start_date": rows[s]["date"],
        "end_date": rows[e]["date"],
        "advice_days": len(advised),
        "counts": counts,
        "scored_days": len(buy) + len(sell),
        "hits": hits,
        "hit_rate_pct": round(hits / (len(buy) + len(sell)) * 100.0, 1) if (buy or sell) else None,
        "buy_scored": len(buy),
        "buy_hit_rate_pct": round(sum(1 for r in buy if r["outcome_up"] == 1) / len(buy) * 100.0, 1) if buy else None,
        "sell_scored": len(sell),
        "sell_hit_rate_pct": round(sum(1 for r in sell if r["outcome_up"] == 0) / len(sell) * 100.0, 1) if sell else None,
        "avg_7d_return_after_buy_pct": _avg(buy),
        "avg_7d_return_after_sell_pct": _avg(sell),
        "avg_7d_return_after_wait_pct": _avg([r for r in scored if r["advice"] == "Wait"]),
        **sim,
        "difference_pp": diff,
    }


def verdict_sentence(name: str, stats: dict[str, Any], label: str) -> str:
    if not stats.get("available"):
        return f"There is not enough history to score the {name} advice for {label.lower()}."
    diff = stats["difference_pp"]
    fa = stats["follow_advice"]["total_return_pct"]
    bh = stats["buy_and_hold"]["total_return_pct"]
    period = "over the full history" if label == "Full history" else f"over the {label.lower()}"
    if abs(diff) < 0.005:
        return f"For {name}, following the advice would have matched buy & hold {period} ({fa:+.1f}% vs {bh:+.1f}%)."
    word = "beaten" if diff > 0 else "underperformed"
    return (
        f"For {name}, following the advice would have {word} buy & hold by {abs(diff):.1f} pp {period} "
        f"({fa:+.1f}% vs {bh:+.1f}%)."
    )


def build_track_record(asset: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    name = ASSET_NAMES[asset]
    if not rows:
        return {"asset_id": asset, "available": False}
    last = date.fromisoformat(rows[-1]["date"])
    windows: dict[str, Any] = {}
    for key, label, months in WINDOWS:
        start = None if months is None else (_months_before(last, months) + timedelta(days=1)).isoformat()
        st = _window_stats(rows, start)
        st["label"] = label
        st["verdict"] = verdict_sentence(name, st, label)
        windows[key] = st
    return {
        "asset_id": asset,
        "asset_name": name,
        "available": True,
        "history_start": rows[0]["date"],
        "history_end": rows[-1]["date"],
        "windows": windows,
        "verdict": windows["full"]["verdict"],
        "method_note": METHOD_NOTE,
        "strategy_note": STRATEGY_NOTE,
        "start_value": START_VALUE,
        "transaction_cost": TRANSACTION_COST,
        "retrain_every_closes": RETRAIN_EVERY_CLOSES,
    }


# --------------------------------------------------------------------------- cache access


_LOCK = threading.Lock()
_RUNNING: dict[str, threading.Thread] = {}
_MEM: dict[str, tuple[str, dict[str, Any]]] = {}


def _result_path(cache_dir: Path) -> Path:
    return cache_dir / "advice_history.json"


def load_cached(settings: Settings, fingerprint: str | None = None) -> dict[str, Any] | None:
    cache_dir = advice_cache_dir(settings)
    data = _read_json(_result_path(cache_dir))
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return None
    if fingerprint is not None and data.get("fingerprint") != fingerprint:
        return None
    return _normalize_cached_history(data)


def precompute(
    settings: Settings,
    *,
    force: bool = False,
    max_new: int | None = None,
    progress=None,
) -> dict[str, Any]:
    """Compute (or resume) the daily advice history for BTC and XAU and write the cache."""
    db_path = Path(settings.sqlite_path)
    cache_dir = advice_cache_dir(settings)
    cache_dir.mkdir(parents=True, exist_ok=True)
    fp = data_fingerprint(settings, db_path)
    if force:
        for a in ADVICE_ASSETS:
            (cache_dir / f"checkpoint_{a}.json").unlink(missing_ok=True)
    existing = load_cached(settings, fp)
    if existing is not None and not force:
        return {"status": "ready", "fingerprint": fp, "cached": True}

    assets: dict[str, Any] = {}
    complete = True
    for asset in ADVICE_ASSETS:
        res = compute_asset_advice(
            settings, asset, db_path, fp, cache_dir=cache_dir, max_new=max_new, progress=progress,
            reuse_previous=not force,
        )
        complete = complete and res["complete"]
        assets[asset] = res
    if not complete:
        return {
            "status": "partial",
            "fingerprint": fp,
            "progress": {a: {"done": r["done"], "total": r["total"]} for a, r in assets.items()},
        }
    # The inputs may have changed while computing (for example the scheduled backfill).
    fp_after = data_fingerprint(settings, db_path)
    payload = {
        "version": CACHE_VERSION,
        "fingerprint": fp_after if fp_after == fp else fp,
        "assets": {a: r["rows"] for a, r in assets.items()},
        "track_record": {a: build_track_record(a, r["rows"]) for a, r in assets.items()},
    }
    _atomic_write(_result_path(cache_dir), payload)
    for a in ADVICE_ASSETS:
        (cache_dir / f"checkpoint_{a}.json").unlink(missing_ok=True)
    _MEM.clear()
    return {"status": "ready", "fingerprint": fp, "cached": False, "stale_inputs": fp_after != fp}


def prepare_incremental_cache(settings: Settings) -> None:
    """Add point-in-time signatures to an older cache while it still matches the stored data.

    Called before a refresh changes the data, so existing installations can also reuse
    earlier advice instead of retraining the whole history once.
    """
    from invest_edu_kg import walk_forward as wf

    db_path = Path(settings.sqlite_path)
    fp = data_fingerprint(settings, db_path)
    current = load_cached(settings, fp)
    if current is None:
        return
    assets = current.get("assets") or {}
    if all("input_signature" in r for rows in assets.values() for r in rows):
        return
    for asset in ADVICE_ASSETS:
        prep = wf._prepare_asset(settings, asset, db_path, WARMUP_DAYS, 7, MIN_TRAIN_SAMPLES)
        sigs = {r["date"]: sig for r, sig in zip(prep["rows"], _point_in_time_signatures(settings, asset, prep))}
        rows = assets.get(asset, [])
        if any(r["date"] not in sigs for r in rows):
            return
        for r in rows:
            r["input_signature"] = sigs[r["date"]]
    if data_fingerprint(settings, db_path) == fp:
        _atomic_write(_result_path(advice_cache_dir(settings)), current)
        _MEM.clear()


def _start_background(settings: Settings) -> None:
    key = str(advice_cache_dir(settings))
    with _LOCK:
        t = _RUNNING.get(key)
        if t is not None and t.is_alive():
            return

        def run() -> None:
            try:
                # If data changed while computing, continue with the newer snapshot.
                for _ in range(3):
                    result = precompute(settings)
                    if result.get("status") != "ready":
                        break
                    current = data_fingerprint(settings, Path(settings.sqlite_path))
                    if load_cached(settings, current) is not None:
                        break
            except Exception:  # pragma: no cover - background safety
                pass

        t = threading.Thread(target=run, name="advice-precompute", daemon=True)
        _RUNNING[key] = t
        t.start()


def get_history(settings: Settings, *, background: bool = True) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Return (history, meta). Never blocks on model training when background=True."""
    db_path = Path(settings.sqlite_path)
    fp = data_fingerprint(settings, db_path)
    fresh = load_cached(settings, fp)
    if fresh is not None:
        return fresh, {"status": "ready", "stale": False}
    old = load_cached(settings, None)
    if background:
        _start_background(settings)
    if old is not None:
        return old, {"status": "ready", "stale": True}
    return None, {"status": "computing", "stale": False}


def _lookup(rows: list[dict[str, Any]], day: str) -> dict[str, Any] | None:
    dates = [r["date"] for r in rows]
    i = bisect.bisect_right(dates, day) - 1
    return rows[i] if i >= 0 else None


def daily_advice(settings: Settings, start: str | None, end: str | None) -> dict[str, Any]:
    history, meta = get_history(settings)
    out: dict[str, Any] = {"status": meta["status"], "stale": meta["stale"], "method_note": METHOD_NOTE, "days": {}}
    if history is None:
        return out
    assets = history["assets"]
    all_dates = sorted({r["date"] for rows in assets.values() for r in rows})
    if not all_dates:
        return out
    s = start or all_dates[0]
    e = end or all_dates[-1]
    d = date.fromisoformat(s)
    last = date.fromisoformat(e)
    while d <= last:
        key = d.isoformat()
        entry: dict[str, Any] = {}
        for a in ADVICE_ASSETS:
            r = _lookup(assets.get(a, []), key)
            if r is None or not r.get("advice"):
                entry[a] = None
                continue
            entry[a] = {
                "advice": r["advice"],
                "origin_date": r["date"],
                "probabilities": r["probabilities"],
                "train_size": r["train_size"],
                "trained_through": r["trained_through"],
                "reason": r["reason"],
            }
        out["days"][key] = entry
        d += timedelta(days=1)
    return out


def track_record(settings: Settings, asset: str) -> dict[str, Any]:
    history, meta = get_history(settings)
    if history is None:
        return {"status": meta["status"], "stale": False, "asset_id": asset, "available": False}
    tr = dict(history["track_record"].get(asset) or {"asset_id": asset, "available": False})
    tr["status"] = meta["status"]
    tr["stale"] = meta["stale"]
    return tr
