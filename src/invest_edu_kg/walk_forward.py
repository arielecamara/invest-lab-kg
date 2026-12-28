"""Phase 6A: expanding-window weekly walk-forward lab engine (educational benchmark only).

Read-only against the local SQLite database. No network access.

For each asset (XAU, BTC) and each observed daily price date T (information cutoff
T 23:59:59Z), a daily feature row is built using only information available at or before T:

  Price features (observation offsets on the asset's own daily bars):
    ret_5d    = close[T] / close[T-5] - 1
    ret_20d   = close[T] / close[T-20] - 1
    vol_5d    = sample std (ddof=1) of the last 5 daily close-to-close returns ending at T
    vol_20d   = sample std (ddof=1) of the last 20 daily close-to-close returns ending at T
    dist_ma20 = close[T] / mean(close[T-19..T]) - 1
  News features (articles relevant to the asset = articles tagged, via article_categories or
  primary_category, with at least one event category whose relevant_assets include the asset):
    news_count_24h   = relevant articles with published_at_utc in (cutoff - 24h, cutoff]
    news_count_7d    = relevant articles with published_at_utc in (cutoff - 7d, cutoff]
    tier12_share_7d  = share of those 7-day articles whose best trust tier is <= 2 (0.0 if none)
    buildup_ratio_<category> = (count on days T-6..T / 7) / max(count on days T-36..T-7 / 30, 0.0333)
      counted on UTC publication dates, only articles with published_at_utc <= cutoff.
  Macro features (FRED/ALFRED vintages) for CPIAUCSL, DFF, DTWEXBGS:
    only vintages with observation_date <= T, realtime_start <= T and
    (released_at_utc IS NULL OR released_at_utc <= cutoff) and a non-null value are visible.
    For each observation_date the latest visible vintage is used.
    macro_<series>_val = value of the latest visible observation_date
    macro_<series>_chg = that value minus the value of the prior distinct visible observation_date
    Missing values are NaN and imputed with the training-fold median inside each fold.

Targets on (T, T + 7 calendar days], using bars dated T+1..T+7; rows with T + 7d after the
last stored price date are dropped (never partial):
    high_volatility_7d = 1 if any daily abs return (vs the previous bar) in the window
                         >= asset threshold (pipeline.yaml movement_threshold_pct)
    direction_up_7d    = 1 if close of the last bar in the window > close[T]

Walk-forward: origins every step_days calendar days starting at first_date + warmup_days
(the origin bar is the latest bar on or before the scheduled date). Training rows for an
origin T_origin are rows t with t + 7d <= T_origin (strict horizon embargo). Models are fit
inside each fold only. The latest completed fold is reported as latest_7d_holdout and is
included in the aggregate out-of-sample metrics.
"""

from __future__ import annotations

import bisect
import math
import sqlite3
import time
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from invest_edu_kg.config import (
    Settings,
    load_event_categories,
    load_pipeline_config,
    load_settings,
)
from invest_edu_kg.storage.readonly import readonly_session
from invest_edu_kg.timeutil import now_utc, parse_utc

ASSETS = ("XAU", "BTC")
TARGETS = ("high_volatility_7d", "direction_up_7d")
MODELS = ("logistic_l2", "hist_gb_shallow", "naive_baseline")
MACRO_SERIES = ("CPIAUCSL", "DFF", "DTWEXBGS")
HORIZON_DAYS = 7
BASELINE_FLOOR = 0.0333
DEFAULT_THRESHOLDS = {"XAU": 1.5, "BTC": 5.0}
RANDOM_STATE = 42

EDUCATIONAL_DISCLAIMER = (
    "Educational benchmark and learning experiment only. These walk-forward results describe "
    "how simple models scored on past data; they are not financial advice, not a forecast to "
    "act on, and never a trading signal."
)


# --------------------------------------------------------------------------- helpers


def _r(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value):
        return None
    return round(value, digits)


def _thresholds(settings: Settings) -> dict[str, float]:
    out = dict(DEFAULT_THRESHOLDS)
    try:
        cfg = load_pipeline_config(settings.config_dir)
        for asset, spec in (cfg.get("assets") or {}).items():
            if isinstance(spec, dict) and spec.get("movement_threshold_pct") is not None:
                out[str(asset)] = float(spec["movement_threshold_pct"])
    except (OSError, ValueError):
        pass
    return out


