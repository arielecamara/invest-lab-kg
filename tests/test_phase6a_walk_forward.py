"""Phase 6A tests: walk-forward lab engine (features, targets, embargo, anti-leakage, CLI).

All databases are temporary copies or synthetic databases under pytest's tmp_path.
No network access.
"""

from __future__ import annotations

import json
import math
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from invest_edu_kg.config import find_project_root, load_settings
from invest_edu_kg.storage.db import init_db
from invest_edu_kg.walk_forward import (
    MODELS,
    TARGETS,
    _metrics,
    build_daily_feature_table,
    run_walk_forward,
)

ROOT = find_project_root()
REAL_DB = ROOT / "data" / "sqlite" / "invest_edu.db"


def make_settings(tmp_path: Path):
    data = tmp_path / "data"
    base = load_settings(ROOT)
    return replace(
        base,
        data_dir=data,
        sqlite_path=data / "sqlite" / "invest_edu.db",
        cache_dir=data / "cache",
        graph_path=data / "graph" / "kg.json",
        neo4j_export_dir=data / "exports" / "neo4j",
        fred_api_key=None,
        coingecko_demo_api_key=None,
    )


def _seed_source(conn, sid, stype, tier=None):
    conn.execute(
        "INSERT OR IGNORE INTO sources (source_id, source_type, publisher, trust_tier, title, url, retrieved_at_utc) "
        "VALUES (?, ?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')",
        (sid, stype, sid, tier, sid, f"https://example.org/{sid}"),
    )


