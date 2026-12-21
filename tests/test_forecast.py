"""Tests for the learned hour profiles and the solar forecast arithmetic."""
from datetime import datetime, timedelta, timezone, date

import pytest

from ems_core import HourProfile, forecast

TZ = timezone(timedelta(hours=1))
# Monday 2026-12-07.
MON = datetime(2026, 12, 7, 0, 0, tzinfo=TZ)


def _feed_hour(profile, start, value, seconds=3600):
    for i in range(seconds // 10):
        profile.observe(start + timedelta(seconds=10 * i), value, 10)


def _close(profile, after):
    profile.observe(after, None, 10)


# ---- HourProfile ------------------------------------------------------------

def test_profile_learns_a_bucket_after_two_hours_of_it():
    p = HourProfile()
    _feed_hour(p, MON.replace(hour=12), 400.0)
    _close(p, MON.replace(hour=13))
    assert p.expect(0, 12) is None            # one sample is not a habit
    _feed_hour(p, MON.replace(hour=12) + timedelta(days=7), 600.0)
    _close(p, MON.replace(hour=13) + timedelta(days=7))
    assert p.expect(0, 12) == 500.0


def test_profile_falls_back_to_days_of_the_same_kind_then_all_days():
    p = HourProfile()
    _feed_hour(p, MON.replace(hour=9), 300.0)                        # Monday
    _feed_hour(p, MON.replace(hour=9) + timedelta(days=1), 500.0)    # Tuesday
    _close(p, MON + timedelta(days=2))
    # Wednesday 09:00 was never seen: the working-day mean stands in.
    assert p.expect(2, 9) == 400.0
    # Saturday has no weekend data: all days stand in.
    assert p.expect(5, 9) == 400.0
    _feed_hour(p, MON.replace(hour=9) + timedelta(days=5), 1000.0)   # Saturday
    _feed_hour(p, MON.replace(hour=9) + timedelta(days=6), 2000.0)   # Sunday
    _close(p, MON + timedelta(days=7))
    assert p.expect(5, 9) == 1500.0
    assert p.expect(2, 9) == 400.0


def test_profile_skips_hours_that_were_mostly_gaps():
    p = HourProfile()
    for week in range(2):
        _feed_hour(p, MON.replace(hour=3) + timedelta(days=7 * week), 100.0, seconds=600)
        _close(p, MON.replace(hour=4) + timedelta(days=7 * week))
    assert p.expect(0, 3) is None


def test_profile_follows_a_changed_routine():
    p = HourProfile()
    for week in range(8):
        _feed_hour(p, MON.replace(hour=10) + timedelta(days=7 * week), 0.0)
    for week in range(8, 16):
        _feed_hour(p, MON.replace(hour=10) + timedelta(days=7 * week), 1.0)
    _close(p, MON + timedelta(days=7 * 17))
    assert p.expect(0, 10) > 0.6


def test_profile_survives_a_restart_mid_hour():
    p = HourProfile()
    _feed_hour(p, MON.replace(hour=12), 400.0)
    _feed_hour(p, MON.replace(hour=12) + timedelta(days=7), 600.0, seconds=1800)
    restored = HourProfile.from_dict(p.to_dict())
    start = MON.replace(hour=12, minute=30) + timedelta(days=7)
    _feed_hour(restored, start, 600.0, seconds=1800)
    _close(restored, MON.replace(hour=13) + timedelta(days=7))
    assert restored.expect(0, 12) == 500.0
    assert HourProfile.from_dict(None).buckets == {}
    assert HourProfile.from_dict({"buckets": {"bad": 1}}).buckets == {}


# ---- the solar day and the horizon ------------------------------------------

def test_solar_day_rolls_over_in_the_evening():
    assert forecast.solar_day(MON.replace(hour=19, minute=59)) == date(2026, 12, 7)
    assert forecast.solar_day(MON.replace(hour=20)) == date(2026, 12, 8)
    assert forecast.solar_day(MON.replace(hour=3)) == date(2026, 12, 7)


def test_horizon_is_the_end_of_the_solar_day():
    night = MON.replace(hour=23)
    assert forecast.horizon_end(night) == datetime(2026, 12, 8, 20, 0, tzinfo=TZ)
    assert forecast.horizon_end(MON.replace(hour=9)) == datetime(2026, 12, 7, 20, 0, tzinfo=TZ)


def test_once_todays_sun_is_over_the_evening_belongs_to_tomorrow():
    # Winter Saturday 17:00: nothing left in today's forecast, sun tomorrow.
    sat = datetime(2026, 12, 12, 17, 0, tzinfo=TZ)
    solar = {datetime(2026, 12, 12, 12, tzinfo=TZ): 3000.0,
             datetime(2026, 12, 13, 12, tzinfo=TZ): 3000.0}
    assert forecast.solar_day(sat, solar) == date(2026, 12, 13)
    assert forecast.horizon_end(sat, solar) == datetime(2026, 12, 13, 20, 0, tzinfo=TZ)
    # At noon the same day there is still sun to come: today counts.
    noon = sat.replace(hour=12, minute=30)
    assert forecast.solar_day(noon, solar) == date(2026, 12, 12)
    # Without a forecast the plain evening rule stands.
    assert forecast.solar_day(sat) == date(2026, 12, 12)


# ---- expected sun -----------------------------------------------------------

def _flat(value):
    p = HourProfile()
    for day in range(7):
        for hour in range(24):
            p.buckets[(day, hour)] = [value, 4]
    return p


def _forecast(day, kwh_by_hour):
    return {datetime(day.year, day.month, day.day, h, tzinfo=TZ): kwh * 1000.0
            for h, kwh in kwh_by_hour.items()}


TUE = date(2026, 12, 8)


def test_expected_sun_counts_surplus_over_the_minimum_capped_at_the_maximum():
    night = MON.replace(hour=23)
    solar = _forecast(TUE, {10: 1.0, 11: 2.4, 12: 6.0, 13: 3.0})
    est = forecast.expected_sun(
        night, forecast.horizon_end(night), solar, _flat(500.0),
        min_kw=1.4, max_kw=3.7, caution=1.0,
    )
    # 10h: 0.5 kW surplus, under the minimum -> 0. 11h: 1.9. 12h: 5.5 -> 3.7.
    # 13h: 2.5.
    assert round(est.kwh, 3) == 1.9 + 3.7 + 2.5
    assert est.complete
    assert [h[0].hour for h in est.hours] == [10, 11, 12, 13]
    # Per hour: local start, solar kWh, house kW, counted kWh, share.
    assert est.hours[2] == (datetime(2026, 12, 8, 12, tzinfo=TZ), 6.0, 0.5, 3.7, 1.0)


def test_the_share_is_taken_of_the_sun_not_of_the_surplus():
    night = MON.replace(hour=23)
    solar = _forecast(TUE, {12: 3.5})
    est = forecast.expected_sun(night, forecast.horizon_end(night), solar,
                                _flat(500.0), 1.4, 3.7, caution=0.7)
    # 70 % of 3.5 kW is 2.45; the house still takes its 0.5.
    assert est.kwh == pytest.approx(3.5 * 0.7 - 0.5)
    assert est.raw_kwh == pytest.approx(3.0)
    # The default caution.
    est = forecast.expected_sun(night, forecast.horizon_end(night), solar,
                                _flat(500.0), 1.4, 3.7)
    assert est.kwh == pytest.approx(3.5 * forecast.DEFAULT_CAUTION - 0.5)
    # What is left of the sun no longer covers the minimum: nothing.
    est = forecast.expected_sun(night, forecast.horizon_end(night), solar,
                                _flat(500.0), 1.4, 3.7, caution=0.5)
    assert est.kwh == 0.0 and est.raw_kwh == pytest.approx(3.0)
    # The maximum caps what is counted, not the forecast.
    est = forecast.expected_sun(night, forecast.horizon_end(night),
                                _forecast(TUE, {12: 10.0}), _flat(500.0), 1.4, 3.7, caution=0.7)
    assert est.kwh == pytest.approx(3.7)


def test_a_day_with_a_share_of_its_own():
    # Tuesday 11:00, a dull morning behind it; Wednesday is still a forecast.
    wed = date(2026, 12, 9)
    solar = {**_forecast(TUE, {12: 4.0, 13: 4.0}), **_forecast(wed, {12: 4.0})}
    now = datetime(2026, 12, 8, 11, 0, tzinfo=TZ)
    end = datetime(2026, 12, 9, 20, 0, tzinfo=TZ)
    est = forecast.expected_sun(now, end, solar, _flat(1000.0), 0.0, 3.7,
                                caution=0.8, shares={TUE: 0.4})
    # Today: 0.4 × 4 − 1 = 0.6 kW, twice. Tomorrow: 0.8 × 4 − 1 = 2.2 kW.
    assert est.kwh == pytest.approx(0.6 * 2 + 2.2)
    assert [h[4] for h in est.hours] == [0.4, 0.4, 0.8]
    # A bright day: more than the learned share, for today only.
    est = forecast.expected_sun(now, end, solar, _flat(1000.0), 0.0, 3.7,
                                caution=0.8, shares={TUE: 1.0})
    assert est.kwh == pytest.approx(3.0 * 2 + 2.2)


def test_expected_sun_stops_at_the_end_and_takes_part_of_the_running_hour():
    solar = _forecast(TUE, {11: 3.5, 12: 3.5, 13: 3.5})
    morning = datetime(2026, 12, 8, 11, 30, tzinfo=TZ)
    end = datetime(2026, 12, 8, 12, 30, tzinfo=TZ)
    est = forecast.expected_sun(morning, end, solar, _flat(500.0), 1.4, 3.7, caution=1.0)
    # Half of 11h and half of 12h, 3 kW each.
    assert round(est.kwh, 3) == 3.0
    # An end before daylight: nothing to count.
    night = MON.replace(hour=23)
    early = datetime(2026, 12, 8, 7, 0, tzinfo=TZ)
    est = forecast.expected_sun(night, early, solar, _flat(500.0), 1.4, 3.7)
    assert est.kwh == 0.0


def test_expected_sun_without_a_house_figure_is_incomplete_and_counts_nothing():
    night = MON.replace(hour=23)
    est = forecast.expected_sun(night, forecast.horizon_end(night),
                                _forecast(TUE, {12: 5.0}), HourProfile(), 1.4, 3.7)
    assert est.kwh == 0.0 and not est.complete


def test_hourly_wh_adds_arrays_and_half_hours_across_time_zones():
    utc = timezone.utc
    a = {datetime(2026, 12, 8, 11, 0, tzinfo=utc): 400.0,
         datetime(2026, 12, 8, 11, 30, tzinfo=utc): 600.0}
    b = {datetime(2026, 12, 8, 12, 0, tzinfo=TZ): 250.0, datetime(2026, 12, 8, 9, tzinfo=utc): None}
    total = forecast.hourly_wh([a, b])
    assert total == {datetime(2026, 12, 8, 11, 0, tzinfo=utc): 1250.0}


# ---- working days and days off ----------------------------------------------

def _learn_week(profile, start, weeks, value_of, workday_of):
    """Feed whole hours for ``weeks`` weeks from Monday ``start``."""
    for day in range(7 * weeks):
        for hour in (10, 12):
            moment = start.replace(hour=hour) + timedelta(days=day)
            for i in range(360):
                profile.observe(moment + timedelta(seconds=10 * i),
                                value_of(moment), 10, workday_of(moment))
    profile.observe(start + timedelta(days=7 * weeks), None, 10)


def test_profile_learns_which_weekdays_are_working_days():
    p = HourProfile()
    # A four-day week: Friday to Sunday at home.
    _learn_week(p, MON, 3, lambda m: 0.0 if m.weekday() < 4 else 1.0,
                lambda m: m.weekday() < 4)
    assert p.usually_workday(1) is True and p.usually_workday(4) is False
    assert HourProfile().usually_workday(1) is None
    # An ordinary Tuesday and an ordinary Friday: the weekday's own habit.
    assert p.expect(1, 12, workday=True) == 0.0
    assert p.expect(4, 12, workday=False) == 1.0
    # Without a word from the sensor nothing changes.
    assert p.expect(1, 12) == 0.0


def test_a_holiday_on_a_working_weekday_goes_like_a_day_off_and_the_reverse():
    p = HourProfile()
    _learn_week(p, MON, 3, lambda m: 0.0 if m.weekday() < 4 else 1.0,
                lambda m: m.weekday() < 4)
    assert p.expect(1, 12, workday=False) == 1.0        # a public holiday on a Tuesday
    assert p.expect(5, 12, workday=True) == 0.0         # a working Saturday


def test_a_weekday_not_seen_yet_takes_its_kind_of_day_before_the_calendar():
    p = HourProfile()
    # Only Monday and Saturday seen, each twice.
    for week in range(2):
        for day, value, workday in ((0, 0.2, True), (5, 0.9, False)):
            moment = MON.replace(hour=12) + timedelta(days=day + 7 * week)
            for i in range(360):
                p.observe(moment + timedelta(seconds=10 * i), value, 10, workday)
    p.observe(MON + timedelta(days=21), None, 10)
    assert p.expect(4, 12, workday=False) == pytest.approx(0.9)   # a Friday off, never seen
    assert p.expect(4, 12) == pytest.approx(0.2)                  # by the calendar: a weekday


def test_profile_with_working_days_survives_a_save_and_old_profiles_load():
    p = HourProfile()
    _learn_week(p, MON, 3, lambda m: 0.0 if m.weekday() < 4 else 1.0,
                lambda m: m.weekday() < 4)
    restored = HourProfile.from_dict(p.to_dict())
    assert restored.kinds == p.kinds and restored.buckets == p.buckets
    assert restored.expect(1, 12, workday=False) == 1.0
    old = HourProfile.from_dict({"buckets": {"1:12": [0.4, 3]}})
    assert old.kinds == {} and old.expect(1, 12, workday=False) == 0.4
    # The two kinds of day are not weekdays: they do not count as learned hours.
    assert HourProfile.from_dict({"buckets": {"7:12": [0.4, 3]}}).learned_hours == 0


def test_expected_sun_treats_a_holiday_as_a_day_off():
    house = HourProfile()
    # The house draws little on a working day and a lot on a day off.
    _learn_week(house, MON, 3, lambda m: 500.0 if m.weekday() < 4 else 2500.0,
                lambda m: m.weekday() < 4)
    tuesday = date(2026, 12, 29)
    night = datetime(2026, 12, 28, 23, 0, tzinfo=TZ)
    solar = _forecast(tuesday, {12: 3.5})
    args = (night, forecast.horizon_end(night), solar, house, 1.4, 3.7)
    # An ordinary Tuesday: 3 kW of surplus.
    assert forecast.expected_sun(*args, caution=1.0).kwh == pytest.approx(3.0)
    assert forecast.expected_sun(*args, caution=1.0, workdays={tuesday: True}).kwh == pytest.approx(3.0)
    # The sensor says it is a holiday: the house takes most of the sun, and
    # what is left is under the minimum.
    est = forecast.expected_sun(*args, caution=1.0, workdays={tuesday: False})
    assert est.kwh == 0.0 and est.complete