def _relevant_categories(settings: Settings, asset: str) -> list[str]:
    try:
        cfg = load_event_categories(settings.config_dir)
    except OSError:
        cfg = {}
    cats = cfg.get("categories") or {}
    rel = sorted(
        c for c, spec in cats.items() if asset in ((spec or {}).get("relevant_assets") or [])
    )
    return rel


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


# --------------------------------------------------------------------------- data loading


def _load_prices(conn: sqlite3.Connection, asset: str) -> tuple[list[date], list[datetime], np.ndarray]:
    rows = conn.execute(
        "SELECT observed_at_utc, price FROM prices WHERE asset_id=? AND granularity='1d' "
        "ORDER BY observed_at_utc",
        (asset,),
    ).fetchall()
    by_date: dict[date, tuple[datetime, float]] = {}
    for r in rows:
        ts = parse_utc(str(r["observed_at_utc"]))
        by_date[ts.date()] = (ts, float(r["price"]))
    dates = sorted(by_date)
    stamps = [by_date[d][0] for d in dates]
    closes = np.array([by_date[d][1] for d in dates], dtype=float)
    return dates, stamps, closes


def _load_articles(conn: sqlite3.Connection) -> list[tuple[datetime, set[str], int | None]]:
    if not _table_exists(conn, "news_articles"):
        return []
    cats: dict[str, set[str]] = {}
    if _table_exists(conn, "article_categories"):
        for r in conn.execute("SELECT article_id, category FROM article_categories"):
            cats.setdefault(str(r["article_id"]), set()).add(str(r["category"]))
    tiers: dict[str, int | None] = {}
    if _table_exists(conn, "article_sources") and _table_exists(conn, "sources"):
        for r in conn.execute(
            "SELECT ars.article_id, MIN(s.trust_tier) AS tier FROM article_sources ars "
            "JOIN sources s ON s.source_id = ars.source_id GROUP BY ars.article_id"
        ):
            tiers[str(r["article_id"])] = None if r["tier"] is None else int(r["tier"])
    out = []
    for r in conn.execute(
        "SELECT article_id, primary_category, published_at_utc FROM news_articles "
        "ORDER BY published_at_utc, article_id"
    ):
        aid = str(r["article_id"])
        c = cats.get(aid) or {str(r["primary_category"])}
        out.append((parse_utc(str(r["published_at_utc"])), set(c), tiers.get(aid)))
    return out


