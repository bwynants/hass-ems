"""Tests for the learned share of the solar forecast that is counted on."""
from datetime import datetime, timedelta, timezone, date

import pytest

from ems_core import ForecastAccuracy
from ems_core.forecast import DEFAULT_CAUTION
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


# ---- today's ratio: the hours of today that are over -------------------------

from ems_core.solar_accuracy import (  # noqa: E402
    RATIO_HOURS, TODAY_WEIGHT, rest_of_day, share_today, window_ratio,
)


def _run_hours(acc, day, forecast_kwh, share_by_hour, first=8, last=17):
    """The evening before: an even forecast. Then each hour in
    ``share_by_hour`` (hour -> produced ÷ forecast), observed in full."""
    eve = datetime(day.year, day.month, day.day, 22, tzinfo=TZ) - timedelta(days=1)
    acc.note_forecast(eve, _forecast(day, forecast_kwh, first, last))
    per_hour_w = forecast_kwh * 1000.0 / (last - first + 1)
    for h, share in share_by_hour.items():
        start = datetime(day.year, day.month, day.day, h, tzinfo=TZ)
        for step in range(360):
            acc.observe(start + timedelta(seconds=10 * step), per_hour_w * share, 10)


def _at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


def test_no_ratio_before_an_hour_of_sun_is_over():
    acc = ForecastAccuracy()
    _run_hours(acc, DAY0, 20.0, {})
    assert acc.today_ratio(_at(DAY0, 7)) is None
    assert acc.today_ratio(_at(DAY0, 8, 59)) is None


def test_a_dull_morning_gives_a_low_ratio():
    acc = ForecastAccuracy()
    _run_hours(acc, DAY0, 20.0, {8: 0.4, 9: 0.4, 10: 0.4})
    today = acc.today_ratio(_at(DAY0, 11, 20))
    assert today == {"ratio": 0.4, "forecast_kwh": 6.0, "actual_kwh": 2.4, "hours": 3}


def test_the_ratio_is_of_the_last_hours_only():
    acc = ForecastAccuracy()
    # Fog until eleven, then the sun as forecast.
    _run_hours(acc, DAY0, 20.0, {8: 0.1, 9: 0.1, 10: 0.1, 11: 1.0, 12: 1.0, 13: 1.0})
    assert RATIO_HOURS == 3
    assert acc.today_ratio(_at(DAY0, 14))["ratio"] == 1.0
    assert acc.today_ratio(_at(DAY0, 12))["ratio"] == pytest.approx(0.4)


def test_the_hour_that_is_running_does_not_count():
    acc = ForecastAccuracy()
    _run_hours(acc, DAY0, 20.0, {8: 1.0, 9: 1.0})
    acc.observe(_at(DAY0, 10), 0.0, 10)          # ten seconds of nothing so far
    assert acc.today_ratio(_at(DAY0, 10, 0))["ratio"] == 1.0


def test_an_hour_with_a_hole_is_left_out_of_the_ratio():
    acc = ForecastAccuracy()
    _run_hours(acc, DAY0, 20.0, {8: 1.0, 10: 1.0})
    for step in range(100):                       # 9:00: under 17 minutes seen
        acc.observe(_at(DAY0, 9) + timedelta(seconds=10 * step), 0.0, 10)
    today = acc.today_ratio(_at(DAY0, 11))
    assert today["hours"] == 2 and today["ratio"] == 1.0


def test_too_little_forecast_is_no_ratio():
    acc = ForecastAccuracy()
    _run_hours(acc, DAY0, 1.0, {8: 3.0, 9: 3.0, 10: 3.0})   # 0.3 kWh forecast in three hours
    assert acc.today_ratio(_at(DAY0, 11)) is None


def test_an_hour_follows_the_forecast_until_it_begins():
    acc = ForecastAccuracy()
    acc.note_forecast(_at(DAY0, 7), _forecast(DAY0, 20.0))
    acc.note_forecast(_at(DAY0, 9, 30), _forecast(DAY0, 10.0))
    hours = acc.hourly[DAY0.isoformat()]
    assert hours[8]["forecast"] == 2000.0 and hours[9]["forecast"] == 2000.0
    assert hours[10]["forecast"] == 1000.0


