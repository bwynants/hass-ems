"""Tests for the learned hour profiles and the sun hold-back calculation."""
from datetime import datetime, timedelta, timezone, date

import pytest

from ems_core import HourProfile, holdback
from ems_core.optimizer import optimize
from ems_core.models import ApplianceInput, ApplianceState, EnergyInput
from ems_core.const import MODE_OFF_PEAK, MODE_FORCED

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
    assert holdback.solar_day(MON.replace(hour=19, minute=59)) == date(2026, 12, 7)
    assert holdback.solar_day(MON.replace(hour=20)) == date(2026, 12, 8)
    assert holdback.solar_day(MON.replace(hour=3)) == date(2026, 12, 7)


def test_horizon_is_the_end_of_the_solar_day_or_the_needed_by_time():
    night = MON.replace(hour=23)
    assert holdback.horizon_end(night) == datetime(2026, 12, 8, 20, 0, tzinfo=TZ)
    needed = datetime(2026, 12, 8, 7, 30, tzinfo=TZ)
    assert holdback.horizon_end(night, needed) == needed
    # A needed-by time already past, or beyond the solar day, changes nothing.
    assert holdback.horizon_end(night, MON) == datetime(2026, 12, 8, 20, 0, tzinfo=TZ)
    later = datetime(2026, 12, 9, 7, 30, tzinfo=TZ)
    assert holdback.horizon_end(night, later) == datetime(2026, 12, 8, 20, 0, tzinfo=TZ)


def test_once_todays_sun_is_over_the_evening_belongs_to_tomorrow():
    # Winter Saturday 17:00: nothing left in today's forecast, sun tomorrow.
    sat = datetime(2026, 12, 12, 17, 0, tzinfo=TZ)
    solar = {datetime(2026, 12, 12, 12, tzinfo=TZ): 3000.0,
             datetime(2026, 12, 13, 12, tzinfo=TZ): 3000.0}
    assert holdback.solar_day(sat, solar) == date(2026, 12, 13)
    assert holdback.horizon_end(sat, None, solar) == datetime(2026, 12, 13, 20, 0, tzinfo=TZ)
    # At noon the same day there is still sun to come: today counts.
    noon = sat.replace(hour=12, minute=30)
    assert holdback.solar_day(noon, solar) == date(2026, 12, 12)
    # Without a forecast the plain evening rule stands.
    assert holdback.solar_day(sat) == date(2026, 12, 12)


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
    est = holdback.expected_sun(
        night, holdback.horizon_end(night), solar, _flat(500.0), None,
        min_kw=1.4, max_kw=3.7, caution=1.0,
    )
    # 10h: 0.5 kW surplus, under the minimum -> 0. 11h: 1.9. 12h: 5.5 -> 3.7.
    # 13h: 2.5.
    assert round(est.kwh, 3) == 1.9 + 3.7 + 2.5
    assert est.complete
    assert [h[0].hour for h in est.hours] == [10, 11, 12, 13]


def test_expected_sun_is_weighted_by_presence_and_caution():
    night = MON.replace(hour=23)
    solar = _forecast(TUE, {12: 3.5})
    est = holdback.expected_sun(night, holdback.horizon_end(night), solar,
                                _flat(500.0), _flat(0.5), 1.4, 3.7, caution=0.7)
    assert round(est.kwh, 4) == round(3.0 * 0.5 * 0.7, 4)
    # A car never seen plugged in at that hour: nothing is counted on.
    est = holdback.expected_sun(night, holdback.horizon_end(night), solar,
                                _flat(500.0), HourProfile(), 1.4, 3.7)
    assert est.kwh == 0.0


def test_expected_sun_stops_at_needed_by_and_takes_part_of_the_running_hour():
    solar = _forecast(TUE, {11: 3.5, 12: 3.5, 13: 3.5})
    morning = datetime(2026, 12, 8, 11, 30, tzinfo=TZ)
    needed = datetime(2026, 12, 8, 12, 30, tzinfo=TZ)
    est = holdback.expected_sun(morning, holdback.horizon_end(morning, needed), solar,
                                _flat(500.0), None, 1.4, 3.7, caution=1.0)
    # Half of 11h and half of 12h, 3 kW each.
    assert round(est.kwh, 3) == 3.0
    # Needed before daylight: nothing to wait for.
    night = MON.replace(hour=23)
    early = datetime(2026, 12, 8, 7, 0, tzinfo=TZ)
    est = holdback.expected_sun(night, holdback.horizon_end(night, early), solar,
                                _flat(500.0), None, 1.4, 3.7)
    assert est.kwh == 0.0


