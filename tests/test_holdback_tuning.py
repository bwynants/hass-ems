"""Tests for the self-tuning hold-back: the replay, the groups and a simulated season."""
import random
from datetime import date, datetime, timedelta, timezone

import pytest

from ems_core import HourProfile, draw_ahead_amps, holdback
from ems_core.const import MODE_FORCED, MODE_UNMANAGED
from ems_core.holdback import (
    CHARGER_KEY, HoldbackReview, LEVEL_CAR, LEVEL_CAR_KIND, LEVEL_CHARGER,
    TUNE_DAILY_STEP, TUNE_MIN_NIGHTS, best_share, day_kind, replay_score,
)
from ems_core.models import ApplianceInput

D0 = date(2027, 5, 3)          # a Monday
TZ = timezone(timedelta(hours=2))


def _night(review, day, need, raw, offered, habit=0.9, car=None, share=0.7):
    """One reviewed solar day: what the night started from, then the sun."""
    review.note_start(day, need, raw, habit, share, car)
    if offered > 0:
        review.note_sun(day, offered, 3600, car)


def _season(review, days, night_of, start_share=0.7):
    """Run ``days`` days: tune in the morning, then live the day."""
    for i in range(days):
        day = D0 + timedelta(days=i)
        review.tune(day, start_share)
        night = night_of(i, day)
        if night is not None:
            _night(review, day, **night)
    review.tune(D0 + timedelta(days=days), start_share)


# ---- the replay ---------------------------------------------------------------

def test_replay_scores_covered_less_three_times_short():
    nights = [{"day": D0, "need": 10.0, "raw": 8.0, "offered": 3.0}]
    # Share 0.5: a plan of 4 kWh, 3 covered, 1 short -> 3 - 3 x 1 = 0.
    assert replay_score(nights, 0.5, D0) == pytest.approx(0.0)
    # Share 0.25: a plan of 2 kWh, all covered.
    assert replay_score(nights, 0.25, D0) == pytest.approx(2.0)
    # The need caps the plan: a 1 kWh need is covered whatever the share.
    small = [{"day": D0, "need": 1.0, "raw": 8.0, "offered": 3.0}]
    assert replay_score(small, 1.0, D0) == pytest.approx(1.0)


def test_replay_weighs_recent_nights_more():
    old = [{"day": D0 - timedelta(days=21), "need": 10.0, "raw": 10.0, "offered": 10.0}]
    assert replay_score(old, 1.0, D0) == pytest.approx(5.0)       # half after 21 days


def test_best_share_is_what_the_sun_delivered_on_most_nights():
    # The sun delivers 40 % of the estimate, every night.
    nights = [{"day": D0 - timedelta(days=i), "need": 20.0, "raw": 10.0, "offered": 4.0}
              for i in range(1, 15)]
    assert best_share(nights, D0, current=0.7) == 0.4


def test_best_share_on_a_tie_stays_closest_to_the_current_one():
    # The need caps the plan from share 0.3 on: 0.3 ... 1.0 all score the same.
    nights = [{"day": D0 - timedelta(days=i), "need": 3.0, "raw": 10.0, "offered": 10.0}
              for i in range(1, 15)]
    assert best_share(nights, D0, current=0.7) == 0.7
    assert best_share(nights, D0, current=0.1) == 0.3
    assert best_share(nights, D0, current=1.0) == 1.0


def test_day_kind_follows_the_habit():
    assert day_kind(None) is None
    assert day_kind(0.7) == "home"
    assert day_kind(0.69) == "sometimes"


# ---- what a night records -----------------------------------------------------

def test_note_start_is_kept_from_the_first_night_cycle():
    review = HoldbackReview()
    review.note_start(D0, 12.0, 8.0, 0.85, 0.7, car="Megane")
    review.note_start(D0, 2.0, 9.0, 0.5, 0.4, car="X1")          # later: the car has charged
    record = review.days[D0.isoformat()]
    assert (record["need"], record["raw"], record["habit"], record["share"], record["car"]) == (
        12.0, 8.0, 0.85, 0.7, "Megane")
    assert review.summary(0.1)[0]["share"] == 0.7


def test_sun_for_another_car_is_not_offered_to_the_nights_car():
    review = HoldbackReview()
    review.note_start(D0, 10.0, 8.0, 0.9, 0.7, car="X1")
    review.note_sun(D0, 3.0, 3600, car="Megane")                 # the cars were swapped
    assert review.days[D0.isoformat()]["offered"] == 0.0
    review.note_sun(D0, 3.0, 3600, car="X1")
    review.note_sun(D0, 1.0, 3600, car=None)                     # no car sensor reading: counts
    assert review.days[D0.isoformat()]["offered"] == 4.0


