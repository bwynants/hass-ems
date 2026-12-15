"""Tests for the learned share of the solar forecast that is counted on."""
from datetime import datetime, timedelta, timezone, date

import pytest

from ems_core import ForecastAccuracy
from ems_core.holdback import DEFAULT_CAUTION
from ems_core.solar_accuracy import (
    KEEP_DAYS, MIN_DAYS, MAX_SHARE, MIN_SHARE, weighted_quantile,
)

TZ = timezone(timedelta(hours=2))
DAY0 = date(2026, 6, 1)


def _forecast(day, kwh, first=8, last=17):
    """An even forecast of ``kwh`` over the local hours first..last of ``day``."""
    hours = range(first, last + 1)
    return {
        datetime(day.year, day.month, day.day, h, tzinfo=TZ).astimezone(timezone.utc):
            kwh * 1000.0 / len(hours)
        for h in hours
    }


def _run_day(acc, day, forecast_kwh, actual_kwh, first=8, last=17, skip_hours=()):
    """The evening before: the forecast. Then the day, produced evenly."""
    eve = datetime(day.year, day.month, day.day, 22, tzinfo=TZ) - timedelta(days=1)
    acc.note_forecast(eve, _forecast(day, forecast_kwh, first, last))
    hours = last - first + 1
    watts = actual_kwh * 1000.0 / hours
    for h in range(first, last + 1):
        if h in skip_hours:
            continue
        start = datetime(day.year, day.month, day.day, h, tzinfo=TZ)
        for step in range(360):
            acc.observe(start + timedelta(seconds=10 * step), watts, 10)


def test_weighted_quantile():
    assert weighted_quantile([], [], 0.5) is None
    assert weighted_quantile([3.0, 1.0, 2.0], [1, 1, 1], 0.5) == 2.0
    assert weighted_quantile([3.0, 1.0, 2.0], [1, 1, 1], 0.25) == 1.0
    # A heavy value takes the quantile.
    assert weighted_quantile([1.0, 2.0], [1, 9], 0.25) == 2.0


def test_default_share_until_enough_days():
    acc = ForecastAccuracy()
    for i in range(MIN_DAYS - 1):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 10.0)
    today = DAY0 + timedelta(days=MIN_DAYS - 1)
    assert acc.share(today) == DEFAULT_CAUTION
    summary = acc.summary(today)
    assert summary["learned"] is False and summary["days"] == MIN_DAYS - 1


def test_a_forecast_that_runs_high_lowers_the_share():
    acc = ForecastAccuracy()
    for i in range(30):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 10.0)   # half of it, every day
    today = DAY0 + timedelta(days=30)
    # Pulled most of the way from the default to 0.5.
    assert acc.share(today) == pytest.approx(
        DEFAULT_CAUTION + (0.5 - DEFAULT_CAUTION) * 30 / 35
    )
    summary = acc.summary(today)
    assert summary["learned"] is True and summary["typical"] == 0.5
    assert summary["history"][0] == {
        "day": (today - timedelta(days=1)).isoformat(),
        "forecast_kwh": 20.0, "actual_kwh": 10.0, "ratio": 0.5,
    }


def test_a_forecast_that_runs_low_never_counts_more_than_the_forecast():
    acc = ForecastAccuracy()
    for i in range(40):
        _run_day(acc, DAY0 + timedelta(days=i), 10.0, 15.0)
    share = acc.share(DAY0 + timedelta(days=40))
    assert DEFAULT_CAUTION < share <= MAX_SHARE


def test_share_is_bounded_below():
    acc = ForecastAccuracy()
    for i in range(40):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 1.0)
    assert acc.share(DAY0 + timedelta(days=40)) >= MIN_SHARE


def test_share_follows_the_poorer_days_not_the_typical_one():
    acc = ForecastAccuracy()
    # Four days in ten the sun delivers 40 %, otherwise all of it.
    for i in range(40):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 8.0 if i % 10 >= 6 else 20.0)
    today = DAY0 + timedelta(days=40)
    assert acc.summary(today)["typical"] == 1.0
    assert acc.share(today) < DEFAULT_CAUTION


