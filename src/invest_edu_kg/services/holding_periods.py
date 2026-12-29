"""Educational rolling holding-period statistics from stored daily closing prices (read-only)."""

from __future__ import annotations

import bisect
import copy
import hashlib
import json
import math
import statistics
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable

from invest_edu_kg.storage.readonly import readonly_session

ASSETS = (("BTC", "Bitcoin"), ("XAU", "Gold"))
HORIZONS = (
    (1, "1 day"),
    (7, "7 days"),
    (30, "1 month"),
    (365, "1 year"),
)
METHOD = (
    "Each period starts on a day with a stored closing price and ends 1, 7, 30 or 365 calendar days later. "
    "When there is no closing price on the end date, such as a Gold weekend or holiday, the latest close on or before that date is used. "
    "For Gold's 1-day period, the end is the next trading close, so that market closures do not add artificial days with no price change. "
    "Only completed periods are included. Returns compare the start and end prices in US dollars and exclude fees, taxes and inflation."
)

_KNOWN_SOURCES = {
    "CoinGecko": ("CoinGecko", "https://www.coingecko.com/"),
    "Yahoo Finance (BTC-USD Daily Spot)": ("Yahoo Finance (BTC-USD)", "https://finance.yahoo.com/quote/BTC-USD/history/"),
    "Yahoo Finance (GC=F Gold Futures)": ("Yahoo Finance Gold Futures (GC=F)", "https://finance.yahoo.com/quote/GC=F/history/"),
}


def format_return(value: float) -> str:
    digits = 2 if 0 < abs(value) < 0.1 else 1
    text = f"{abs(value):.{digits}f}"
    if float(text) == 0:
        return "0.0%"
    return ("+" if value > 0 else "−") + text + "%"


def _daily(rows: Iterable[dict[str, Any]]) -> list[tuple[date, float]]:
    by_day: dict[date, tuple[str, float]] = {}
    for row in sorted(rows, key=lambda r: str(r["observed_at_utc"])):
        ts = str(row["observed_at_utc"])
        price = float(row["price"])
        if math.isfinite(price) and price > 0:
            by_day[date.fromisoformat(ts[:10])] = (ts, price)
    return [(d, by_day[d][1]) for d in sorted(by_day)]


def compute_windows(rows: Iterable[dict[str, Any]], asset: str) -> tuple[list[dict[str, Any]], list[tuple[date, float]]]:
    series = _daily(rows)
    days = [d for d, _ in series]
    prices = [p for _, p in series]
    result: list[dict[str, Any]] = []
    for horizon, label in HORIZONS:
        returns: list[float] = []
        next_close = asset == "XAU" and horizon == 1
        for i, start in enumerate(days):
            if next_close:
                if i + 1 >= len(days):
                    break
                j = i + 1
            else:
                target = start + timedelta(days=horizon)
                if target > days[-1]:
                    break
                j = bisect.bisect_right(days, target) - 1
            returns.append((prices[j] / prices[i] - 1.0) * 100.0)
        n = len(returns)
        gains = sum(1 for r in returns if r > 0)
        result.append({
            "days": horizon,
            "label": label,
            "windows": n,
            "gains": gains,
            "gain_share_pct": 100.0 * gains / n if n else None,
            "median_return_pct": float(statistics.median(returns)) if n else None,
            "worst_return_pct": min(returns) if n else None,
            "best_return_pct": max(returns) if n else None,
        })
    return result, series


def takeaways(asset: str, name: str, periods: list[dict[str, Any]]) -> list[str]:
    by_days = {p["days"]: p for p in periods}
    short, year = by_days[1], by_days[365]
    if not year["windows"]:
        available = [p for p in periods if p["windows"]]
        if not available:
            return [f"There are not enough stored prices to compare holding periods for {name}."]
        last = available[-1]
        return [
            f"There are not enough stored prices to measure a full year for {name}; "
            f"over {last['label']}, it ended with a gain in {last['gain_share_pct']:.1f}% of periods."
        ]

    first = (
        f"Over 1 day {name} rose on {short['gain_share_pct']:.1f}% of days; "
        f"over 1 year it rose in {year['gain_share_pct']:.1f}% of periods"
        if short["windows"]
        else f"Over 1 year {name} rose in {year['gain_share_pct']:.1f}% of periods"
    )
    if asset == "XAU" and short["windows"]:
        first = (
            f"From one trading close to the next, {name} rose in {short['gain_share_pct']:.1f}% of periods; "
            f"over 1 year it rose in {year['gain_share_pct']:.1f}% of periods"
        )
    worst = year["worst_return_pct"]
    if worst < 0:
        if short["windows"] and year["gain_share_pct"] < short["gain_share_pct"]:
            first += f", and the worst 1-year result was {format_return(worst)}."
        else:
            first += f" — but the worst 1-year result was still {format_return(worst)}."
    else:
        first += f", and the worst 1-year result was {format_return(worst)}."

    second_parts: list[str] = []
    if short["windows"]:
        a, b = short["gain_share_pct"], year["gain_share_pct"]
        if b > a:
            prefix = "In this data, holding for 1 year ended with a gain more often than holding for 1 day"
        elif b < a:
            prefix = "In this data, holding for 1 year ended with a gain less often than holding for 1 day"
        else:
            prefix = "In this data, holding for 1 year and holding for 1 day ended with a gain equally often"
        second_parts.append(
            f"{prefix}, with a median return of {format_return(short['median_return_pct'])} over 1 day "
            f"and {format_return(year['median_return_pct'])} over 1 year."
        )
    else:
        second_parts.append(f"The median 1-year return for {name} was {format_return(year['median_return_pct'])}.")
    return [first, *second_parts]