def test_nights_that_say_nothing_are_not_replayed():
    review = HoldbackReview()
    _night(review, D0, need=0.2, raw=8.0, offered=5.0)                        # nothing needed
    _night(review, D0 + timedelta(days=1), need=8.0, raw=0.3, offered=0.0)    # no sun expected
    _night(review, D0 + timedelta(days=2), need=8.0, raw=6.0, offered=5.0)
    review.note_sun(D0 + timedelta(days=3), 2.0, 3600)                        # no night noted
    usable = review.nights(D0 + timedelta(days=10))
    assert [n["day"] for n in usable] == [D0 + timedelta(days=2)]
    # Today is not replayed before it is over.
    assert review.nights(D0 + timedelta(days=2)) == []


def test_expected_sun_gives_the_unscaled_estimate_and_the_habit():
    night = datetime(2027, 5, 3, 23, 0, tzinfo=TZ)
    solar = {datetime(2027, 5, 4, h, tzinfo=TZ): 3500.0 for h in (10, 11, 12, 13)}
    house, presence = HourProfile(), HourProfile()
    for hour in range(24):
        house.buckets[(1, hour)] = [500.0, 4]
        presence.buckets[(1, hour)] = [1.0 if hour < 12 else 0.5, 4]
    est = holdback.expected_sun(night, holdback.horizon_end(night), solar, house, presence,
                                1.4, 3.7, caution=0.5)
    # 3 kW usable per hour: two hours for certain, two at one in two.
    assert est.raw_kwh == pytest.approx(9.0)
    assert est.kwh == pytest.approx(4.5)
    assert est.habit == pytest.approx(0.75)
    # Without a connected sensor there is no habit.
    est = holdback.expected_sun(night, holdback.horizon_end(night), solar, house, None, 1.4, 3.7)
    assert est.habit is None


# ---- the surplus that is really on offer ---------------------------------------

def _appliance(uid, priority, amps, on=True, mode=MODE_FORCED):
    return ApplianceInput(
        uid=uid, name=uid, priority=priority, min_amps=6, max_amps=16, mode=mode,
        has_fixed_amps=False, fixed_amps_value=None, fixed_amps_hold_seconds=120,
        partial_min_excess_amps=4.0, hysteresis_seconds=120, averaging_window_seconds=180,
        connected=True, entity_on=on, measured_amps=amps, has_power_sensor=True,
    )


def test_draw_ahead_is_what_the_appliances_served_first_take():
    apps = [_appliance("car", 100, 10.0), _appliance("boiler", 10, 8.0),
            _appliance("pump", 50, 4.0, on=False), _appliance("plug", 20, 3.0, mode=MODE_UNMANAGED)]
    assert draw_ahead_amps(apps) == {"boiler": 0.0, "plug": 8.0, "pump": 8.0, "car": 8.0}


# ---- tuning -------------------------------------------------------------------

def test_nothing_is_tuned_before_ten_usable_nights():
    review = HoldbackReview()
    _season(review, TUNE_MIN_NIGHTS - 1, lambda i, day: dict(need=20.0, raw=10.0, offered=4.0))
    assert review.tuned_share(None, 0.9) is None
    assert review.counts[CHARGER_KEY] == TUNE_MIN_NIGHTS - 1


def test_a_share_moves_at_most_a_step_a_day_and_once_a_day():
    review = HoldbackReview()
    for i in range(TUNE_MIN_NIGHTS):
        _night(review, D0 + timedelta(days=i), need=20.0, raw=10.0, offered=4.0)
    today = D0 + timedelta(days=TUNE_MIN_NIGHTS)
    review.tune(today, start_share=0.7)
    assert review.tuned_share(None, 0.9)[0] == pytest.approx(0.7 - TUNE_DAILY_STEP)
    review.tune(today, start_share=0.7)                          # the same day: no second step
    assert review.tuned_share(None, 0.9)[0] == pytest.approx(0.6)
    review.tune(today + timedelta(days=1), start_share=0.7)
    review.tune(today + timedelta(days=2), start_share=0.7)
    review.tune(today + timedelta(days=3), start_share=0.7)      # arrived: it stays
    assert review.tuned_share(None, 0.9)[0] == pytest.approx(0.4)


def test_the_most_specific_group_with_enough_nights_wins():
    review = HoldbackReview()
    # Twelve nights of the Megane on "usually home" days, six of the X1.
    for i in range(12):
        _night(review, D0 + timedelta(days=i), need=20.0, raw=10.0, offered=10.0,
               habit=0.9, car="Megane")
    for i in range(12, 18):
        _night(review, D0 + timedelta(days=i), need=20.0, raw=10.0, offered=2.0,
               habit=0.9, car="X1")
    review.tune(D0 + timedelta(days=18), start_share=0.7)
    assert review.tuned_share("Megane", 0.9)[1:] == (LEVEL_CAR_KIND, 12)
    # A "sometimes home" day of the Megane has no nights of its own: the car's.
    assert review.tuned_share("Megane", 0.3)[1:] == (LEVEL_CAR, 12)
    # The X1 has too few nights: the charger's share over all cars.
    assert review.tuned_share("X1", 0.9)[1:] == (LEVEL_CHARGER, 18)
    # No habit known: the kind of day is skipped.
    assert review.tuned_share("Megane", None)[1] == LEVEL_CAR


