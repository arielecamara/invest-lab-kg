"""Optional FRED/ALFRED macro observation ingestion (Decision 6: MacroObservation + ALFRED vintages)."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from invest_edu_kg.ingestion.base import CachedHttpClient
from invest_edu_kg.storage import repositories as repo
from invest_edu_kg.timeutil import date_to_midnight_utc, now_utc

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SOURCE_ID = "src_fred"

_API_KEY_PARAM_RE = re.compile(r"(api_key=)[^&\s'\"<>]*", re.IGNORECASE)


def redact_api_key(text: object) -> str:
    """Replace any api_key=... query parameter value with [REDACTED]."""
    return _API_KEY_PARAM_RE.sub(r"\g<1>[REDACTED]", str(text))


def ingest_fred_macro(
    conn: sqlite3.Connection,
    client: CachedHttpClient,
    cache_dir: Path,
    *,
    macro_config: dict[str, Any],
    api_key: str | None,
    from_date: date,
    to_date: date,
    min_delay_sec: float = 1.0,
) -> dict[str, Any]:
    """Ingest configured FRED/ALFRED series, or record a 'skipped' checkpoint if api_key is unset."""
    window_key = f"{from_date.isoformat()}_{to_date.isoformat()}"
    if not api_key:
        repo.set_checkpoint(
            conn,
            source="fred",
            cursor_or_window_utc=window_key,
            status="skipped",
            error_note="FRED_API_KEY not set in environment; macro ingestion skipped.",
        )
        conn.commit()
        return {"status": "skipped", "window": window_key, "rows_upserted": 0}

    series_map = macro_config.get("series") or {}
    total_rows = 0
    ingested_at = now_utc()

    for series_id, spec in series_map.items():
        ck_key = f"{series_id}:{window_key}"
        if repo.get_checkpoint_status(conn, "fred", ck_key) == "done":
            continue
        repo.set_checkpoint(conn, source="fred", cursor_or_window_utc=ck_key, status="running")
        conn.commit()

        cache_path = cache_dir / "fred" / f"{series_id}_{window_key}.json"
        try:
            resp = client.get_cached(
                source_key="fred",
                url=FRED_OBS_URL,
                params={
                    "series_id": series_id,
                    "api_key": api_key,
                    "file_type": "json",
                    "observation_start": from_date.isoformat(),
                    "observation_end": to_date.isoformat(),
                    "realtime_start": from_date.isoformat(),
                    "realtime_end": to_date.isoformat(),
                },
                cache_path=cache_path,
                min_delay_sec=min_delay_sec,
            )
            repo.upsert_source(
                conn,
                source_id=FRED_SOURCE_ID,
                source_type="macro_provider",
                publisher="FRED / ALFRED (Federal Reserve Bank of St. Louis)",
                title="FRED / ALFRED Economic Data API",
                url="https://fred.stlouisfed.org/",
                retrieved_at_utc=resp.retrieved_at_utc,
                licence_note="FRED/ALFRED API terms of use; educational prototype.",
            )
            payload = json.loads(resp.body)
            obs_list = payload.get("observations") or []
            lag_days = int(spec.get("estimated_release_lag_days", 1))
            prev_val: float | None = None
            for obs in obs_list:
                obs_date = (obs.get("date") or "").strip()
                raw_val = (obs.get("value") or "").strip()
                rt_start = (obs.get("realtime_start") or "").strip()
                rt_end = (obs.get("realtime_end") or "9999-12-31").strip()
                if not obs_date:
                    continue
                val = None if raw_val in ("", ".") else float(raw_val)
                change = (val - prev_val) if (val is not None and prev_val is not None) else None
                d_obj = date.fromisoformat(obs_date)
                if rt_start:
                    # ALFRED vintage realtime_start is the public availability date;
                    # use next UTC midnight conservatively so intraday release timing never leaks.
                    rt_d = date.fromisoformat(rt_start)
                    released_utc = date_to_midnight_utc((rt_d + timedelta(days=1)).isoformat())
                    release_est = 0
                else:
                    rt_start = (d_obj + timedelta(days=lag_days)).isoformat()
                    released_utc = date_to_midnight_utc(rt_start)
                    release_est = 1

                macro_id = f"mo_{series_id}_{obs_date.replace('-', '')}_{rt_start.replace('-', '')}"
                repo.upsert_macro_observation(
                    conn,
                    {
                        "macro_id": macro_id,
                        "series_id": series_id,
                        "name": spec.get("name", series_id),
                        "observation_date": obs_date,
                        "realtime_start": rt_start,
                        "realtime_end": rt_end,
                        "observed_at_utc": date_to_midnight_utc(obs_date),
                        "released_at_utc": released_utc,
                        "release_estimated": release_est,
                        "value": val,
                        "unit": spec.get("unit"),
                        "previous_value": prev_val,
                        "change_value": change,
                        "source_id": FRED_SOURCE_ID,
                        "ingested_at_utc": ingested_at,
                    },
                )
                if val is not None:
                    prev_val = val
                total_rows += 1
            repo.set_checkpoint(conn, source="fred", cursor_or_window_utc=ck_key, status="done")
            conn.commit()
        except Exception as exc:
            repo.set_checkpoint(
                conn,
                source="fred",
                cursor_or_window_utc=ck_key,
                status="failed",
                error_note=redact_api_key(exc)[:500],
            )
            conn.commit()
            return {"status": "failed", "series_id": series_id, "error": redact_api_key(exc)}

    return {"status": "done", "window": window_key, "rows_upserted": total_rows}