def _friendly(d: date) -> str:
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{d.day} {months[d.month - 1]} {d.year}"


def _sources(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        publisher = str(row.get("publisher") or "Unknown source")
        if publisher in _KNOWN_SOURCES:
            name, url = _KNOWN_SOURCES[publisher]
        else:
            name, url = publisher, str(row.get("url") or "")
        day = str(row["observed_at_utc"])[:10]
        if name not in grouped:
            grouped[name] = {"name": name, "url": url, "start_date": day, "end_date": day, "count": 0}
        item = grouped[name]
        item["start_date"] = min(item["start_date"], day)
        item["end_date"] = max(item["end_date"], day)
        item["count"] += 1
    return sorted(grouped.values(), key=lambda s: s["start_date"])


def build_payload(rows_by_asset: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    assets: dict[str, Any] = {}
    starts: list[date] = []
    ends: list[date] = []
    for asset, name in ASSETS:
        rows = rows_by_asset.get(asset, [])
        periods, series = compute_windows(rows, asset)
        first = series[0][0] if series else None
        last = series[-1][0] if series else None
        if first and last:
            starts.append(first)
            ends.append(last)
        span = (last - first).days if first and last else 0
        assets[asset] = {
            "asset_id": asset,
            "name": name,
            "start_date": first.isoformat() if first else None,
            "end_date": last.isoformat() if last else None,
            "price_count": len(series),
            "non_overlapping_years": span // 365,
            "periods": periods,
            "takeaways": takeaways(asset, name, periods),
            "sources": _sources(rows),
        }

    caveat = "There are not enough stored prices to show the covered period."
    if starts:
        span_days = (max(ends) - min(starts)).days
        years = span_days / 365.0
        if 2.7 <= years <= 3.5:
            duration = "about 3 years"
        elif span_days >= 365:
            duration = f"about {years:.1f} years"
        else:
            duration = f"{span_days} day" + ("" if span_days == 1 else "s")
        word = "only " if years <= 3.5 else ""
        counts = [
            f"{a['non_overlapping_years']} for {a['name']}"
            for a in assets.values() if a["price_count"]
        ]
        caveat = (
            f"This data covers {word}{duration}, from {_friendly(min(starts))} to {_friendly(max(ends))}. "
            f"The 1-year periods overlap heavily and represent only a few separate years (non-overlapping 1-year periods: {', '.join(counts)}). "
            "Prices may have fallen further within a period than the start-to-end return shows, and past results do not guarantee future results."
        )
    return {"method": METHOD, "horizon_basis": "calendar_days", "assets": assets, "caveat": caveat}


class HoldingPeriodsService:
    """Caches the computed result in memory until the daily price data or its sources change."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._fingerprint: str | None = None
        self._payload: dict[str, Any] | None = None

    def clear(self) -> None:
        with self._lock:
            self._fingerprint = None
            self._payload = None

    def get(self) -> dict[str, Any]:
        with readonly_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT p.asset_id, p.observed_at_utc, p.price, p.source_id, s.publisher, s.url
                FROM prices p
                LEFT JOIN sources s ON s.source_id = p.source_id
                WHERE p.granularity = '1d' AND p.asset_id IN ('BTC', 'XAU')
                ORDER BY p.asset_id, p.observed_at_utc
                """
            ).fetchall()
        records = [dict(r) for r in rows]
        fingerprint = hashlib.sha256(
            json.dumps(records, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()
        with self._lock:
            if self._payload is None or self._fingerprint != fingerprint:
                by_asset: dict[str, list[dict[str, Any]]] = {a: [] for a, _ in ASSETS}
                for record in records:
                    by_asset[str(record["asset_id"])].append(record)
                payload = build_payload(by_asset)
                payload["data_fingerprint"] = fingerprint
                self._payload = payload
                self._fingerprint = fingerprint
            return copy.deepcopy(self._payload)
