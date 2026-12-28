"""Unit tests for canonical UTC timestamp formatting and parsing."""

from datetime import UTC, datetime, timedelta, timezone

from invest_edu_kg.timeutil import (
    compact_utc,
    date_to_daily_close_utc,
    format_utc,
    hours_between,
    is_canonical_utc,
    parse_gdelt_seendate,
)


def test_is_canonical_utc():
    assert is_canonical_utc("2026-12-24T14:20:00Z")
    assert not is_canonical_utc("2026-12-24 14:20:00Z")
    assert not is_canonical_utc("2026-12-24T14:20:00+00:00")
    assert not is_canonical_utc("2026-12-24")
    assert not is_canonical_utc("2026-13-40T99:99:99Z")


def test_format_utc_converts_offsets():
    cet = timezone(timedelta(hours=1))
    dt = datetime(2026, 12, 24, 15, 30, 0, tzinfo=cet)
    assert format_utc(dt) == "2026-12-24T14:30:00Z"


def test_date_to_daily_close_utc():
    assert date_to_daily_close_utc("2026-02-20") == "2026-02-20T23:59:59Z"


def test_parse_gdelt_seendate():
    assert parse_gdelt_seendate("20260215T143000Z") == "2026-02-15T14:30:00Z"
    assert parse_gdelt_seendate("20260215143000") == "2026-02-15T14:30:00Z"


def test_compact_utc_and_hours_between():
    assert compact_utc("2026-02-20T23:59:59Z") == "20260220T235959Z"
    assert hours_between("2026-02-19T23:59:59Z", "2026-02-20T23:59:59Z") == 24.0
    assert hours_between("2026-02-21T00:00:00Z", "2026-02-20T23:59:59Z") < 0