def build_synth_db(path: Path, *, days: int = 240, mode: str = "mixed", start: date = date(2025, 1, 1)) -> None:
    """Synthetic BTC/XAU daily prices, news and macro vintages."""
    path.parent.mkdir(parents=True, exist_ok=True)
    init_db(path)
    rng = np.random.default_rng(7)
    conn = sqlite3.connect(path)
    try:
        for aid, name, cls, src in (("BTC", "Bitcoin", "crypto", "src_px"), ("XAU", "Gold", "commodity", "src_px")):
            conn.execute(
                "INSERT OR IGNORE INTO assets (asset_id, name, asset_class, quote_currency, price_source) VALUES (?,?,?,?,?)",
                (aid, name, cls, "USD", src),
            )
        _seed_source(conn, "src_px", "price_provider")
        _seed_source(conn, "src_fred", "macro_provider")
        _seed_source(conn, "src_t1", "news_article", 1)
        _seed_source(conn, "src_t3", "news_article", 3)
        for aid, base, scale in (("BTC", 50000.0, 0.03), ("XAU", 2500.0, 0.01)):
            px = base
            for i in range(days):
                d = start + timedelta(days=i)
                if mode == "flat":
                    px = base * (1.0 + 0.0005 * i)
                elif mode == "up":
                    px = base * (1.01 ** i)
                else:
                    px = px * math.exp(rng.normal(0, scale))
                conn.execute(
                    "INSERT INTO prices (asset_id, observed_at_utc, granularity, price, currency, source_id, ingested_at_utc) "
                    "VALUES (?, ?, '1d', ?, 'USD', 'src_px', '2026-01-01T00:00:00Z')",
                    (aid, f"{d.isoformat()}T23:59:59Z", float(px)),
                )
        cats = ["central_banks_rates", "inflation", "geopolitics", "crypto_regulation", "etfs_institutional", "hacks_incidents"]
        n = 0
        for i in range(days):
            d = start + timedelta(days=i)
            for k in range(int(rng.integers(0, 4))):
                n += 1
                aid = f"na_{n:06d}"
                cat = cats[(i + k) % len(cats)]
                hour = int(rng.integers(0, 23))
                pub = f"{d.isoformat()}T{hour:02d}:15:00Z"
                tier_src = "src_t1" if (n % 3) else "src_t3"
                conn.execute(
                    "INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc) "
                    "VALUES (?, ?, ?, ?, ?, 'test', '2026-01-01T00:00:00Z')",
                    (aid, f"Article {n}", cat, pub, f"https://example.org/{aid}"),
                )
                conn.execute("INSERT INTO article_categories (article_id, category) VALUES (?, ?)", (aid, cat))
                conn.execute("INSERT INTO article_sources (article_id, source_id) VALUES (?, ?)", (aid, tier_src))
        for i in range(days):
            d = start + timedelta(days=i)
            for sid, val in (("DFF", 4.0 + 0.01 * (i // 30)), ("DTWEXBGS", 120.0 + math.sin(i / 9.0))):
                rt = d + timedelta(days=1)
                conn.execute(
                    "INSERT INTO macro_observations (macro_id, series_id, name, observation_date, realtime_start, realtime_end, "
                    "observed_at_utc, released_at_utc, release_estimated, value, unit, source_id, ingested_at_utc) "
                    "VALUES (?, ?, ?, ?, ?, '9999-12-31', ?, ?, 0, ?, 'x', 'src_fred', '2026-01-01T00:00:00Z')",
                    (f"mo_{sid}_{d:%Y%m%d}", sid, sid, d.isoformat(), rt.isoformat(), f"{d.isoformat()}T00:00:00Z",
                     f"{rt.isoformat()}T00:00:00Z", float(val)),
                )
        for m in range(8):
            obs = date(start.year, start.month, 1) + timedelta(days=31 * m)
            obs = obs.replace(day=1)
            rt = obs + timedelta(days=43)
            conn.execute(
                "INSERT INTO macro_observations (macro_id, series_id, name, observation_date, realtime_start, realtime_end, "
                "observed_at_utc, released_at_utc, release_estimated, value, unit, source_id, ingested_at_utc) "
                "VALUES (?, 'CPIAUCSL', 'CPI', ?, ?, '9999-12-31', ?, ?, 0, ?, 'index', 'src_fred', '2026-01-01T00:00:00Z')",
                (f"mo_CPI_{obs:%Y%m%d}", obs.isoformat(), rt.isoformat(), f"{obs.isoformat()}T00:00:00Z",
                 f"{rt.isoformat()}T00:00:00Z", 300.0 + m),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def synth(tmp_path: Path):
    s = make_settings(tmp_path)
    build_synth_db(s.sqlite_path)
    return s


def _strip_volatile(payload: dict) -> dict:
    out = json.loads(json.dumps(payload))
    out.pop("generated_at_utc", None)
    out.pop("execution_time_ms", None)
    return out


def _rows_until(table: dict, t: str) -> list[dict]:
    """Feature rows (inputs only, no targets) for dates <= t."""
    return [
        {k: r[k] for k in ("date", "cutoff_utc", "close", "features")}
        for r in table["rows"]
        if r["date"] <= t
    ]


# --------------------------------------------------------------------------- features


def test_feature_table_structure_and_price_features(synth) -> None:
    tb = build_daily_feature_table(synth, asset="BTC")
    names = tb["feature_names"]
    for f in ("ret_5d", "ret_20d", "vol_5d", "vol_20d", "dist_ma20", "news_count_24h", "news_count_7d", "tier12_share_7d"):
        assert f in names
    assert "buildup_ratio_crypto_regulation" in names
    for s in ("CPIAUCSL", "DFF", "DTWEXBGS"):
        assert f"macro_{s}_val" in names and f"macro_{s}_chg" in names
    rows = tb["rows"]
    assert len(rows) == 240
    closes = [r["close"] for r in rows]
    i = 50
    assert rows[i]["features"]["ret_5d"] == pytest.approx(closes[i] / closes[i - 5] - 1, abs=1e-9)
    assert rows[i]["features"]["ret_20d"] == pytest.approx(closes[i] / closes[i - 20] - 1, abs=1e-9)
    rets = [closes[j] / closes[j - 1] - 1 for j in range(i - 4, i + 1)]
    assert rows[i]["features"]["vol_5d"] == pytest.approx(float(np.std(rets, ddof=1)), abs=1e-9)
    assert rows[i]["features"]["dist_ma20"] == pytest.approx(closes[i] / np.mean(closes[i - 19 : i + 1]) - 1, abs=1e-9)
    assert rows[0]["features"]["ret_5d"] is None
    assert rows[i]["cutoff_utc"].endswith("T23:59:59Z")
    xau = build_daily_feature_table(synth, asset="XAU")
    assert "buildup_ratio_crypto_regulation" not in xau["feature_names"]
    assert xau["threshold_pct"] == 1.5 and tb["threshold_pct"] == 5.0


def test_targets_use_only_next_7_days_and_skip_partial_tail(synth) -> None:
    tb = build_daily_feature_table(synth, asset="BTC")
    rows = tb["rows"]
    dates = [date.fromisoformat(r["date"]) for r in rows]
    closes = [r["close"] for r in rows]
    last = dates[-1]
    for i, r in enumerate(rows):
        end = dates[i] + timedelta(days=7)
        if end > last:
            assert r["target_complete"] is False
            assert r["targets"]["high_volatility_7d"] is None
            continue
        idx = [j for j in range(i + 1, len(rows)) if dates[j] <= end]
        moves = [abs(closes[j] / closes[j - 1] - 1) * 100 for j in idx]
        assert r["targets"]["high_volatility_7d"] == int(max(moves) >= 5.0 - 1e-9)
        assert r["targets"]["direction_up_7d"] == int(closes[idx[-1]] > closes[i])
        assert r["target_end_date"] == end.isoformat()


def test_alfred_realtime_start_after_t_is_excluded(synth) -> None:
    t = "2025-05-01"
    before = build_daily_feature_table(synth, asset="XAU")
    row_before = next(r for r in before["rows"] if r["date"] == t)
    conn = sqlite3.connect(synth.sqlite_path)
    # Observation dated before T, but only published (realtime_start) after T: must not leak.
    conn.execute(
        "INSERT INTO macro_observations (macro_id, series_id, name, observation_date, realtime_start, realtime_end, "
        "observed_at_utc, released_at_utc, release_estimated, value, unit, source_id, ingested_at_utc) "
        "VALUES ('mo_future_vintage', 'DFF', 'DFF', '2025-04-28', '2025-05-20', '9999-12-31', "
        "'2025-04-30T00:00:00Z', '2025-05-21T00:00:00Z', 0, 99.0, 'percent', 'src_fred', '2026-01-01T00:00:00Z')"
    )
    # Released after the T cutoff even though realtime_start <= T: must not leak either.
    conn.execute(
        "INSERT INTO macro_observations (macro_id, series_id, name, observation_date, realtime_start, realtime_end, "
        "observed_at_utc, released_at_utc, release_estimated, value, unit, source_id, ingested_at_utc) "
        "VALUES ('mo_late_release', 'DTWEXBGS', 'USD', '2025-04-27', '2025-04-30', '9999-12-31', "
        "'2025-04-29T00:00:00Z', '2025-05-03T00:00:00Z', 0, 999.0, 'index', 'src_fred', '2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    after = build_daily_feature_table(synth, asset="XAU")
    row_after = next(r for r in after["rows"] if r["date"] == t)
    assert row_after["features"] == row_before["features"]
    assert row_after["features"]["macro_DFF_val"] != 99.0
    assert row_after["features"]["macro_DTWEXBGS_val"] != 999.0
    later = next(r for r in after["rows"] if r["date"] == "2025-05-25")
    assert later["features"]["macro_DFF_val"] is not None


# --------------------------------------------------------------------------- anti-leakage


def _mutate_future(path: Path, t: str) -> None:
    conn = sqlite3.connect(path)
    nxt = (date.fromisoformat(t) + timedelta(days=1)).isoformat()
    conn.execute(
        "UPDATE prices SET price = price * (1.0 + 0.3 * ((price_id % 5) - 2)) WHERE substr(observed_at_utc, 1, 10) >= ?",
        (nxt,),
    )
    conn.execute(
        "UPDATE news_articles SET published_at_utc = substr(published_at_utc, 1, 11) || '22:45:00Z', primary_category = 'inflation' "
        "WHERE substr(published_at_utc, 1, 10) >= ?",
        (nxt,),
    )
    conn.execute(
        "DELETE FROM news_articles WHERE article_id IN (SELECT article_id FROM news_articles "
        "WHERE substr(published_at_utc, 1, 10) >= ? LIMIT 5)",
        (nxt,),
    )
    conn.execute(
        "UPDATE macro_observations SET value = value * 3.0 + 7.0 WHERE realtime_start >= ? OR observation_date >= ?",
        (nxt, nxt),
    )
    conn.execute(
        "INSERT INTO news_articles (article_id, title, primary_category, published_at_utc, url, classifier, ingested_at_utc) "
        "VALUES ('na_future_extra', 'Future hack', 'hacks_incidents', ?, 'https://example.org/f', 'test', '2026-01-01T00:00:00Z')",
        (f"{nxt}T10:00:00Z",),
    )
    conn.commit()
    conn.close()


@pytest.mark.parametrize("asset", ["XAU", "BTC"])
def test_future_mutation_does_not_change_features_or_predictions(synth, asset) -> None:
    base = run_walk_forward(synth, asset=asset, warmup_days=60, min_train_samples=20)
    folds = base["assets"][asset]["targets"]["direction_up_7d"]["folds"]
    assert len(folds) >= 4
    origin = folds[len(folds) // 2]["origin_date"]

    table_before = build_daily_feature_table(synth, asset=asset)
    _mutate_future(synth.sqlite_path, origin)
    table_after = build_daily_feature_table(synth, asset=asset)
    assert json.dumps(_rows_until(table_before, origin), sort_keys=True) == json.dumps(
        _rows_until(table_after, origin), sort_keys=True
    )

    after = run_walk_forward(synth, asset=asset, warmup_days=60, min_train_samples=20)
    for target in TARGETS:
        # Training-side fields only: outcomes after the origin may legitimately change.
        keys = ("fold_index", "origin_date", "train_size", "train_last_target_end_date",
                "train_positive_rate", "predictions")
        fb = [{k: f[k] for k in keys}
              for f in base["assets"][asset]["targets"][target]["folds"] if f["origin_date"] <= origin]
        fa = [{k: f[k] for k in keys}
              for f in after["assets"][asset]["targets"][target]["folds"] if f["origin_date"] <= origin]
        assert fb and json.dumps(fb, sort_keys=True) == json.dumps(fa, sort_keys=True)
    # Sanity: the mutation did change something after the origin.
    assert json.dumps(table_before["rows"], sort_keys=True) != json.dumps(table_after["rows"], sort_keys=True)


# --------------------------------------------------------------------------- walk-forward output


def test_payload_structure_models_targets_and_embargo(synth) -> None:
    res = run_walk_forward(synth, asset="ALL")
    assert res["asset_requested"] == "ALL"
    assert set(res["assets"]) == {"XAU", "BTC"}
    disc = res["educational_disclaimer"].lower()
    assert "educational" in disc and "never a trading signal" in disc
    assert res["generated_at_utc"].endswith("Z")
    assert isinstance(res["execution_time_ms"], float)
    assert "embargo" in res["methodology"]
    for asset, ar in res["assets"].items():
        assert set(ar["targets"]) == set(TARGETS)
        for target, tr in ar["targets"].items():
            assert set(tr["models"]) == set(MODELS)
            assert tr["n_folds"] >= 5
            for m in MODELS:
                mm = tr["models"][m]
                for k in ("brier_score", "roc_auc", "accuracy", "accuracy_lift_vs_baseline",
                          "brier_skill_vs_baseline", "positive_rate", "n_folds", "n_predictions"):
                    assert k in mm
                assert 0.0 <= mm["brier_score"] <= 1.0
            assert tr["models"]["naive_baseline"]["accuracy_lift_vs_baseline"] == 0.0
            assert tr["models"]["naive_baseline"]["brier_skill_vs_baseline"] == 0.0
            assert len(tr["folds"]) == tr["n_folds"]
            for f in tr["folds"]:
                assert f["train_last_target_end_date"] <= f["origin_date"]
                assert set(f["predictions"]) == set(MODELS)
                for p in f["predictions"].values():
                    assert 0.0 <= p["probability"] <= 1.0 and p["predicted_class"] in (0, 1)
            h = tr["latest_7d_holdout"]
            assert h["is_final_fold"] is True
            assert h["origin_date"] == tr["folds"][-1]["origin_date"]
            assert h["actual_outcome"] in (0, 1)
            assert "forward_return_pct" in h and "max_abs_daily_move_pct" in h
            assert set(h["predictions"]) == set(MODELS)
            fi = tr["feature_importance"]
            assert fi and set(fi[0]) == {"feature", "weight", "abs_weight", "direction"}
            assert [d["abs_weight"] for d in fi] == sorted((d["abs_weight"] for d in fi), reverse=True)
            assert {d["feature"] for d in fi} == set(ar["feature_names"])


def test_reproducible_metrics(synth) -> None:
    a = run_walk_forward(synth, asset="ALL")
    b = run_walk_forward(synth, asset="ALL")
    assert _strip_volatile(a) == _strip_volatile(b)


def test_single_asset_selection(synth) -> None:
    res = run_walk_forward(synth, asset="btc")
    assert list(res["assets"]) == ["BTC"]
    with pytest.raises(ValueError):
        run_walk_forward(synth, asset="ETH")


@pytest.mark.parametrize("mode", ["flat", "up"])
def test_single_class_outcomes_give_null_roc_auc(tmp_path: Path, mode: str) -> None:
    s = make_settings(tmp_path)
    build_synth_db(s.sqlite_path, mode=mode)
    res = run_walk_forward(s, asset="BTC")
    hv = res["assets"]["BTC"]["targets"]["high_volatility_7d"]
    assert hv["n_folds"] > 0
    assert hv["positive_rate"] == 0.0
    for m in MODELS:
        assert hv["models"][m]["roc_auc"] is None
    if mode == "up":
        d = res["assets"]["BTC"]["targets"]["direction_up_7d"]
        assert d["positive_rate"] == 1.0
        assert d["models"]["logistic_l2"]["roc_auc"] is None


def test_metrics_null_safe_roc_auc() -> None:
    y = np.array([1.0, 1.0, 1.0])
    m = _metrics(y, np.array([0.6, 0.7, 0.8]), np.array([0.9, 0.9, 0.9]))
    assert m["roc_auc"] is None
    m2 = _metrics(np.array([0.0, 1.0]), np.array([0.2, 0.8]), np.array([0.5, 0.5]))
    assert m2["roc_auc"] == 1.0
    assert m2["brier_skill_vs_baseline"] == pytest.approx(1 - 0.04 / 0.25)


# --------------------------------------------------------------------------- real DB + CLI


@pytest.mark.skipif(not REAL_DB.exists(), reason="local dataset not present")
def test_real_db_read_only_and_fast(tmp_path: Path) -> None:
    copy = tmp_path / "invest_edu.db"
    shutil.copy2(REAL_DB, copy)
    before = copy.read_bytes()
    t0 = time.perf_counter()
    res = run_walk_forward(asset="ALL", sqlite_path=copy)
    elapsed = time.perf_counter() - t0
    assert elapsed < 10.0, f"walk-forward ALL took {elapsed:.2f}s"
    assert copy.read_bytes() == before
    for asset in ("XAU", "BTC"):
        for target in TARGETS:
            assert res["assets"][asset]["targets"][target]["n_folds"] >= 30


def test_cli_walk_forward_json(synth) -> None:
    import os

    env = dict(os.environ)
    env["INVEST_EDU_KG_DATA_DIR"] = str(synth.data_dir)
    env["INVEST_EDU_KG_ROOT"] = str(ROOT)
    proc = subprocess.run(
        [sys.executable, "-m", "invest_edu_kg.cli", "walk-forward", "--asset", "XAU"],
        capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert list(payload["assets"]) == ["XAU"]
    assert "educational_disclaimer" in payload