def _load_macro(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {s: [] for s in MACRO_SERIES}
    if not _table_exists(conn, "macro_observations"):
        return out
    for r in conn.execute(
        "SELECT series_id, observation_date, realtime_start, released_at_utc, value "
        "FROM macro_observations WHERE series_id IN ('CPIAUCSL','DFF','DTWEXBGS') "
        "ORDER BY series_id, observation_date, realtime_start"
    ):
        if r["value"] is None:
            continue
        rel = r["released_at_utc"]
        out[str(r["series_id"])].append(
            {
                "obs": date.fromisoformat(str(r["observation_date"])[:10]),
                "rt": date.fromisoformat(str(r["realtime_start"])[:10]),
                "released": parse_utc(str(rel)) if rel else None,
                "value": float(r["value"]),
            }
        )
    return out


def _macro_known(vintages: list[dict[str, Any]], t: date, cutoff: datetime) -> tuple[float, float]:
    latest_vintage: dict[date, dict[str, Any]] = {}
    for v in vintages:
        if v["obs"] > t or v["rt"] > t:
            continue
        if v["released"] is not None and v["released"] > cutoff:
            continue
        prev = latest_vintage.get(v["obs"])
        if prev is None or v["rt"] >= prev["rt"]:
            latest_vintage[v["obs"]] = v
    if not latest_vintage:
        return math.nan, math.nan
    obs_dates = sorted(latest_vintage)
    val = latest_vintage[obs_dates[-1]]["value"]
    chg = val - latest_vintage[obs_dates[-2]]["value"] if len(obs_dates) >= 2 else math.nan
    return val, chg


# --------------------------------------------------------------------------- features


def build_daily_feature_table(
    settings: Settings | None = None,
    *,
    asset: str,
    sqlite_path: str | Path | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Build the daily point-in-time feature table and 7-day targets for one asset.

    Returns {"asset", "feature_names", "threshold_pct", "categories", "rows": [...]} where each
    row has date, cutoff_utc, close, features (dict; None for unavailable), targets (dict;
    None when the 7-day window is incomplete), target_end_date, forward_return_pct and
    max_abs_daily_move_pct. Strictly read-only.
    """
    asset = asset.upper()
    if asset not in ASSETS:
        raise ValueError(f"Unknown asset {asset!r}; expected one of {ASSETS}")
    settings = settings or load_settings()
    if conn is not None:
        return _build_table(conn, settings, asset)
    path = Path(sqlite_path) if sqlite_path is not None else settings.sqlite_path
    with readonly_session(Path(path)) as c:
        return _build_table(c, settings, asset)


def _build_table(conn: sqlite3.Connection, settings: Settings, asset: str) -> dict[str, Any]:
    prev_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        dates, _stamps, closes = _load_prices(conn, asset)
        articles = _load_articles(conn)
        macro = _load_macro(conn)
    finally:
        conn.row_factory = prev_factory

    threshold = _thresholds(settings)[asset]
    categories = _relevant_categories(settings, asset)
    feature_names = [
        "ret_5d", "ret_20d", "vol_5d", "vol_20d", "dist_ma20",
        "news_count_24h", "news_count_7d", "tier12_share_7d",
        *[f"buildup_ratio_{c}" for c in categories],
        *[f"macro_{s}_{k}" for s in MACRO_SERIES for k in ("val", "chg")],
    ]
    n = len(dates)
    if n == 0:
        return {"asset": asset, "feature_names": feature_names, "threshold_pct": threshold,
                "categories": categories, "rows": []}

    cutoffs = [datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=cut_tz()) for d in dates]

    # Price features.
    daily_ret = np.full(n, np.nan)
    if n > 1:
        daily_ret[1:] = closes[1:] / closes[:-1] - 1.0

    def _vol(i: int, k: int) -> float:
        if i - k < 0 or i < 1:
            return math.nan
        window = daily_ret[i - k + 1 : i + 1]
        if len(window) < 2 or np.isnan(window).any():
            return math.nan
        return float(np.std(window, ddof=1))

    # News: relevant articles sorted by publication time.
    rel_set = set(categories)
    rel_articles = [(ts, c, tier) for ts, c, tier in articles if c & rel_set]
    rel_articles.sort(key=lambda x: x[0])
    rel_times = [a[0] for a in rel_articles]
    # Per-category counts by UTC publication date, restricted to published <= cutoff per T.
    cat_by_date: dict[str, dict[date, list[datetime]]] = {c: {} for c in categories}
    for ts, c, _tier in rel_articles:
        for cat in c & rel_set:
            cat_by_date[cat].setdefault(ts.date(), []).append(ts)

    last_date = dates[-1]
    rows: list[dict[str, Any]] = []
    for i, t in enumerate(dates):
        cutoff = cutoffs[i]
        f: dict[str, float] = {}
        f["ret_5d"] = float(closes[i] / closes[i - 5] - 1.0) if i >= 5 else math.nan
        f["ret_20d"] = float(closes[i] / closes[i - 20] - 1.0) if i >= 20 else math.nan
        f["vol_5d"] = _vol(i, 5)
        f["vol_20d"] = _vol(i, 20)
        f["dist_ma20"] = (
            float(closes[i] / np.mean(closes[i - 19 : i + 1]) - 1.0) if i >= 19 else math.nan
        )

        hi = bisect.bisect_right(rel_times, cutoff)
        lo24 = bisect.bisect_right(rel_times, cutoff - timedelta(hours=24))
        lo7 = bisect.bisect_right(rel_times, cutoff - timedelta(days=7))
        f["news_count_24h"] = float(hi - lo24)
        n7 = hi - lo7
        f["news_count_7d"] = float(n7)
        t12 = sum(1 for a in rel_articles[lo7:hi] if a[2] is not None and a[2] <= 2)
        f["tier12_share_7d"] = float(t12 / n7) if n7 else 0.0

        for cat in categories:
            by_day = cat_by_date[cat]

            def _count(day: date) -> int:
                stamps = by_day.get(day)
                if not stamps:
                    return 0
                if day < t:
                    return len(stamps)
                return sum(1 for s in stamps if s <= cutoff)

            b = sum(_count(t - timedelta(days=k)) for k in range(0, 7))
            base = sum(_count(t - timedelta(days=k)) for k in range(7, 37))
            base_avg = base / 30.0
            f[f"buildup_ratio_{cat}"] = (b / 7.0) / max(base_avg, BASELINE_FLOOR)

        for s in MACRO_SERIES:
            val, chg = _macro_known(macro[s], t, cutoff)
            f[f"macro_{s}_val"] = val
            f[f"macro_{s}_chg"] = chg

        # Targets.
        target_end = t + timedelta(days=HORIZON_DAYS)
        targets: dict[str, int | None] = {k: None for k in TARGETS}
        fwd_ret = None
        max_abs = None
        complete = target_end <= last_date
        if complete:
            j_end = bisect.bisect_right(dates, target_end) - 1
            if j_end > i:
                moves = [abs(float(daily_ret[j])) * 100.0 for j in range(i + 1, j_end + 1)]
                max_abs = max(moves)
                fwd_ret = float(closes[j_end] / closes[i] - 1.0) * 100.0
                targets["high_volatility_7d"] = int(max_abs >= threshold - 1e-9)
                targets["direction_up_7d"] = int(closes[j_end] > closes[i])
            else:
                complete = False

        rows.append(
            {
                "date": t.isoformat(),
                "cutoff_utc": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "close": float(closes[i]),
                "features": {k: _r(f[k], 10) for k in feature_names},
                "targets": targets,
                "target_complete": bool(complete and targets["high_volatility_7d"] is not None),
                "target_end_date": target_end.isoformat(),
                "forward_return_pct": _r(fwd_ret),
                "max_abs_daily_move_pct": _r(max_abs),
            }
        )
    return {
        "asset": asset,
        "feature_names": feature_names,
        "threshold_pct": threshold,
        "categories": categories,
        "rows": rows,
    }


def cut_tz():
    from datetime import UTC

    return UTC


# --------------------------------------------------------------------------- models


def _fit_predict(model_name: str, x_tr: np.ndarray, y_tr: np.ndarray, x_te: np.ndarray):
    """Fit one model on the training fold and return (probabilities, classes, fitted_logistic)."""
    classes = np.unique(y_tr)
    if model_name == "naive_baseline" or len(classes) < 2:
        p = float(np.mean(y_tr)) if len(y_tr) else 0.5
        if model_name != "naive_baseline" and len(classes) == 1:
            p = float(classes[0])
        probs = np.full(len(x_te), p)
        return probs, (probs >= 0.5).astype(int), None
    if model_name == "logistic_l2":
        # Same steps as Pipeline([SimpleImputer(median), StandardScaler(),
        # LogisticRegression(C=1.0, max_iter=500, random_state=42)]), applied directly
        # to avoid per-fold Pipeline overhead.
        from sklearn.impute import SimpleImputer
        from sklearn.linear_model import LogisticRegression
        from sklearn.preprocessing import StandardScaler

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            imputer = SimpleImputer(strategy="median", keep_empty_features=True)
            scaler = StandardScaler()
            z_tr = scaler.fit_transform(imputer.fit_transform(x_tr))
            clf = LogisticRegression(C=1.0, max_iter=500, random_state=RANDOM_STATE)
            clf.fit(z_tr, y_tr)
            probs = clf.predict_proba(scaler.transform(imputer.transform(x_te)))[:, 1]
        return probs, (probs >= 0.5).astype(int), clf
    if model_name == "hist_gb_shallow":
        from sklearn.ensemble import HistGradientBoostingClassifier

        clf = HistGradientBoostingClassifier(
            max_depth=2, max_iter=50, min_samples_leaf=10, random_state=RANDOM_STATE
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            clf.fit(x_tr, y_tr)
        probs = clf.predict_proba(x_te)[:, 1]
        return probs, (probs >= 0.5).astype(int), None
    raise ValueError(f"Unknown model {model_name}")


def _metrics(y: np.ndarray, p: np.ndarray, base_p: np.ndarray) -> dict[str, Any]:
    pred = (p >= 0.5).astype(int)
    base_pred = (base_p >= 0.5).astype(int)
    brier = float(np.mean((p - y) ** 2))
    base_brier = float(np.mean((base_p - y) ** 2))
    acc = float(np.mean(pred == y))
    base_acc = float(np.mean(base_pred == y))
    auc = None
    if len(np.unique(y)) >= 2:
        from sklearn.metrics import roc_auc_score

        auc = float(roc_auc_score(y, p))
    return {
        "brier_score": _r(brier),
        "roc_auc": _r(auc),
        "accuracy": _r(acc),
        "accuracy_lift_vs_baseline": _r(acc - base_acc),
        "brier_skill_vs_baseline": _r(1.0 - brier / base_brier) if base_brier > 0 else 0.0,
        "positive_rate": _r(float(np.mean(y))),
        "n_predictions": int(len(y)),
    }


def _feature_importance(x: np.ndarray, y: np.ndarray, names: list[str]) -> list[dict[str, Any]]:
    if len(np.unique(y)) < 2 or len(y) == 0:
        return []
    _p, _c, clf = _fit_predict("logistic_l2", x, y, x[:1])
    if clf is None:
        return []
    coefs = clf.coef_[0]
    out = [
        {
            "feature": names[k],
            "weight": _r(float(coefs[k])),
            "abs_weight": _r(abs(float(coefs[k]))),
            "direction": "positive" if coefs[k] > 0 else ("negative" if coefs[k] < 0 else "zero"),
        }
        for k in range(len(names))
    ]
    out.sort(key=lambda d: (-d["abs_weight"], d["feature"]))
    return out


# --------------------------------------------------------------------------- walk-forward


def _origins(dates: list[date], warmup_days: int, step_days: int) -> list[date]:
    if not dates:
        return []
    sched = dates[0] + timedelta(days=warmup_days)
    out: list[date] = []
    while sched <= dates[-1]:
        idx = bisect.bisect_right(dates, sched) - 1
        if idx >= 0 and dates[idx] >= dates[0] + timedelta(days=warmup_days):
            if not out or dates[idx] != out[-1]:
                out.append(dates[idx])
        sched += timedelta(days=step_days)
    return out


def _prepare_asset(
    settings: Settings,
    asset: str,
    sqlite_path: str | Path | None,
    warmup_days: int,
    step_days: int,
    min_train_samples: int,
) -> dict[str, Any]:
    table = build_daily_feature_table(settings, asset=asset, sqlite_path=sqlite_path)
    rows = table["rows"]
    names = table["feature_names"]
    dates = [date.fromisoformat(r["date"]) for r in rows]
    x_all = np.array(
        [[np.nan if r["features"][k] is None else r["features"][k] for k in names] for r in rows],
        dtype=float,
    ).reshape(len(rows), len(names))
    index_of = {d: i for i, d in enumerate(dates)}
    complete = np.array([r["target_complete"] for r in rows], dtype=bool)
    target_end = [date.fromisoformat(r["target_end_date"]) for r in rows]

    origins = [
        o for o in _origins(dates, warmup_days, step_days) if rows[index_of[o]]["target_complete"]
    ]
    fold_plan: dict[str, tuple[int, np.ndarray]] = {}
    for o in origins:
        train_idx = np.array(
            [j for j in range(len(rows)) if complete[j] and target_end[j] <= o], dtype=int
        )
        if len(train_idx) >= min_train_samples:
            fold_plan[o.isoformat()] = (index_of[o], train_idx)

    return {
        "asset": asset,
        "rows": rows,
        "names": names,
        "x_all": x_all,
        "threshold_pct": table["threshold_pct"],
        "categories": table["categories"],
        "fold_plan": fold_plan,
        "target_end": target_end,
    }


def _evaluate_target(prep: dict[str, Any], target: str) -> dict[str, Any]:
    """Walk-forward evaluation of one target of one asset with all three models."""
    rows = prep["rows"]
    names = prep["names"]
    x_all = prep["x_all"]
    fold_plan = prep["fold_plan"]
    target_end = prep["target_end"]
    y_all = np.array(
        [np.nan if r["targets"][target] is None else r["targets"][target] for r in rows],
        dtype=float,
    )
    folds: list[dict[str, Any]] = []
    preds: dict[str, list[float]] = {m: [] for m in MODELS}
    actuals: list[int] = []
    last_train: tuple[np.ndarray, np.ndarray] | None = None
    for o_iso, (oi, train_idx) in fold_plan.items():
        y_tr = y_all[train_idx].astype(int)
        x_tr = x_all[train_idx]
        x_te = x_all[oi : oi + 1]
        fold_preds: dict[str, Any] = {}
        for m in MODELS:
            p, c, _ = _fit_predict(m, x_tr, y_tr, x_te)
            fold_preds[m] = {"probability": _r(float(p[0])), "predicted_class": int(c[0])}
            preds[m].append(float(p[0]))
        actual = int(y_all[oi])
        actuals.append(actual)
        row = rows[oi]
        folds.append(
            {
                "fold_index": len(folds),
                "origin_date": o_iso,
                "target_end_date": row["target_end_date"],
                "train_size": int(len(train_idx)),
                "train_last_target_end_date": max(target_end[j] for j in train_idx).isoformat(),
                "train_positive_rate": _r(float(np.mean(y_tr))),
                "actual": actual,
                "forward_return_pct": row["forward_return_pct"],
                "max_abs_daily_move_pct": row["max_abs_daily_move_pct"],
                "predictions": fold_preds,
            }
        )
        last_train = (x_tr, y_tr)

    y = np.array(actuals, dtype=float)
    base_p = np.array(preds["naive_baseline"], dtype=float)
    models_out: dict[str, Any] = {}
    for m in MODELS:
        if len(y) == 0:
            models_out[m] = {
                k: None
                for k in (
                    "brier_score", "roc_auc", "accuracy", "accuracy_lift_vs_baseline",
                    "brier_skill_vs_baseline", "positive_rate",
                )
            }
            models_out[m]["n_predictions"] = 0
        else:
            models_out[m] = _metrics(y, np.array(preds[m], dtype=float), base_p)
        models_out[m]["n_folds"] = len(folds)

    holdout = None
    if folds:
        lf = folds[-1]
        holdout = {
            "fold_index": lf["fold_index"],
            "origin_date": lf["origin_date"],
            "target_end_date": lf["target_end_date"],
            "train_size": lf["train_size"],
            "actual_outcome": lf["actual"],
            "forward_return_pct": lf["forward_return_pct"],
            "max_abs_daily_move_pct": lf["max_abs_daily_move_pct"],
            "predictions": lf["predictions"],
            "is_final_fold": True,
            "included_in_aggregate_metrics": True,
        }
    importance = _feature_importance(*last_train, names) if last_train else []
    return {
        "target": target,
        "definition": (
            f"1 if any daily absolute close-to-close return in (T, T+7d] >= {prep['threshold_pct']}% "
            "(threshold from config/pipeline.yaml movement_threshold_pct)"
            if target == "high_volatility_7d"
            else "1 if the close of the last bar in (T, T+7d] is above close[T]"
        ),
        "n_folds": len(folds),
        "n_predictions": len(folds),
        "positive_rate": _r(float(np.mean(y))) if len(y) else None,
        "models": models_out,
        "folds": folds,
        "latest_7d_holdout": holdout,
        "feature_importance": importance,
        "feature_importance_source": "logistic_l2 fitted on the training window of the latest fold",
    }


def _evaluate_job(job: tuple[dict[str, Any], str]) -> dict[str, Any]:
    return _evaluate_target(job[0], job[1])


def _run_jobs(jobs: list[tuple[dict[str, Any], str]], parallel: bool) -> list[dict[str, Any]]:
    """Evaluate independent (asset, target) jobs, in worker processes when safe."""
    if parallel and len(jobs) > 1:
        try:
            import multiprocessing as mp
            from concurrent.futures import ProcessPoolExecutor

            if "fork" in mp.get_all_start_methods():
                ctx = mp.get_context("fork")
                with ProcessPoolExecutor(max_workers=len(jobs), mp_context=ctx) as ex:
                    return list(ex.map(_evaluate_job, jobs))
        except Exception:  # pragma: no cover - fall back to sequential evaluation
            pass
    return [_evaluate_job(j) for j in jobs]


def run_walk_forward(
    settings: Settings | None = None,
    *,
    asset: str = "ALL",
    sqlite_path: str | Path | None = None,
    warmup_days: int = 90,
    step_days: int = 7,
    min_train_samples: int = 60,
) -> dict[str, Any]:
    """Run the expanding-window weekly walk-forward evaluation (read-only, deterministic)."""
    started = time.perf_counter()
    settings = settings or load_settings()
    asset_key = (asset or "ALL").upper()
    if asset_key == "ALL":
        assets = list(ASSETS)
    elif asset_key in ASSETS:
        assets = [asset_key]
    else:
        raise ValueError(f"Unknown asset {asset!r}; expected XAU, BTC or ALL")
    if warmup_days < 0 or step_days < 1:
        raise ValueError("warmup_days must be >= 0 and step_days must be >= 1")

    preps = {
        a: _prepare_asset(settings, a, sqlite_path, warmup_days, step_days, min_train_samples)
        for a in assets
    }
    jobs = [(preps[a], t) for a in assets for t in TARGETS]
    # Worker processes keep the numeric libraries single-threaded (thread oversubscription
    # on small folds is much slower) and evaluate the independent jobs concurrently.
    try:
        from threadpoolctl import threadpool_limits
    except ImportError:  # pragma: no cover
        threadpool_limits = None
    if threadpool_limits is not None:
        with threadpool_limits(limits=1):
            outputs = _run_jobs(jobs, parallel=len(assets) > 1 or len(TARGETS) > 1)
    else:  # pragma: no cover
        outputs = _run_jobs(jobs, parallel=False)
    results: dict[str, Any] = {}
    for (prep, target), out in zip(jobs, outputs):
        a = prep["asset"]
        rows = prep["rows"]
        if a not in results:
            results[a] = {
                "asset": a,
                "threshold_pct": prep["threshold_pct"],
                "n_price_bars": len(rows),
                "first_price_date": rows[0]["date"] if rows else None,
                "last_price_date": rows[-1]["date"] if rows else None,
                "feature_names": prep["names"],
                "relevant_categories": prep["categories"],
                "targets": {},
            }
        results[a]["targets"][target] = out
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return {
        "engine": "walk_forward_lab_v1",
        "asset_requested": asset_key,
        "generated_at_utc": now_utc(),
        "execution_time_ms": round(elapsed_ms, 1),
        "educational_disclaimer": EDUCATIONAL_DISCLAIMER,
        "methodology": {
            "validation": "expanding-window weekly walk-forward",
            "warmup_days": warmup_days,
            "step_days": step_days,
            "min_train_samples": min_train_samples,
            "horizon_days": HORIZON_DAYS,
            "origin_rule": "scheduled dates = first price date + warmup_days + k*step_days; origin bar = latest bar on or before the scheduled date",
            "information_cutoff": "T 23:59:59Z; every feature uses only data available at or before the cutoff",
            "embargo": "training rows t must satisfy t + 7 calendar days <= origin date, so no training target window overlaps the forecast window",
            "targets": {
                "high_volatility_7d": "any daily absolute return in (T, T+7d] >= asset threshold (XAU 1.5%, BTC 5.0% by default)",
                "direction_up_7d": "close at the last bar in (T, T+7d] > close[T]",
            },
            "models": {
                "logistic_l2": "median imputation + StandardScaler + LogisticRegression(C=1.0, max_iter=500, random_state=42), fitted per fold",
                "hist_gb_shallow": "HistGradientBoostingClassifier(max_depth=2, max_iter=50, min_samples_leaf=10, random_state=42), fitted per fold",
                "naive_baseline": "training-window positive prevalence as probability; majority class (prevalence >= 0.5)",
            },
            "metrics": "aggregated over all out-of-sample weekly folds, including latest_7d_holdout (the final fold); class threshold 0.5; roc_auc is null when outcomes have one class",
            "macro_point_in_time": "ALFRED vintages with observation_date <= T, realtime_start <= T and released_at_utc <= cutoff",
            "buildup_ratio": "daily average category volume on days T-6..T divided by max(daily average on days T-36..T-7, 0.0333)",
        },
        "assets": results,
    }