def test_a_day_first_seen_in_daylight_still_records_its_later_hours():
    acc = ForecastAccuracy()
    acc.note_forecast(_at(DAY0, 11), _forecast(DAY0, 20.0))
    assert DAY0.isoformat() not in acc.days
    assert sorted(acc.hourly[DAY0.isoformat()]) == [12, 13, 14, 15, 16, 17]


def test_hours_are_dropped_with_the_days():
    acc = ForecastAccuracy()
    for i in range(KEEP_DAYS + 5):
        day = DAY0 + timedelta(days=i)
        acc.note_forecast(_at(day, 1), _forecast(day, 20.0))
    assert len(acc.hourly) == KEEP_DAYS
    assert DAY0.isoformat() not in acc.hourly


def test_hours_survive_a_restart():
    import json
    acc = ForecastAccuracy()
    _run_hours(acc, DAY0, 20.0, {8: 0.5, 9: 0.5, 10: 0.5})
    back = ForecastAccuracy.from_dict(json.loads(json.dumps(acc.to_dict())))
    assert back.today_ratio(_at(DAY0, 11)) == acc.today_ratio(_at(DAY0, 11))
    assert back.days == acc.days
    # A store from before the hours were kept, and one that is damaged.
    assert ForecastAccuracy.from_dict({"days": acc.days}).hourly == {}
    assert ForecastAccuracy.from_dict({"hourly": {"2026-06-01": {"8": 3}, "x": {}}}).hourly == {}


def test_the_days_are_judged_as_before():
    acc = ForecastAccuracy()
    for i in range(MIN_DAYS):
        _run_day(acc, DAY0 + timedelta(days=i), 20.0, 10.0)
    assert acc.summary(DAY0 + timedelta(days=MIN_DAYS))["typical"] == 0.5


def test_share_today():
    assert share_today(0.7, None) == 0.7
    assert share_today(0.7, 0.3) == pytest.approx(0.7 + TODAY_WEIGHT * (0.3 - 0.7))
    assert share_today(0.7, 0.0, weight=1.0) == 0.0
    assert share_today(0.9, 2.0) == MAX_SHARE              # never above the forecast


def test_window_ratio_and_rest_of_day():
    acc = ForecastAccuracy()
    _run_hours(acc, DAY0, 20.0, {h: 0.5 for h in range(8, 18)})
    hours = acc.hourly[DAY0.isoformat()]
    assert window_ratio(hours, 12, 2)["forecast_kwh"] == 4.0
    assert rest_of_day(hours, 12) == (pytest.approx(12.0), pytest.approx(6.0))


# ---- tools/forecast_backtest.py ----------------------------------------------

def _backtest_tool():
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[1] / "tools" / "forecast_backtest.py"
    spec = importlib.util.spec_from_file_location("forecast_backtest", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backtest_prefers_the_ratio_when_days_go_as_they_started():
    tool = _backtest_tool()
    acc = ForecastAccuracy()
    for i in range(10):
        day = DAY0 + timedelta(days=i)
        _run_hours(acc, day, 20.0, {h: (0.3 if i % 2 else 1.0) for h in range(8, 18)})
    result = tool.backtest(acc.hourly)
    assert result["typical"] == pytest.approx(0.65)
    assert result["table"][(3, 1.0)]["error"] == pytest.approx(0.0, abs=0.02)
    assert result["table"][(3, 0.0)]["error"] > 0.4


def test_backtest_reads_a_diagnostics_download(tmp_path, capsys):
    import json
    tool = _backtest_tool()
    acc = ForecastAccuracy()
    _run_hours(acc, DAY0, 20.0, {h: 0.5 for h in range(8, 18)})
    path = tmp_path / "diagnostics.json"
    path.write_text(json.dumps({"data": {"sun": {"forecast_hourly": acc.to_dict()["hourly"]}}}))
    assert tool.main(["forecast_backtest.py", str(path)]) == 0
    assert "1 days" in capsys.readouterr().out
    path.write_text("{}")
    assert tool.main(["forecast_backtest.py", str(path)]) == 1