def test_recent_days_weigh_more():
    acc = ForecastAccuracy()
    for i in range(40):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 8.0 if i < 15 else 20.0)
    # More than a quarter of the days were poor, but they are the oldest.
    assert acc.share(DAY0 + timedelta(days=40)) > 0.9


def test_today_is_not_judged_before_it_is_over():
    acc = ForecastAccuracy()
    for i in range(MIN_DAYS):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 20.0)
    last = DAY0 + timedelta(days=MIN_DAYS - 1)
    assert acc.summary(last)["days"] == MIN_DAYS - 1
    assert acc.summary(last + timedelta(days=1))["days"] == MIN_DAYS


def test_forecast_is_frozen_once_the_sun_is_up():
    acc = ForecastAccuracy()
    day = DAY0
    acc.note_forecast(datetime(2026, 5, 31, 22, tzinfo=TZ), _forecast(day, 20.0))
    acc.note_forecast(datetime(2026, 6, 1, 7, 30, tzinfo=TZ), _forecast(day, 18.0))
    assert acc.days[day.isoformat()]["forecast"] == 18.0     # still a forecast
    acc.note_forecast(datetime(2026, 6, 1, 8, 0, tzinfo=TZ), _forecast(day, 5.0))
    acc.note_forecast(datetime(2026, 6, 1, 13, 0, tzinfo=TZ), _forecast(day, 5.0))
    assert acc.days[day.isoformat()]["forecast"] == 18.0


def test_a_day_first_seen_in_daylight_is_not_recorded():
    acc = ForecastAccuracy()
    acc.note_forecast(datetime(2026, 6, 1, 11, tzinfo=TZ), _forecast(DAY0, 20.0))
    assert DAY0.isoformat() not in acc.days
    acc.observe(datetime(2026, 6, 1, 12, tzinfo=TZ), 3000.0, 10)   # nothing to add to
    assert acc.days == {}


def test_a_day_with_a_hole_in_the_readings_is_left_out():
    acc = ForecastAccuracy()
    for i in range(MIN_DAYS):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 20.0)
    holed = DAY0 + timedelta(days=MIN_DAYS)
    _run_day(acc, holed, 20.0, 20.0, skip_hours=(11, 12, 13))
    summary = acc.summary(holed + timedelta(days=1))
    assert summary["days"] == MIN_DAYS
    assert summary["history"][0]["day"] == holed.isoformat()
    assert summary["history"][0]["ratio"] is None


def test_a_gap_reading_is_not_observed():
    acc = ForecastAccuracy()
    acc.note_forecast(datetime(2026, 5, 31, 22, tzinfo=TZ), _forecast(DAY0, 20.0))
    acc.observe(datetime(2026, 6, 1, 12, tzinfo=TZ), None, 10)
    assert acc.days[DAY0.isoformat()]["seen"] == 0.0


def test_a_day_with_hardly_any_forecast_is_left_out():
    acc = ForecastAccuracy()
    for i in range(MIN_DAYS + 2):
        _run_day(acc, DAY0 + timedelta(days=i), 0.5, 0.1)
    assert acc.summary(DAY0 + timedelta(days=MIN_DAYS + 2))["days"] == 0


def test_old_days_are_dropped():
    acc = ForecastAccuracy()
    for i in range(KEEP_DAYS + 10):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 20.0)
    assert len(acc.days) == KEEP_DAYS
    assert min(acc.days) == (DAY0 + timedelta(days=10)).isoformat()


def test_round_trip_and_bad_data():
    acc = ForecastAccuracy()
    for i in range(MIN_DAYS + 1):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 12.0)
    today = DAY0 + timedelta(days=MIN_DAYS + 1)
    again = ForecastAccuracy.from_dict(acc.to_dict())
    assert again.summary(today) == acc.summary(today)
    assert ForecastAccuracy.from_dict(None).days == {}
    assert ForecastAccuracy.from_dict({"days": {"x": {}, "2026-06-01": {"forecast": "?"}}}).days == {}