def test_tuning_survives_a_save_and_old_reviews_still_load():
    review = HoldbackReview()
    _season(review, 14, lambda i, day: dict(need=20.0, raw=10.0, offered=4.0, car="Megane"))
    restored = HoldbackReview.from_dict(review.to_dict())
    assert restored.tuned_share("Megane", 0.9) == review.tuned_share("Megane", 0.9)
    assert restored.nights(D0 + timedelta(days=14)) == review.nights(D0 + timedelta(days=14))
    # A review saved before the self-tuning: its days load and are not replayed.
    old = HoldbackReview.from_dict(
        {"days": {"2027-05-03": {"planned": 5.0, "offered": 3.0, "limit": 55.0, "target": 80.0}}}
    )
    assert old.nights(D0 + timedelta(days=5)) == []
    assert old.tuned_share(None, 0.9) is None
    assert HoldbackReview.from_dict({"days": {}, "tuned": {"shares": {"*": "x"}}}).shares == {}


# ---- a simulated season -------------------------------------------------------

def test_season_always_home_with_a_good_forecast_keeps_a_high_share():
    rng, review = random.Random(1), HoldbackReview()
    _season(review, 60, lambda i, day: dict(
        need=20.0, raw=10.0, offered=10.0 * rng.uniform(1.0, 1.3)))
    assert review.tuned_share(None, 0.9)[0] == 1.0


def test_season_with_a_forecast_running_high_settles_on_what_arrives():
    rng, review = random.Random(2), HoldbackReview()
    _season(review, 60, lambda i, day: dict(
        need=20.0, raw=10.0, offered=5.0 * rng.uniform(0.9, 1.1)))
    assert 0.4 <= review.tuned_share(None, 0.9)[0] <= 0.5


def test_season_with_a_car_away_at_random_holds_nothing_back():
    # Home one day in two: the estimate is already halved for it, and the sun
    # either brings twice that or nothing.
    rng, review = random.Random(3), HoldbackReview()
    _season(review, 60, lambda i, day: dict(
        need=20.0, raw=5.0, habit=0.5, offered=10.0 if rng.random() < 0.5 else 0.0))
    assert review.tuned_share(None, 0.5)[0] == 0.0


def test_season_with_a_four_day_week_tells_the_day_off_from_the_working_days():
    review = HoldbackReview()

    def night_of(i, day):
        if day.weekday() >= 4:                                  # Friday to Sunday at home
            return dict(need=20.0, raw=9.5, habit=0.95, offered=10.0)
        if day.weekday() == 0:                                  # the odd Monday at home
            return dict(need=20.0, raw=1.0, habit=0.1, offered=10.0 if i % 28 == 0 else 0.0)
        return dict(need=20.0, raw=1.0, habit=0.1, offered=0.0)

    _season(review, 70, night_of)
    assert review.tuned_share(None, 0.95)[0] == 1.0             # the Friday, like the weekend
    assert review.tuned_share(None, 0.1)[0] == 0.0


def test_season_with_two_cars_on_one_charger_tunes_them_apart():
    rng, review = random.Random(4), HoldbackReview()

    def night_of(i, day):
        if i % 2 == 0:                  # the plug-in hybrid: a small need, always home
            return dict(need=3.0, raw=8.0, habit=0.9, car="X1", offered=9.0)
        return dict(need=30.0, raw=8.0, habit=0.9, car="Megane",
                    offered=9.0 if rng.random() < 0.5 else 0.0)

    _season(review, 90, night_of)
    megane, x1 = review.tuned_share("Megane", 0.9), review.tuned_share("X1", 0.9)
    assert megane[0] == 0.0 and megane[1] == LEVEL_CAR_KIND
    # The X1's need caps its plan: nothing argues for a change, the share stays.
    assert x1[0] == 0.7 and x1[1] == LEVEL_CAR_KIND


def test_a_share_that_fell_to_zero_climbs_back_when_the_sun_delivers_again():
    review = HoldbackReview()
    _season(review, 30, lambda i, day: dict(need=20.0, raw=10.0, offered=0.0))
    assert review.tuned_share(None, 0.9)[0] == 0.0
    # The replay does not depend on the share in force: it keeps learning.
    start = D0 + timedelta(days=30)
    for i in range(60):
        day = start + timedelta(days=i)
        review.tune(day, 0.7)
        _night(review, day, need=20.0, raw=10.0, offered=10.0, share=0.0)
    review.tune(start + timedelta(days=60), 0.7)
    assert review.tuned_share(None, 0.9)[0] == 1.0