def test_expected_sun_without_a_house_figure_is_incomplete_and_counts_nothing():
    night = MON.replace(hour=23)
    est = holdback.expected_sun(night, holdback.horizon_end(night),
                                _forecast(TUE, {12: 5.0}), HourProfile(), None, 1.4, 3.7)
    assert est.kwh == 0.0 and not est.complete


def test_hourly_wh_adds_arrays_and_half_hours_across_time_zones():
    utc = timezone.utc
    a = {datetime(2026, 12, 8, 11, 0, tzinfo=utc): 400.0,
         datetime(2026, 12, 8, 11, 30, tzinfo=utc): 600.0}
    b = {datetime(2026, 12, 8, 12, 0, tzinfo=TZ): 250.0, datetime(2026, 12, 8, 9, tzinfo=utc): None}
    total = holdback.hourly_wh([a, b])
    assert total == {datetime(2026, 12, 8, 11, 0, tzinfo=utc): 1250.0}


# ---- the plan ---------------------------------------------------------------

def test_need_and_grid_soc_limit():
    assert holdback.need_kwh(40.0, 80.0, 60.0) == 24.0
    assert holdback.need_kwh(90.0, 80.0, 60.0) == 0.0
    assert holdback.need_kwh(None, 80.0, 60.0) is None
    # 15 kWh of sun on a 60 kWh battery is 25 %: the night charges to 55 %.
    assert holdback.grid_soc_limit(80.0, 60.0, 15.0) == 55.0
    assert holdback.grid_soc_limit(80.0, 60.0, 0.0) == 80.0
    assert holdback.grid_soc_limit(80.0, 10.0, 15.0) == 0.0
    assert holdback.grid_soc_limit(80.0, 0.0, 15.0) == 80.0


# ---- the review -------------------------------------------------------------

def test_review_notes_the_plan_once_and_sums_what_the_sun_offered():
    review = holdback.HoldbackReview()
    review.note_night(TUE, soc=50.0, limit=55.0, target=80.0, capacity_kwh=60.0)
    assert review.days[TUE.isoformat()]["planned"] is None      # not at the limit yet
    review.note_night(TUE, 55.0, 55.0, 80.0, 60.0, car="Megane")
    review.note_night(TUE, 70.0, 55.0, 80.0, 60.0, car="X1")    # later cycles change nothing
    assert review.days[TUE.isoformat()]["planned"] == 15.0
    for _ in range(360):                                         # one hour at 3 kW
        review.note_sun(TUE, 3.0, 10)
    row = review.summary(0.10)[0]
    assert row == {"day": "2026-12-08", "car": "Megane", "share": None,
                   "planned_kwh": 15.0, "offered_kwh": 3.0,
                   "covered_kwh": 3.0, "short_kwh": 12.0, "saving": 0.3}


def test_review_keeps_the_car_across_a_save():
    review = holdback.HoldbackReview()
    review.note_night(TUE, 55.0, 55.0, 80.0, 60.0, car="Megane")
    restored = holdback.HoldbackReview.from_dict(review.to_dict())
    assert restored.summary(0.10)[0]["car"] == "Megane"
    # A review saved before cars were noted still loads.
    old = holdback.HoldbackReview.from_dict(
        {"days": {"2026-12-08": {"planned": 15.0, "offered": 3.0, "limit": 55.0, "target": 80.0}}}
    )
    assert old.summary(0.10)[0]["car"] is None


