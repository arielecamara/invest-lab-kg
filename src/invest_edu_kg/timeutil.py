"""Canonical UTC timestamp utilities (YYYY-MM-DDTHH:MM:SSZ)."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

CANONICAL_UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"
CANONICAL_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def is_canonical_utc(value: str) -> bool:
    """Return True if value matches strict YYYY-MM-DDTHH:MM:SSZ and is a valid UTC datetime."""
    if not isinstance(value, str) or not CANONICAL_UTC_RE.match(value):
        return False
    try:
        datetime.strptime(value, CANONICAL_UTC_FMT)
        return True
    except ValueError:
        return False


def format_utc(dt: datetime) -> str:
    """Format a datetime as canonical YYYY-MM-DDTHH:MM:SSZ. Naive datetimes are treated as UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.strftime(CANONICAL_UTC_FMT)


def now_utc() -> str:
    """Return current UTC instant in canonical format."""
    return format_utc(datetime.now(UTC))


def parse_utc(value: str) -> datetime:
    """Parse canonical or ISO-8601 UTC timestamp string into an aware UTC datetime."""
    text = value.strip()
    if CANONICAL_UTC_RE.match(text):
        return datetime.strptime(text, CANONICAL_UTC_FMT).replace(tzinfo=UTC)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def date_to_daily_close_utc(date_str: str) -> str:
    """Convert YYYY-MM-DD date string to end-of-day UTC close instant YYYY-MM-DDT23:59:59Z."""
    d = date.fromisoformat(date_str.strip())
    return f"{d.isoformat()}T23:59:59Z"


def date_to_midnight_utc(date_str: str) -> str:
    """Convert YYYY-MM-DD date string to start-of-day UTC instant YYYY-MM-DDT00:00:00Z."""
    d = date.fromisoformat(date_str.strip())
    return f"{d.isoformat()}T00:00:00Z"


def ms_epoch_to_utc(ms: int | float) -> str:
    """Convert Unix timestamp in milliseconds to canonical UTC string."""
    dt = datetime.fromtimestamp(float(ms) / 1000.0, tz=UTC)
    return format_utc(dt)


def parse_gdelt_seendate(raw: str) -> str:
    """Convert GDELT seendate (e.g. '20260215T143000Z' or '20260215143000') to canonical UTC."""
    text = raw.strip()
    if CANONICAL_UTC_RE.match(text):
        return text
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%d%H%M%S"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=UTC)
            return format_utc(dt)
        except ValueError:
            continue
    return format_utc(parse_utc(text))


def format_gdelt_datetime(dt: datetime) -> str:
    """Format a UTC datetime for GDELT DOC 2.0 startdatetime/enddatetime (YYYYMMDDHHMMSS)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.strftime("%Y%m%d%H%M%S")


def compact_utc(canonical_utc: str) -> str:
    """Convert YYYY-MM-DDTHH:MM:SSZ to YYYYMMDDTHHMMSSZ for deterministic IDs."""
    dt = parse_utc(canonical_utc)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def hours_between(start_utc: str, end_utc: str) -> float:
    """Return (end_utc - start_utc) in hours (negative if end_utc < start_utc)."""
    delta: timedelta = parse_utc(end_utc) - parse_utc(start_utc)
    return delta.total_seconds() / 3600.0
