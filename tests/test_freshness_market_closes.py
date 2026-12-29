from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

from invest_edu_kg.refresh import _price_close_status, get_data_freshness
from test_phase5a_refresh_and_buildup import make_settings, seed_db


def status(now, btc, xau):
    return _price_close_status(
        {"BTC": {"latest_date": btc}, "XAU": {"latest_date": xau}},
        datetime.fromisoformat(now.replace("Z", "+00:00")),
    )


@pytest.mark.parametrize(
    "now,btc,xau,expected_btc,expected_xau,total,label",
    [
        # Tuesday before Gold closes: yesterday's closes are current.
        ("2026-12-29T16:27:00Z", "2026-12-28", "2026-12-28", 0, 0, 0, "23:00 CET"),
        ("2026-12-29T21:59:59Z", "2026-12-28", "2026-12-28", 0, 0, 0, "23:00 CET"),
        # Gold is due at 22:00 UTC in winter.
        ("2026-12-29T22:00:00Z", "2026-12-28", "2026-12-28", 0, 1, 1, "01:00 CET"),
        # Today's Gold close is already stored; Bitcoin is next.
        ("2026-12-29T22:30:00Z", "2026-12-28", "2026-12-29", 0, 0, 0, "01:00 CET"),
        # Amsterdam is already on the next day, but Bitcoin has not closed yet.
        ("2026-12-29T23:30:00Z", "2026-12-28", "2026-12-29", 0, 0, 0, "01:00 CET"),
        # Bitcoin is due at midnight UTC.
        ("2026-12-30T00:00:00Z", "2026-12-28", "2026-12-29", 1, 0, 1, "23:00 CET"),
        # Sunday: Gold last closed on Friday.
        ("2027-01-03T12:00:00Z", "2027-01-02", "2027-01-01", 0, 0, 0, "01:00 CET"),
        # Monday before Gold closes.
        ("2027-01-04T12:00:00Z", "2027-01-03", "2027-01-01", 0, 0, 0, "23:00 CET"),
        # Several missing days; Gold does not count Saturday and Sunday.
        ("2027-01-04T12:00:00Z", "2026-12-31", "2026-12-31", 3, 1, 3, "23:00 CET"),
        ("2027-01-04T22:00:00Z", "2027-01-03", "2026-12-31", 0, 2, 2, "01:00 CET"),
        # Summer time.
        ("2026-07-07T12:00:00Z", "2026-07-06", "2026-07-06", 0, 0, 0, "23:00 CEST"),
        ("2026-07-07T21:00:00Z", "2026-07-06", "2026-07-06", 0, 1, 1, "02:00 CEST"),
        # US daylight saving has started, European summer time has not.
        ("2026-03-10T12:00:00Z", "2026-03-09", "2026-03-09", 0, 0, 0, "22:00 CET"),
    ],
)
def test_close_status(now, btc, xau, expected_btc, expected_xau, total, label):
    s = status(now, btc, xau)
    assert s["assets"]["BTC"]["days_behind"] == expected_btc
    assert s["assets"]["XAU"]["days_behind"] == expected_xau
    assert s["days_behind"] == total
    assert s["is_stale"] is (total > 0)
    assert s["next_close_label"] == label


def test_missing_prices_are_stale(tmp_path):
    s = make_settings(tmp_path)
    f = get_data_freshness(s, now_utc=datetime(2026, 12, 29, 12, tzinfo=UTC))
    assert f["price_close_status"]["is_stale"] is True
    assert f["price_close_status"]["days_behind"] is None


def test_freshness_report_includes_close_status(tmp_path):
    s = make_settings(tmp_path)
    seed_db(s, last_price=date(2026, 12, 28), last_news=datetime(2026, 12, 28, 7, tzinfo=UTC),
            last_macro_rt=date(2026, 12, 22))
    f = get_data_freshness(s, now_utc=datetime(2026, 12, 29, 16, tzinfo=UTC))
    assert f["price_close_status"]["days_behind"] == 0
    assert f["price_close_status"]["is_stale"] is False
    assert f["price_close_status"]["next_close_utc"] == "2026-12-29T22:00:00Z"
    assert f["price_close_status"]["next_close_label"] == "23:00 CET"

    later = get_data_freshness(s, now_utc=datetime(2026, 12, 31, 12, tzinfo=UTC))
    assert later["price_close_status"]["days_behind"] == 2
    assert later["price_close_status"]["is_stale"] is True


def test_close_schedule_matches_time_zones_across_dst():
    try:
        ny, ams = ZoneInfo("America/New_York"), ZoneInfo("Europe/Amsterdam")
    except ZoneInfoNotFoundError:
        pytest.skip("Time zone database is not installed")
    from invest_edu_kg.refresh import _amsterdam_label, _market_close

    day = date(2026, 1, 1)
    while day < date(2028, 1, 1):
        btc = _market_close("BTC", day)
        gold = _market_close("XAU", day)
        if day.weekday() >= 5:
            assert gold is None
        else:
            local = gold.astimezone(ny)
            assert (local.date(), local.hour, local.minute) == (day, 17, 0)
        for instant in (btc, gold):
            if instant is not None:
                local = instant.astimezone(ams)
                assert _amsterdam_label(instant) == local.strftime("%H:%M ") + local.tzname()
        day += timedelta(days=1)