def test_a_night_charged_once_is_left_out_of_the_review_and_the_tuning():
    review = holdback.HoldbackReview()
    review.note_start(TUE, need_kwh=18.0, raw_kwh=20.0, habit=0.9, share=0.7, car="Megane")
    review.note_night(TUE, 55.0, 55.0, 80.0, 60.0, car="Megane")
    assert review.days[TUE.isoformat()]["planned"] == 15.0
    # A one-off charge in that night: what was noted goes, nothing is added.
    review.note_override(TUE)
    review.note_start(TUE, 18.0, 20.0, 0.9, 0.7, car="Megane")
    review.note_night(TUE, 70.0, 55.0, 80.0, 60.0, car="Megane")
    record = review.days[TUE.isoformat()]
    assert record["skipped"] is True
    assert record["planned"] is None and record["need"] is None
    for _ in range(360):
        review.note_sun(TUE, 3.0, 10)
    row = review.summary(0.10)[0]
    assert (row["planned_kwh"], row["short_kwh"], row["saving"]) == (0.0, 0.0, 0.0)
    assert review.nights(TUE + timedelta(days=1)) == []
    # It stays left out across a save.
    restored = holdback.HoldbackReview.from_dict(review.to_dict())
    restored.note_night(TUE, 70.0, 55.0, 80.0, 60.0)
    assert restored.days[TUE.isoformat()]["planned"] is None


def test_review_without_a_holdback_plans_nothing_and_keeps_ninety_days():
    review = holdback.HoldbackReview()
    review.note_night(TUE, 80.0, 80.0, 80.0, 60.0)               # limit at the target
    assert review.summary(0.1)[0]["planned_kwh"] == 0.0
    for i in range(100):
        review.note_sun(TUE + timedelta(days=i), 1.0, 10)
    assert len(review.days) == holdback.REVIEW_DAYS
    restored = holdback.HoldbackReview.from_dict(review.to_dict())
    assert restored.summary(0.1) == review.summary(0.1)


# ---- the optimizer hook -----------------------------------------------------

T_NIGHT = datetime(2026, 12, 7, 23, 0, 0)


def _car(**kw):
    base = dict(
        uid="car", name="Car", priority=1, min_amps=6, max_amps=16, mode=MODE_OFF_PEAK,
        has_fixed_amps=True, fixed_amps_value=6.0, fixed_amps_hold_seconds=120,
        partial_min_excess_amps=4.0, hysteresis_seconds=120, averaging_window_seconds=180,
        connected=True, entity_on=False, measured_amps=0.0, has_power_sensor=True,
        soc=50.0,
    )
    base.update(kw)
    return ApplianceInput(**base)


def _night(**kw):
    base = dict(grid_w=500.0, solar_w=0.0, house_load_w=0.0, voltage=230, off_peak=True,
                cost_peak=0.40, cost_offpeak=0.20, gain_peak=0.10, gain_offpeak=0.10)
    base.update(kw)
    return EnergyInput(**base)


def _decide(app, energy=None, excess=-2.0, peak=20.0, states=None):
    res = optimize([app], {} if states is None else states, excess_amps=excess,
                   peak_amps=peak, energy=energy or _night(), now=T_NIGHT)
    return res, res.decisions[0]


def test_below_the_limit_the_night_charges_as_always():
    res, d = _decide(_car(soc=50.0, grid_soc_limit=55.0))
    assert res.active == ["car"] and d.reason == "off_peak_tariff"
    res, d = _decide(_car(soc=50.0))          # no limit at all
    assert res.active == ["car"]


def test_at_the_limit_the_night_stops_and_says_why():
    res, d = _decide(_car(soc=55.0, grid_soc_limit=55.0))
    assert res.active == [] and (d.on, d.reason) == (False, "sun_holdback")


def test_a_running_car_reaching_the_limit_is_stopped_after_the_switch_delay():
    states = {"car": ApplianceState(is_on=True, last_change=T_NIGHT - timedelta(hours=1),
                                    last_fixed_amps=12.0)}
    app = _car(soc=55.0, grid_soc_limit=55.0, entity_on=True, measured_amps=12.0,
               fixed_amps_value=12.0)
    res, d = _decide(app, excess=10.0, states=states)
    # excess here is the add-back of its own draw, not sun: the night grid
    # scaling is off, so it runs on the surplus rules and stops.
    assert d.reason in ("solar", "sun_holdback", "stop_delayed")
    res, d = _decide(app, excess=-2.0, states=states)
    assert res.active == [] and d.reason == "sun_holdback"


def test_held_back_car_still_takes_real_surplus():
    day = _night(solar_w=4000.0, grid_w=-2300.0)
    res, d = _decide(_car(soc=60.0, grid_soc_limit=55.0), energy=day, excess=10.0)
    assert res.active == ["car"] and d.reason == "solar"


def test_unknown_soc_never_holds_back_and_forced_ignores_the_limit():
    res, _ = _decide(_car(soc=None, grid_soc_limit=55.0))
    assert res.active == ["car"]
    res, d = _decide(_car(mode=MODE_FORCED, soc=90.0, grid_soc_limit=55.0))
    assert res.active == ["car"]
    # The car-SoC force rule wins over the hold-back.
    res, d = _decide(_car(soc=20.0, grid_soc_limit=10.0, force_charge_below_soc=30.0))
    assert res.active == ["car"] and d.reason in ("soc_forced", "peak_limited")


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
    house, presence = HourProfile(), HourProfile()
    _learn_week(house, MON, 3, lambda m: 500.0, lambda m: m.weekday() < 4)
    _learn_week(presence, MON, 3, lambda m: 0.0 if m.weekday() < 4 else 1.0,
                lambda m: m.weekday() < 4)
    tuesday = date(2026, 12, 29)
    night = datetime(2026, 12, 28, 23, 0, tzinfo=TZ)
    solar = _forecast(tuesday, {12: 3.5})
    args = (night, holdback.horizon_end(night), solar, house, presence, 1.4, 3.7)
    # An ordinary Tuesday: the car is at work, nothing is expected.
    assert holdback.expected_sun(*args, caution=1.0).kwh == 0.0
    assert holdback.expected_sun(*args, caution=1.0, workdays={tuesday: True}).kwh == 0.0
    # The sensor says it is a holiday: the car is expected to be home.
    est = holdback.expected_sun(*args, caution=1.0, workdays={tuesday: False})
    assert est.kwh == pytest.approx(3.0) and est.habit == pytest.approx(1.0)


# ---- a habit per car ---------------------------------------------------------

def test_a_cars_own_habit_stands_over_the_chargers_where_it_is_known():
    from ems_core import LayeredProfile
    charger, megane = HourProfile(), HourProfile()
    charger.buckets[(1, 12)] = [1.0, 4]            # some car is always there on Tuesday noon
    charger.buckets[(1, 15)] = [1.0, 4]
    megane.buckets[(1, 12)] = [0.0, 4]             # but never the Megane
    layered = LayeredProfile(megane, charger)
    assert layered.expect(1, 12) == 0.0
    # The Megane has no figure for 15h on any day yet: the charger's stands in.
    assert layered.expect(1, 15) == 1.0
    # Nothing known anywhere.
    assert LayeredProfile(HourProfile(), None).expect(1, 12) is None
    assert LayeredProfile(HourProfile(), HourProfile()).expect(1, 12) is None


def test_expected_sun_uses_the_connected_cars_habit():
    from ems_core import LayeredProfile
    charger, x1, megane = HourProfile(), HourProfile(), HourProfile()
    for hour in range(24):
        charger.buckets[(1, hour)] = [1.0, 4]      # one of the two is always plugged in
        x1.buckets[(1, hour)] = [1.0 if hour < 12 else 0.0, 4]
        megane.buckets[(1, hour)] = [0.0 if hour < 12 else 1.0, 4]
    night = MON.replace(hour=23)
    solar = _forecast(TUE, {10: 3.5, 11: 3.5, 12: 3.5, 13: 3.5})
    args = (night, holdback.horizon_end(night), solar, _flat(500.0))

    def estimate(presence):
        return holdback.expected_sun(*args, presence, 1.4, 3.7, caution=1.0)

    assert estimate(charger).kwh == pytest.approx(12.0)
    assert estimate(LayeredProfile(x1, charger)).kwh == pytest.approx(6.0)
    assert estimate(LayeredProfile(x1, charger)).habit == pytest.approx(0.5)
    assert estimate(LayeredProfile(megane, charger)).kwh == pytest.approx(6.0)
