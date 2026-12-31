"""The home battery's decision core (ems_core.battery)."""
import json
import pathlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from ems_core import battery
from ems_core.battery import (
    BatteryContext, BatteryInput, BatteryState, decide, readings,
)
from ems_core.const import (
    DEMAND_PROJECTION_SKIP_SECONDS, DEMAND_QUARTER_SECONDS,
    MODE_FORCED, MODE_FULL_SOLAR, MODE_OFF_PEAK, MODE_PARTIAL_SOLAR, MODE_UNMANAGED,
    NOT_CONSUMING_AMPS,
)
from ems_core.demand import rest_of_quarter_kw

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def batt(**kw) -> BatteryInput:
    base = dict(
        uid="b", name="Battery", mode=MODE_FULL_SOLAR, priority=50, soc=50.0,
        charge_w=0.0, discharge_w=0.0, max_charge_w=3500.0, max_discharge_w=3500.0,
        reserve_soc=20.0, floor_soc=5.0,
    )
    base.update(kw)
    return BatteryInput(**base)


def ctx(surplus_w=0.0, **kw) -> BatteryContext:
    return BatteryContext(surplus_w=surplus_w, **kw)


def run(b, c, state=None, now=NOW):
    state = state if state is not None else BatteryState()
    readings(b, state, now)
    return decide(b, state, c, now), state


# ---- the sun ---------------------------------------------------------------

def test_charges_on_the_surplus():
    d, _ = run(batt(), ctx(1800.0))
    assert (d.power_w, d.reason, d.write) == (1800.0, battery.REASON_CHARGING_SOLAR, True)
    assert d.claim_w == 1800.0


def test_charge_is_capped_at_its_maximum_and_the_rest_is_left():
    d, _ = run(batt(), ctx(5000.0))
    assert d.power_w == 3500.0
    assert d.claim_w == 3500.0


def test_a_full_battery_takes_nothing():
    d, _ = run(batt(soc=100.0), ctx(2000.0))
    assert (d.power_w, d.reason, d.claim_w) == (0.0, battery.REASON_FULL, 0.0)


def test_above_the_reserve_the_appliances_ahead_come_first():
    d, _ = run(batt(), ctx(3000.0, ahead_w=2200.0))
    assert d.power_w == 800.0
    assert d.first is False


def test_below_the_reserve_it_takes_the_sun_before_everything():
    d, _ = run(batt(soc=15.0), ctx(3000.0, ahead_w=2200.0, dual_tariff=True))
    assert d.power_w == 3000.0
    assert d.first is True


def test_a_trickle_is_not_worth_starting_for():
    d, _ = run(batt(), ctx(20.0))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_IDLE)


# ---- the house -------------------------------------------------------------

def test_discharges_for_the_house_above_the_reserve():
    d, _ = run(batt(), ctx(-900.0))
    assert (d.power_w, d.reason) == (-900.0, battery.REASON_DISCHARGING)
    assert d.claim_w == 0.0


def test_the_tariff_makes_no_difference_to_discharging():
    for off_peak in (True, False):
        d, _ = run(batt(), ctx(-900.0, off_peak=off_peak, dual_tariff=True))
        assert d.power_w == -900.0


def test_never_discharges_for_a_car():
    # 4 kW short, all of it a car on grid power: `surplus_w` has the managed
    # appliances taken out, so the house itself is 300 W short.
    d, _ = run(batt(), ctx(-300.0, feedable_w=0.0))
    assert d.power_w == -300.0


def test_feeds_an_appliance_that_is_not_a_battery():
    d, _ = run(batt(), ctx(-300.0, feedable_w=2000.0))
    assert d.power_w == -2300.0


def test_keeps_the_reserve():
    d, _ = run(batt(soc=20.0), ctx(-900.0))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_AT_RESERVE)


def test_discharges_again_only_well_above_the_reserve():
    state = BatteryState()
    run(batt(soc=20.0), ctx(-900.0), state)
    d, _ = run(batt(soc=21.0), ctx(-900.0), state)
    assert d.power_w == 0.0
    d, _ = run(batt(soc=22.0), ctx(-900.0), state)
    assert d.power_w < 0


def test_discharge_is_capped_at_its_maximum():
    d, _ = run(batt(max_discharge_w=800.0), ctx(-2500.0))
    assert d.power_w == -800.0


# ---- the peak --------------------------------------------------------------

def test_goes_below_the_reserve_for_a_peak():
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=1800.0, dual_tariff=True))
    assert (d.power_w, d.reason) == (-1800.0, battery.REASON_PEAK)


def test_a_peak_that_can_still_be_made_up_later_is_waited_for():
    """700 W over with a 3500 W battery: an oven heating up is often gone
    before the quarter is. Nothing is charged meanwhile."""
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=700.0, dual_tariff=True))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_PEAK_WAIT)
    d, _ = run(batt(soc=12.0), ctx(900.0, peak_need_w=700.0))
    assert d.power_w == 0.0


def test_the_wait_ends_at_half_the_battery_s_power():
    """The need is the excess spread over the rest of the quarter: left
    alone it grows as the quarter runs out."""
    half = battery.PEAK_WAIT_SHARE * 3500.0
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=half - 1.0))
    assert d.reason == battery.REASON_PEAK_WAIT
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=half))
    assert (d.power_w, d.reason) == (-half, battery.REASON_PEAK)
    # A battery on an ordinary socket answers sooner: half of 800 W.
    d, _ = run(batt(soc=12.0, max_discharge_w=800.0), ctx(-2600.0, peak_need_w=450.0))
    assert (d.power_w, d.reason) == (-450.0, battery.REASON_PEAK)


def test_once_it_answers_a_peak_it_goes_on_until_the_need_is_gone():
    state = BatteryState()
    run(batt(soc=12.0), ctx(-2600.0, peak_need_w=1800.0), state)
    d, _ = run(batt(soc=12.0, discharge_w=1800.0), ctx(-2600.0, peak_need_w=900.0),
               state, NOW + timedelta(seconds=10))
    assert d.reason == battery.REASON_PEAK and -1800.0 < d.power_w < -900.0
    d, _ = run(batt(soc=12.0, discharge_w=900.0), ctx(-2600.0, peak_need_w=0.0),
               state, NOW + timedelta(seconds=20))
    assert d.power_w == 0.0
    # The next one is waited for again.
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=900.0),
               state, NOW + timedelta(seconds=30))
    assert d.reason == battery.REASON_PEAK_WAIT


def test_the_first_answer_to_a_peak_is_the_whole_need_and_then_part_of_the_way():
    # The need is the meter with the discharge added back, and the meter
    # may not show the last setpoint yet: followed whole, the discharge
    # swung between full power and nothing.
    state = BatteryState()
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=1800.0), state)
    assert d.power_w == -1800.0
    d, _ = run(batt(soc=12.0, discharge_w=1800.0), ctx(-2600.0, peak_need_w=2600.0),
               state, NOW + timedelta(seconds=10))
    assert d.power_w == pytest.approx(-(1800.0 + battery.PEAK_GAIN * 800.0), abs=1)
    before = -d.power_w
    d, _ = run(batt(soc=12.0, discharge_w=before), ctx(-2600.0, peak_need_w=400.0),
               state, NOW + timedelta(seconds=20))
    assert d.power_w == pytest.approx(-(before + battery.PEAK_GAIN * (400.0 - before)), abs=1)


def test_a_peak_discharge_never_exceeds_the_house():
    d, _ = run(batt(soc=12.0), ctx(-400.0, peak_need_w=2000.0))
    assert d.power_w == -400.0


def test_no_peak_discharge_at_the_floor():
    d, _ = run(batt(soc=5.0), ctx(-2600.0, peak_need_w=700.0))
    assert d.power_w == 0.0


def test_a_peak_discharge_does_not_wait_to_change_direction():
    state = BatteryState()
    run(batt(soc=12.0), ctx(1000.0, dual_tariff=True), state)
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=1800.0, dual_tariff=True),
               state, NOW + timedelta(seconds=10))
    assert d.power_w == -1800.0


def test_above_the_reserve_a_peak_is_covered_with_the_house():
    d, _ = run(batt(), ctx(-2600.0, peak_need_w=700.0))
    assert (d.power_w, d.reason) == (-2600.0, battery.REASON_DISCHARGING)


# ---- restoring the reserve -------------------------------------------------

def test_restores_the_reserve_in_the_cheap_period_under_the_limit():
    d, _ = run(batt(soc=10.0), ctx(-500.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True))
    assert (d.power_w, d.reason, d.first) == (3100.0, battery.REASON_RESTORING, True)


def test_does_not_restore_in_the_peak_period():
    d, _ = run(batt(soc=10.0), ctx(-500.0, ceiling_w=3600.0, off_peak=False, dual_tariff=True))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_RESERVE_WAIT)


def test_restores_at_any_time_on_a_single_tariff():
    d, _ = run(batt(soc=10.0), ctx(-500.0, ceiling_w=3600.0))
    assert d.reason == battery.REASON_RESTORING


def test_restoring_starts_under_the_reserve_and_runs_up_to_it():
    state = BatteryState()
    c = ctx(-500.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True)
    d, _ = run(batt(soc=19.0), c, state)
    assert d.power_w == 0.0
    d, _ = run(batt(soc=16.0), c, state)
    assert d.reason == battery.REASON_RESTORING
    d, _ = run(batt(soc=19.0), c, state)
    assert d.reason == battery.REASON_RESTORING
    d, _ = run(batt(soc=20.0), c, state)
    assert d.power_w == 0.0


DEAR = dict(ceiling_w=3600.0, off_peak=False, dual_tariff=True)


def test_down_at_the_critical_reserve_it_charges_in_the_peak_period_too():
    b = batt(soc=15.0, reserve_soc=40.0, critical_reserve_soc=15.0)
    d, _ = run(b, ctx(-500.0, **DEAR))
    assert (d.power_w, d.reason, d.first) == (3100.0, battery.REASON_RESTORING_CRITICAL, True)
    assert battery.is_charging(d)


def test_above_the_critical_reserve_it_waits_for_the_cheap_period():
    b = batt(soc=16.0, reserve_soc=40.0, critical_reserve_soc=15.0)
    d, _ = run(b, ctx(-500.0, **DEAR))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_RESERVE_WAIT)
    # The sun it takes as before.
    d, _ = run(b, ctx(800.0, **DEAR))
    assert (d.power_w, d.reason) == (800.0, battery.REASON_CHARGING_SOLAR)


def test_the_critical_charge_stops_a_little_above_and_the_cheap_period_does_the_rest():
    state = BatteryState()
    reasons = []
    for soc in (15.0, 19.0, 20.0, 16.0, 15.0):
        b = batt(soc=soc, reserve_soc=40.0, critical_reserve_soc=15.0)
        reasons.append(run(b, ctx(-500.0, **DEAR), state)[0].reason)
    charging, waiting = battery.REASON_RESTORING_CRITICAL, battery.REASON_RESERVE_WAIT
    assert reasons == [charging, charging, waiting, waiting, charging]
    cheap = ctx(-500.0, **{**DEAR, "off_peak": True})
    d, _ = run(batt(soc=25.0, reserve_soc=40.0, critical_reserve_soc=15.0), cheap, state)
    assert d.reason == battery.REASON_RESTORING


def test_the_critical_charge_stays_under_the_quarter_limit():
    b = batt(soc=10.0, reserve_soc=40.0, critical_reserve_soc=15.0)
    assert run(b, ctx(-3700.0, **DEAR))[0].power_w == 0.0
    assert run(b, ctx(-500.0, quarter_over=True, **DEAR))[0].power_w == 0.0
    d, _ = run(b, ctx(-3700.0, peak_need_w=2000.0, **DEAR))
    assert (d.power_w, d.reason) == (-2000.0, battery.REASON_PEAK)


def test_a_critical_reserve_at_the_reserve_starts_where_restoring_does():
    def reason(soc):
        b = batt(soc=soc, reserve_soc=40.0, critical_reserve_soc=60.0)
        return run(b, ctx(-500.0, **DEAR))[0].reason
    assert battery.critical_soc(batt(reserve_soc=40.0, critical_reserve_soc=60.0)) == 37.0
    assert reason(38.0) != battery.REASON_RESTORING_CRITICAL
    assert reason(37.0) == battery.REASON_RESTORING_CRITICAL


def test_on_a_single_tariff_the_critical_reserve_changes_nothing():
    b = batt(soc=10.0, reserve_soc=40.0, critical_reserve_soc=15.0)
    assert run(b, ctx(-500.0, ceiling_w=3600.0))[0].reason == battery.REASON_RESTORING


def test_the_critical_charge_goes_on_after_a_restart():
    state = BatteryState.from_dict(BatteryState(critical=True).to_dict())
    b = batt(soc=18.0, reserve_soc=40.0, critical_reserve_soc=15.0)
    assert run(b, ctx(-500.0, **DEAR), state)[0].reason == battery.REASON_RESTORING_CRITICAL


def test_restoring_gives_way_when_the_house_fills_the_limit():
    d, _ = run(batt(soc=10.0), ctx(-3700.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True))
    assert d.power_w == 0.0


def test_restoring_without_a_demand_feature_charges_at_its_maximum():
    d, _ = run(batt(soc=10.0), ctx(-500.0, off_peak=True, dual_tariff=True))
    assert d.power_w == 3500.0


# ---- the modes -------------------------------------------------------------

def test_off_peak_charges_from_the_grid_in_the_cheap_period():
    b = batt(mode=MODE_OFF_PEAK)
    d, _ = run(b, ctx(-500.0, ahead_w=1000.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True))
    assert (d.power_w, d.reason, d.first) == (2100.0, battery.REASON_CHARGING_GRID, False)


def test_off_peak_follows_the_sun_in_the_peak_period():
    b = batt(mode=MODE_OFF_PEAK)
    d, _ = run(b, ctx(-500.0, ceiling_w=3600.0, off_peak=False, dual_tariff=True))
    assert d.power_w == -500.0


def test_no_discharge_while_the_mode_charges_from_the_grid():
    b = batt(mode=MODE_FORCED, soc=100.0)
    d, _ = run(b, ctx(-900.0, ceiling_w=3600.0))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_FULL)


def test_forced_charges_whatever_the_tariff():
    b = batt(mode=MODE_FORCED)
    d, _ = run(b, ctx(-500.0, ceiling_w=3600.0, off_peak=False, dual_tariff=True))
    assert d.power_w == 3100.0


def test_charge_once_charges_like_forced():
    d, _ = run(batt(charge_once=True), ctx(-500.0, ceiling_w=3600.0))
    assert (d.power_w, d.reason) == (3100.0, battery.REASON_CHARGING_ONCE)


def test_room_for_the_sun_stops_the_grid_charge():
    b = batt(mode=MODE_OFF_PEAK, soc=60.0, grid_soc_limit=55.0)
    d, _ = run(b, ctx(-500.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_ROOM_FOR_SUN)


def test_room_for_the_sun_still_takes_the_sun():
    b = batt(mode=MODE_OFF_PEAK, soc=60.0, grid_soc_limit=55.0)
    d, _ = run(b, ctx(1200.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True))
    assert (d.power_w, d.reason) == (1200.0, battery.REASON_CHARGING_SOLAR)


def test_charge_once_ignores_the_room_for_the_sun():
    b = batt(mode=MODE_OFF_PEAK, soc=60.0, grid_soc_limit=55.0, charge_once=True)
    d, _ = run(b, ctx(-500.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True))
    assert d.power_w == 3100.0


def test_partial_solar_starts_on_part_of_its_minimum():
    b = batt(mode=MODE_PARTIAL_SOLAR, min_w=300.0, partial_min_excess_w=150.0)
    d, _ = run(b, ctx(200.0))
    assert d.power_w == 300.0
    d, _ = run(b, ctx(100.0))
    assert d.power_w == 0.0


def test_modes_on_offer():
    assert battery.modes_for(True, 0.0) == [
        MODE_FULL_SOLAR, MODE_OFF_PEAK, MODE_FORCED, MODE_UNMANAGED]
    assert battery.modes_for(False, 0.0) == [MODE_FULL_SOLAR, MODE_FORCED, MODE_UNMANAGED]
    assert MODE_PARTIAL_SOLAR in battery.modes_for(False, 300.0)
    assert battery.effective_mode(MODE_PARTIAL_SOLAR, True, 0.0) == MODE_FULL_SOLAR
    assert battery.effective_mode(MODE_OFF_PEAK, False, 0.0) == MODE_FULL_SOLAR
    assert battery.effective_mode(MODE_OFF_PEAK, True, 0.0) == MODE_OFF_PEAK


# ---- writing ---------------------------------------------------------------

def test_a_small_change_is_not_written():
    state = BatteryState()
    run(batt(), ctx(1800.0), state)
    d, _ = run(batt(), ctx(1830.0), state, NOW + timedelta(seconds=10))
    assert (d.power_w, d.write) == (1800.0, False)
    # It follows the average of the last cycles: (1800 + 1830 + 2100) / 3.
    d, _ = run(batt(), ctx(2100.0), state, NOW + timedelta(seconds=20))
    assert (d.power_w, d.write) == (1910.0, True)


def test_going_to_zero_is_always_written():
    state = BatteryState()
    run(batt(), ctx(400.0), state)
    d, _ = run(batt(), ctx(-1000.0), state, NOW + timedelta(seconds=10))
    assert (d.power_w, d.write) == (0.0, True)


def test_changing_direction_stops_first():
    state = BatteryState()
    for i in range(battery.SURPLUS_CYCLES):
        run(batt(), ctx(1800.0), state, NOW + timedelta(seconds=10 * i))
    t = NOW + timedelta(seconds=10 * battery.SURPLUS_CYCLES)
    # The sun is gone: the charge winds down on the average, then stops.
    powers = []
    for i in range(battery.SURPLUS_CYCLES):
        d, _ = run(batt(), ctx(-900.0), state, t + timedelta(seconds=10 * i))
        powers.append(d.power_w)
    assert powers == sorted(powers, reverse=True) and powers[-1] == 0.0
    stopped = t + timedelta(seconds=10 * powers.index(0.0))
    d, _ = run(batt(), ctx(-900.0), state, stopped + timedelta(seconds=10))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_SWITCH_DELAY)
    d, _ = run(batt(), ctx(-900.0), state, stopped + timedelta(seconds=battery.DIRECTION_SECONDS + 10))
    assert d.power_w < 0


def test_a_few_tens_of_watts_do_not_start_it():
    state = BatteryState()
    for i in range(10):
        d, _ = run(batt(), ctx(80.0), state, NOW + timedelta(seconds=10 * i))
        assert d.power_w == 0.0
    d, _ = run(batt(), ctx(400.0), state, NOW + timedelta(seconds=100))
    # (2 x 80 + 400) / 3
    assert (d.power_w, d.reason) == (pytest.approx(186.0, abs=1), battery.REASON_CHARGING_SOLAR)


def test_one_cycle_of_import_does_not_stop_it():
    """A kettle for ten seconds: the charge dips, it does not stop and start.
    On a surplus that is small next to the kettle it does stop."""
    for sun, stops in ((1000.0, False), (400.0, True)):
        state = BatteryState()
        for i in range(battery.SURPLUS_CYCLES):
            run(batt(), ctx(sun), state, NOW + timedelta(seconds=10 * i))
        t = NOW + timedelta(seconds=10 * battery.SURPLUS_CYCLES)
        d, _ = run(batt(), ctx(sun - 1600.0), state, t)
        assert (d.power_w == 0.0) is stops
        if not stops:
            assert d.reason == battery.REASON_CHARGING_SOLAR
            d, _ = run(batt(), ctx(sun), state, t + timedelta(seconds=10))
            assert d.power_w > 0


def test_on_the_sun_a_rise_is_written_every_cycle_but_not_between_two():
    state = BatteryState()
    run(batt(), ctx(1000.0), state)
    d, _ = run(batt(), ctx(1400.0), state, NOW + timedelta(seconds=3))
    assert not d.write
    d, _ = run(batt(), ctx(1400.0), state, NOW + timedelta(seconds=10))
    assert d.write and d.power_w > 1000.0
    # A step of 60 W is written too, one of 40 W is not.
    for i in (2, 3, 4):
        run(batt(), ctx(1400.0), state, NOW + timedelta(seconds=10 * i))
    before = state.power_w
    d, _ = run(batt(), ctx(1400.0 + 3 * 40.0), state, NOW + timedelta(seconds=50))
    assert not d.write and d.power_w == before
    d, _ = run(batt(), ctx(1400.0 + 3 * 40.0), state, NOW + timedelta(seconds=60))
    assert d.write and d.power_w == before + 80.0


def test_a_refresh_between_two_cycles_does_not_shorten_the_average():
    """A trigger entity changing calls the battery again a few seconds after
    a cycle: that call replaces the cycle's sample instead of adding one."""
    state = BatteryState()
    for i in range(battery.SURPLUS_CYCLES):
        run(batt(), ctx(400.0), state, NOW + timedelta(seconds=10 * i))
        run(batt(), ctx(400.0), state, NOW + timedelta(seconds=10 * i + 3))
    assert len(state.surpluses) == battery.SURPLUS_CYCLES
    t = NOW + timedelta(seconds=10 * battery.SURPLUS_CYCLES)
    run(batt(), ctx(-1000.0), state, t)
    d, _ = run(batt(), ctx(400.0), state, t + timedelta(seconds=3))
    # The -1000 W of the cycle was replaced: the average is all 400 W again.
    assert list(state.surpluses) == [400.0] * battery.SURPLUS_CYCLES
    assert d.power_w > 0


def test_it_stops_when_the_average_falls_under_half_the_start():
    state = BatteryState()
    for i in range(battery.SURPLUS_CYCLES):
        run(batt(), ctx(120.0), state, NOW + timedelta(seconds=10 * i))
    t = NOW + timedelta(seconds=10 * battery.SURPLUS_CYCLES)
    for i in range(battery.SURPLUS_CYCLES):
        d, _ = run(batt(), ctx(60.0), state, t + timedelta(seconds=10 * i))
    # 60 W is above half of SOLAR_START_W: it keeps charging (on what was
    # last written, the steps down being under the write deadband).
    assert 0 < d.power_w <= 120.0 and d.reason == battery.REASON_CHARGING_SOLAR
    for i in range(battery.SURPLUS_CYCLES):
        d, _ = run(batt(), ctx(30.0), state, t + timedelta(seconds=60 + 10 * i))
    assert d.power_w == 0.0


def test_a_passing_cloud_does_not_flip_it_back_and_forth():
    """The surplus swings between +1500 and -800 W every 20 s: the battery
    may change direction at most once a minute."""
    state = BatteryState()
    powers = []
    for i in range(30):
        surplus = 1500.0 if (i // 2) % 2 == 0 else -800.0
        d, _ = run(batt(), ctx(surplus), state, NOW + timedelta(seconds=10 * i))
        powers.append(d.power_w)
    signs = [p > 0 for p in powers if p] 
    flips = sum(1 for a, b in zip(signs, signs[1:]) if a != b)
    assert flips <= 300 // battery.DIRECTION_SECONDS


def test_the_direction_delay_counts_from_when_it_last_ran():
    state = BatteryState()
    run(batt(), ctx(200.0), state)
    for second in (10, 20, 30, 40, 50):
        d, _ = run(batt(), ctx(-200.0), state, NOW + timedelta(seconds=second))
    assert d.power_w == 0.0
    d, _ = run(batt(), ctx(-200.0), state, NOW + timedelta(seconds=60))
    assert d.power_w == -200.0


def test_the_setpoint_is_written_again_after_a_while():
    state = BatteryState()
    run(batt(), ctx(1800.0), state)
    d, _ = run(batt(), ctx(1800.0), state, NOW + timedelta(seconds=10))
    assert d.write is False
    d, _ = run(batt(), ctx(1800.0), state, NOW + timedelta(seconds=310))
    assert (d.power_w, d.write) == (1800.0, True)


def test_the_setpoint_follows_the_entity_step():
    d, _ = run(batt(step_w=100.0), ctx(1870.0))
    assert d.power_w == 1800.0


def test_held_at_zero_when_ems_is_not_controlling():
    state = BatteryState()
    run(batt(), ctx(1800.0), state)
    d, _ = run(batt(), ctx(1800.0, hold=True), state, NOW + timedelta(seconds=10))
    assert (d.power_w, d.write, d.reason) == (0.0, True, battery.REASON_HELD)


def test_without_a_grid_reading_what_it_was_told_stands():
    # The meter dropped out: the surplus is an estimate that can read the
    # car's grid draw as sun. It is not acted on, either way.
    for before, glitch in ((0.0, 2800.0), (-600.0, 2800.0), (1500.0, -3000.0)):
        state = BatteryState()
        run(batt(), ctx(before), state)
        power = state.power_w
        d, _ = run(batt(), ctx(glitch, grid_known=False), state, NOW + timedelta(seconds=10))
        assert (d.write, d.reason, d.power_w) == (False, battery.REASON_GRID_UNKNOWN, power)
        assert d.claim_w == max(0.0, power or 0.0)
        assert state.power_w == power


def test_a_lost_grid_reading_still_holds_it_at_zero():
    state = BatteryState()
    run(batt(), ctx(1800.0), state)
    d, _ = run(batt(), ctx(1800.0, hold=True, grid_known=False), state, NOW + timedelta(seconds=10))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_HELD)


def test_nothing_is_written_to_an_unavailable_battery():
    state = BatteryState()
    run(batt(), ctx(1800.0), state)
    d, _ = run(batt(available=False), ctx(0.0), state, NOW + timedelta(seconds=10))
    assert (d.write, d.reason, d.power_w) == (False, battery.REASON_UNAVAILABLE, 1800.0)
    assert state.power_w == 1800.0


def test_an_unknown_state_of_charge_decides_nothing():
    d, _ = run(batt(soc=None), ctx(1800.0))
    assert (d.write, d.reason) == (False, battery.REASON_UNAVAILABLE)


# ---- unmanaged -------------------------------------------------------------

def test_unmanaged_is_left_alone_and_its_charging_is_house_load():
    b = batt(mode=MODE_UNMANAGED, charge_w=1200.0)
    d, state = run(b, ctx(1800.0))
    assert (d.write, d.power_w, d.reason) == (False, None, battery.REASON_UNMANAGED)
    assert (d.claim_w, d.first) == (1200.0, True)
    assert state.power_w is None


def test_unmanaged_shows_what_ems_would_do():
    d, _ = run(batt(mode=MODE_UNMANAGED), ctx(1800.0))
    assert (d.would_w, d.would_reason) == (1800.0, battery.REASON_CHARGING_SOLAR)


# ---- what the appliances are told ------------------------------------------

def test_a_battery_that_tapers_off_hands_the_rest_on():
    state = BatteryState()
    d, _ = run(batt(soc=97.0), ctx(3000.0), state)
    assert d.claim_w == 3000.0
    d, _ = run(batt(soc=97.0, charge_w=900.0), ctx(3000.0), state, NOW + timedelta(seconds=10))
    assert d.claim_w == 3000.0
    d, _ = run(batt(soc=97.0, charge_w=900.0), ctx(3000.0), state, NOW + timedelta(seconds=50))
    assert d.claim_w == 900.0 + battery.TAPER_MARGIN_W


def test_readings_are_held_over_a_short_dropout():
    state = BatteryState()
    assert readings(batt(charge_w=0.0, discharge_w=700.0), state, NOW) == (0.0, 700.0)
    lost = batt(charge_w=None, discharge_w=None)
    assert readings(lost, state, NOW + timedelta(seconds=30)) == (0.0, 700.0)


def test_lost_readings_assume_the_worst_for_the_appliances():
    state = BatteryState(power_w=-1500.0)
    readings(batt(charge_w=800.0, discharge_w=0.0), state, NOW)
    lost = batt(charge_w=None, discharge_w=None)
    # No charging is counted (it is house load); the discharge is the last
    # one commanded.
    assert readings(lost, state, NOW + timedelta(seconds=120)) == (0.0, 1500.0)


def test_the_discharge_of_a_quarter_lowers_the_ceilings():
    state = BatteryState()
    battery.note_discharge(state, 7, 1150.0, 10)
    battery.note_discharge(state, 7, 1150.0, 10)
    # 23 000 Ws over the 100 s left, at 230 V: 1 A.
    assert battery.hidden_ceiling_amps(state, 7, 100, 230.0) == pytest.approx(1.0)
    assert battery.hidden_ceiling_amps(state, 8, 100, 230.0) == 0.0
    battery.note_discharge(state, 8, 0.0, 10)
    assert state.discharged_ws == 0.0


def test_peak_need_does_not_fall_as_the_battery_answers():
    assert battery.peak_need_w(4500.0, 0.0, 3600.0) == 900.0
    assert battery.peak_need_w(3600.0, 900.0, 3600.0) == 900.0
    assert battery.peak_need_w(3000.0, 0.0, 3600.0) == 0.0
    assert battery.peak_need_w(9000.0, 0.0, None) == 0.0


def test_peak_need_leaves_out_what_the_battery_itself_charges():
    # Restoring at 2.4 kW with the house at 3 kW: the meter reads 5.4 kW
    # against 3.3 kW allowed, but the house alone fits.
    assert battery.peak_need_w(5400.0, 0.0, 3300.0, charge_w=2400.0) == 0.0
    # A house that is over by itself is over by that much, not by the charge too.
    assert battery.peak_need_w(6400.0, 0.0, 3300.0, charge_w=2400.0) == 700.0
    # Exporting but for the charge: nothing imported to be over with.
    assert battery.peak_need_w(1000.0, 0.0, 3300.0, charge_w=2400.0) == 0.0


def test_a_house_that_fits_stops_the_charge_and_is_not_discharged_for():
    """Seen in the formulas, not on a device: restoring from the grid at
    2.4 kW, the house jumps to 3 kW. The need was read off the meter with
    the charge in it (2.1 kW over), and the battery went from charging
    straight to discharging its reserve for a peak that was not there."""
    restoring = BatteryState(
        power_w=2400.0, written_at=NOW - timedelta(minutes=5), restoring=True,
        last_sign=1, active_at=NOW - timedelta(seconds=10),
    )
    b = batt(soc=15.0, charge_w=2400.0)
    charge_w, discharge_w = readings(b, restoring, NOW)
    meter_w, allowed_w = 3000.0 + charge_w, 3300.0
    need = battery.peak_need_w(meter_w, discharge_w, allowed_w, charge_w)
    over = battery.peak_need_w(meter_w, discharge_w, allowed_w) > 0
    assert (need, over) == (0.0, True)
    d = decide(b, restoring, ctx(
        -(meter_w - charge_w), ceiling_w=3200.0, off_peak=True, dual_tariff=True,
        peak_need_w=need, meter_over=over,
    ), NOW)
    # The charge stops at once; nothing is discharged.
    assert d.power_w == 0.0 and d.write
    assert d.reason != battery.REASON_PEAK
    # Once the meter is under again it charges on, in the room that is left.
    later = NOW + timedelta(seconds=10)
    b = batt(soc=15.0)
    readings(b, restoring, later)
    d = decide(b, restoring, ctx(
        -3000.0, ceiling_w=3200.0, off_peak=True, dual_tariff=True,
    ), later)
    assert (d.power_w, d.reason) == (200.0, battery.REASON_RESTORING)


def test_no_charge_is_started_in_a_quarter_an_appliance_is_being_cut_for():
    """Seen on a device: the meter 1.2 kW over what the quarter allowed, the
    car at its minimum and about to be shed, and the battery, under its
    reserve in the cheap period, came on with a grid charge. With an
    appliance drawing there is no peak for the battery, so nothing told it."""
    under = dict(off_peak=True, dual_tariff=True, ceiling_w=3060.0)
    b = batt(soc=14.0)
    idle = BatteryState(power_w=0.0, written_at=NOW - timedelta(minutes=5), restoring=True)
    readings(b, idle, NOW)
    d = decide(b, idle, ctx(-2990.0, quarter_over=True, **under), NOW)
    assert d.power_w == 0.0
    # The same moment with the meter under: it charges in the room there is.
    idle = BatteryState(power_w=0.0, written_at=NOW - timedelta(minutes=5), restoring=True)
    readings(b, idle, NOW)
    d = decide(b, idle, ctx(-2990.0, **under), NOW)
    assert d.power_w > 0 and d.reason == battery.REASON_RESTORING
    # A charge that runs goes on: the appliances are making room for it.
    b = batt(soc=14.0, charge_w=1000.0)
    running = BatteryState(
        power_w=1000.0, written_at=NOW - timedelta(minutes=5), restoring=True,
        last_sign=1, active_at=NOW - timedelta(seconds=10),
    )
    readings(b, running, NOW)
    d = decide(b, running, ctx(-1500.0, quarter_over=True, **under), NOW)
    assert d.power_w > 0 and d.reason == battery.REASON_RESTORING


def test_only_a_discharge_that_covers_the_need_holds_the_peak():
    # Covering it all: the battery holds the quarter, the warning may wait.
    assert battery.covers_peak(-900.0, 900.0)
    # One setpoint step short (rounded down) still covers it.
    assert battery.covers_peak(-800.0, 849.0, step_w=100.0)
    # At its maximum with the house still over: the peak is set regardless.
    assert not battery.covers_peak(-800.0, 2400.0)
    assert not battery.covers_peak(-800.0, 2400.0, step_w=100.0)
    # No need, or no discharge: nothing to hold.
    assert not battery.covers_peak(0.0, 0.0)
    assert not battery.covers_peak(None, 900.0)


def _said(reason, power_w):
    return battery.BatteryDecision("b", reason, MODE_OFF_PEAK, power_w=power_w)


def test_a_battery_that_waits_or_covers_holds_the_quarter():
    b = batt(max_discharge_w=3500.0)
    # Waiting with the power to make it up later: held, all of it spare.
    h = battery.peak_hold(b, _said(battery.REASON_PEAK_WAIT, 0.0), 400.0, None)
    assert h.holds and h.uncovered_cycles == 0 and h.spare_w == 3500.0
    # Covering the need: held, with what it can still give on top.
    h = battery.peak_hold(b, _said(battery.REASON_PEAK, -1800.0), 1800.0, None)
    assert h.holds and h.spare_w == 1700.0
    # Discharging for the house, not for the peak: no hold needed.
    h = battery.peak_hold(b, _said(battery.REASON_DISCHARGING, -1800.0), 1800.0, None)
    assert not h.holds and h.uncovered_cycles is None and h.spare_w == 0.0


def test_a_hold_outlives_a_need_the_meter_has_yet_to_answer():
    b = batt(max_discharge_w=1000.0)
    short = _said(battery.REASON_PEAK, -1000.0)
    count = 0
    for _ in range(battery.PEAK_COVER_GRACE_CYCLES):
        h = battery.peak_hold(b, short, 2400.0, count)
        assert h.holds
        count = h.uncovered_cycles
    # The grace is used up: the warning must go out.
    h = battery.peak_hold(b, short, 2400.0, count)
    assert not h.holds and h.uncovered_cycles is None
    # And never without having held the quarter first.
    assert not battery.peak_hold(b, short, 2400.0, None).holds


def test_only_a_charge_ems_decided_counts_as_charging():
    assert battery.is_charging(_said(battery.REASON_CHARGING_SOLAR, 500.0))
    assert not battery.is_charging(_said(battery.REASON_CHARGING_SOLAR, 0.0))
    assert not battery.is_charging(_said(battery.REASON_PEAK, -500.0))


def test_a_battery_too_small_for_the_peak_does_not_cover_it():
    # 800 W against the house 2.4 kW over: discharging for the peak, at its
    # maximum, and not covering it.
    d, _ = run(batt(soc=100.0, max_discharge_w=800.0),
               ctx(-6100.0, peak_need_w=2400.0, off_peak=True, dual_tariff=True))
    assert (d.reason, d.power_w) == (battery.REASON_PEAK, -800.0)
    assert not battery.covers_peak(d.power_w, 2400.0)
    d, _ = run(batt(soc=100.0, max_discharge_w=3500.0),
               ctx(-6100.0, peak_need_w=2400.0, off_peak=True, dual_tariff=True))
    assert battery.covers_peak(d.power_w, 2400.0)


def test_grid_soc_limit_leaves_room_for_the_sun():
    assert battery.grid_soc_limit(100.0, 20.0, 7.0, 3.5) == 50.0
    assert battery.grid_soc_limit(100.0, 20.0, 7.0, 14.0) == 20.0
    assert battery.grid_soc_limit(100.0, 20.0, 7.0, 0.0) == 100.0
    assert battery.grid_soc_limit(100.0, 20.0, None, 3.5) is None


def test_state_survives_a_restart():
    state = BatteryState(restoring=True, at_reserve=True, quarter=9, discharged_ws=1200.0)
    again = BatteryState.from_dict(state.to_dict())
    assert (again.restoring, again.at_reserve, again.quarter, again.discharged_ws) == (
        True, True, 9, 1200.0)
    assert BatteryState.from_dict(None).power_w is None


# ---- following the sun and the house: steady, without swinging -------------

def _loop(real_w, cycles, *, lag=0, efficiency=1.0, start=0.0):
    """Close the loop: the battery does what it is told (at its grid side),
    its own meter lags ``lag`` cycles and reads ``efficiency`` of that power
    when charging (1 / efficiency when discharging). The grid meter is exact.
    Returns the setpoints, one per cycle."""
    state = BatteryState()
    actual = [start] * (lag + 1)
    powers = []
    for i in range(cycles):
        now = NOW + timedelta(seconds=10 * i)
        seen = actual[-1 - lag]
        charge = max(0.0, seen) * efficiency
        discharge = max(0.0, -seen) / efficiency
        grid = -real_w + actual[-1]
        # What the shell hands the core: the grid with the battery taken out.
        b = batt(charge_w=charge, discharge_w=discharge)
        counted_charge, counted_discharge = readings(b, state, now)
        surplus = -(grid + counted_discharge - counted_charge)
        d = decide(b, state, ctx(surplus), now)
        actual.append(d.power_w)
        powers.append(d.power_w)
    return powers


@pytest.mark.parametrize("lag", [0, 1, 2])
def test_a_lagging_battery_meter_does_not_make_it_swing(lag):
    powers = _loop(2000.0, 40, lag=lag)
    assert powers[-6:] == [2000.0] * 6
    # No swing to zero on the way.
    assert all(p > 0 for p in powers)


@pytest.mark.parametrize("real", [2000.0, -1000.0])
def test_a_meter_on_the_dc_side_does_not_leave_an_offset(real):
    powers = _loop(real, 40, efficiency=0.93)
    assert powers[-1] == pytest.approx(real, abs=battery.WRITE_DEADBAND_W)


def test_a_battery_that_tapers_off_is_counted_as_it_measures():
    """Commanded 3000 W, it takes 900 W: that is not following, so the 900 W
    measured is what is counted."""
    state = BatteryState(power_w=3000.0, written_at=NOW - timedelta(seconds=60))
    assert readings(batt(charge_w=900.0), state, NOW) == (900.0, 0.0)


def test_right_after_a_write_the_setpoint_is_counted():
    state = BatteryState(power_w=2000.0, written_at=NOW - timedelta(seconds=10))
    assert readings(batt(charge_w=0.0), state, NOW) == (2000.0, 0.0)


def test_nothing_new_is_written_while_its_power_cannot_be_read():
    state = BatteryState(power_w=1500.0, written_at=NOW - timedelta(seconds=60))
    b = batt(charge_w=None, discharge_w=None)
    readings(b, state, NOW)
    d = decide(b, state, ctx(0.0), NOW)
    assert (d.reason, d.write, d.power_w) == (battery.REASON_UNAVAILABLE, False, 1500.0)


def test_going_up_on_the_sun_is_written_once_per_cycle():
    """A surplus that wanders by 100-400 W every cycle: going up is written
    at most once per cycle."""
    state = BatteryState()
    ups = []
    previous = None
    for i in range(60):
        surplus = 2000.0 + (400.0 if i % 3 == 0 else 100.0 * (i % 2))
        d, _ = run(batt(), ctx(surplus), state, NOW + timedelta(seconds=10 * i))
        if d.write and previous is not None and d.power_w > previous:
            ups.append(i)
        previous = d.power_w
    gaps = [b - a for a, b in zip(ups, ups[1:])]
    assert all(gap * 10 >= battery.WRITE_UP_SOLAR_SECONDS for gap in gaps)


@pytest.mark.parametrize("mode, first, second", [
    ("forced", dict(ceiling_w=500.0), dict(ceiling_w=1200.0)),    # from the grid
    ("full_solar", dict(surplus=-500.0), dict(surplus=-1200.0)),  # for the house
])
def test_off_the_sun_a_rise_waits_twenty_seconds(mode, first, second):
    """The meter may not show the last write yet: more room is not believed."""
    def context(values):
        values = dict(values)
        return ctx(values.pop("surplus", 0.0), **values)
    state = BatteryState()
    d, _ = run(batt(mode=mode), context(first), state)
    start = d.power_w
    assert start
    d, _ = run(batt(mode=mode), context(second), state, NOW + timedelta(seconds=10))
    assert (d.power_w, d.write) == (start, False)
    d, _ = run(batt(mode=mode), context(second), state, NOW + timedelta(seconds=20))
    assert abs(d.power_w) > abs(start) and d.write


def test_going_down_is_written_at_once():
    state = BatteryState()
    run(batt(), ctx(2000.0), state)
    d, _ = run(batt(), ctx(1500.0), state, NOW + timedelta(seconds=10))
    assert d.write and d.power_w < 2000.0


# ---- charging from the grid beside an appliance that needs time ------------

def test_restoring_takes_what_is_free_now_plus_a_step():
    """A car draws 2.8 kW on grid power, the house 500 W, the limit is 3.6 kW:
    300 W is free. The battery takes that plus GRID_RAMP_W, not its whole
    3.1 kW, and grows as the car makes room."""
    c = ctx(-500.0, after_w=2800.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True)
    d, state = run(batt(soc=10.0), c)
    assert d.power_w == 300.0 + battery.GRID_RAMP_W
    # The car has come down to its minimum (1.4 kW): the battery takes what
    # that freed, plus the step, and is then over the limit by no more than
    # the step, which sheds the car.
    c = ctx(-500.0, after_w=1380.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True)
    for second in range(10, 200, 10):
        d, _ = run(batt(soc=10.0), c, state, NOW + timedelta(seconds=second))
    assert d.power_w == 3600.0 - 500.0 - 1380.0 + battery.GRID_RAMP_W
    # Shed: the battery takes its whole room.
    c = ctx(-500.0, after_w=0.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True)
    for second in range(200, 300, 10):
        d, _ = run(batt(soc=10.0), c, state, NOW + timedelta(seconds=second))
    assert d.power_w == 3100.0


def test_restoring_beside_an_idle_car_takes_its_whole_room():
    d, _ = run(batt(soc=10.0), ctx(-500.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True))
    assert d.power_w == 3100.0


# ---- what a stored kWh is worth ---------------------------------------------

PRICES = dict(cost_now=0.40, cost_best=0.40, gain_now=0.10)


def priced(**kw) -> BatteryInput:
    return batt(efficiency=0.85, cycle_cost=0.05, **kw)


def test_stored_cost_is_the_export_given_up_through_the_losses_plus_the_wear():
    assert battery.stored_cost(priced(), ctx(0.0, **PRICES)) == pytest.approx(0.10 / 0.85 + 0.05)
    assert battery.stored_cost(priced(), ctx(0.0)) is None


def test_discharges_when_import_costs_more_than_what_is_stored():
    d, _ = run(priced(), ctx(-900.0, **PRICES))
    assert (d.power_w, d.reason) == (-900.0, battery.REASON_DISCHARGING)


def test_does_not_discharge_when_grid_power_is_cheaper_than_what_is_stored():
    # A dynamic tariff at 12 cents: the stored kWh cost 16.8.
    d, _ = run(priced(), ctx(-900.0, cost_now=0.12, cost_best=0.40, gain_now=0.10))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_DISCHARGE_NOT_WORTH)


def test_a_peak_is_answered_whatever_it_costs():
    c = ctx(-2600.0, peak_need_w=1800.0, cost_now=0.12, cost_best=0.40, gain_now=0.10)
    d, _ = run(priced(soc=12.0), c)
    assert (d.power_w, d.reason) == (-1800.0, battery.REASON_PEAK)


def test_does_not_store_the_sun_when_exporting_pays_more():
    # Export pays 30 cents: the stored kWh costs 0.30 / 0.85 + 0.05 = 40.3,
    # more than the 40 it saves.
    d, _ = run(priced(), ctx(2000.0, cost_now=0.40, cost_best=0.40, gain_now=0.30))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_CHARGE_NOT_WORTH)


def test_the_wear_is_weighed_per_kwh_that_comes_out_for_the_sun_too():
    # Export pays 29.5 cents: the stored kWh costs 0.295 / 0.85 + 0.05 = 39.7,
    # under the 40 it saves, so the sun is stored. The wear used to be taken
    # per kWh going in (0.40 x 0.85 - 0.05 = 29), and it was exported.
    c = ctx(2000.0, cost_now=0.40, cost_best=0.40, gain_now=0.295)
    assert battery.stored_cost(priced(), c) < 0.40
    d, _ = run(priced(), c)
    assert (d.power_w, d.reason) == (2000.0, battery.REASON_CHARGING_SOLAR)


# ---- what the stored energy was bought for ----------------------------------

TARIFF = dict(cost_now=0.20, cost_best=0.40, gain_now=0.10, off_peak=True, dual_tariff=True)


def bought(charge_w, c, state=None, b=None, capacity=7.0, cycles=1):
    state = state if state is not None else BatteryState()
    for _ in range(cycles):
        battery.note_charge(b or priced(), state, c, charge_w, 10.0, capacity)
    return state


def test_the_sun_is_bought_at_the_export_price_and_the_grid_at_the_import_price():
    assert bought(2000.0, ctx(2500.0, **TARIFF)).stored_price == pytest.approx(0.10)
    # Nothing known of what was there: it counts as sun, and the grid's kWh
    # are mixed into it by their energy. 30 % above the reserve of 7 kWh is
    # 2.1 kWh; ten seconds at 2.1 kW from the grid add 5.8 Wh at 20 cents.
    held, added = 2.1, 2100.0 * 10.0 / 3_600_000.0
    state = bought(2100.0, ctx(-900.0, **TARIFF))
    assert state.stored_price == pytest.approx((0.10 * held + 0.20 * added) / (held + added))
    # Kept up, the grid's price takes over.
    assert bought(2100.0, ctx(-900.0, **TARIFF), cycles=5000).stored_price == pytest.approx(
        0.20, abs=0.001
    )
    # Half sun, half grid: half of each price.
    state = bought(2000.0, ctx(1000.0, **TARIFF), cycles=5000)
    assert state.stored_price == pytest.approx(0.15, abs=0.001)


def test_the_sun_the_appliances_ahead_take_is_not_the_batterys():
    # 2 kW of sun, 1.5 kW of it drawn by an appliance ahead: 0.5 kW of the
    # 2 kW the battery charges is sun, the rest is bought from the grid.
    state = bought(2000.0, ctx(2000.0, ahead_w=1500.0, **TARIFF), cycles=5000)
    assert state.stored_price == pytest.approx(0.25 * 0.10 + 0.75 * 0.20, abs=0.001)
    # An unmanaged battery is base load: it comes before every appliance.
    state = bought(2000.0, ctx(2000.0, ahead_w=1500.0, **TARIFF),
                   b=priced(mode=MODE_UNMANAGED), cycles=5000)
    assert state.stored_price == pytest.approx(0.10)


def test_down_at_the_reserve_nothing_bought_is_left():
    state = BatteryState(stored_price=0.20)
    battery.note_charge(priced(soc=20.0), state, ctx(-900.0, **TARIFF), 0.0, 10.0, 7.0)
    assert state.stored_price is None
    # Charging under the reserve is the reserve: not kept either.
    battery.note_charge(priced(soc=12.0), state, ctx(-900.0, **TARIFF), 2400.0, 10.0, 7.0)
    assert state.stored_price is None


def test_discharging_and_standing_by_leave_the_price_as_it_is():
    state = BatteryState(stored_price=0.20)
    battery.note_charge(priced(soc=60.0), state, ctx(-900.0, **TARIFF), 0.0, 10.0, 7.0)
    assert state.stored_price == 0.20


def test_without_prices_or_a_capacity_nothing_is_kept():
    assert bought(2000.0, ctx(-900.0)).stored_price is None
    assert bought(2000.0, ctx(-900.0, **TARIFF), capacity=None).stored_price is None
    # A cycle without a grid reading says nothing of where it came from.
    assert bought(2000.0, ctx(-900.0, grid_known=False, **TARIFF)).stored_price is None


def test_what_was_bought_from_the_grid_is_not_discharged_for_less_than_it_cost():
    """Charged in the cheap period at 20 cents: out of the battery that kWh
    costs 0.20 / 0.85 = 23.5. It used to count as sun (11.8), and was given
    to the house in the cheap period, at 20."""
    state = BatteryState(stored_price=0.20)
    b = batt(efficiency=0.85)
    assert battery.stored_cost(b, ctx(0.0, **TARIFF), state) == pytest.approx(0.20 / 0.85)
    d, _ = run(b, ctx(-900.0, **TARIFF), state)
    assert (d.power_w, d.reason) == (0.0, battery.REASON_DISCHARGE_NOT_WORTH)
    # In the dear period it pays.
    dear = ctx(-900.0, cost_now=0.40, cost_best=0.40, gain_now=0.10, dual_tariff=True)
    d, _ = run(b, dear, BatteryState(stored_price=0.20))
    assert (d.power_w, d.reason) == (-900.0, battery.REASON_DISCHARGING)
    # What is stored says nothing about storing the next kWh of sun.
    d, _ = run(b, ctx(2000.0, **TARIFF), BatteryState(stored_price=0.39))
    assert (d.power_w, d.reason) == (2000.0, battery.REASON_CHARGING_SOLAR)


def test_what_was_bought_dear_is_still_given_back_in_the_dear_period():
    """Charged from the grid in the dear period at 40 cents: out of the
    battery that costs 47, more than any import price. It was never
    discharged again, and a full battery has no room for the sun to bring
    the average down. What it cost is spent: in the dear period it is used."""
    b = batt(efficiency=0.85)
    dear = ctx(-900.0, cost_now=0.40, cost_best=0.40, gain_now=0.10, dual_tariff=True)
    assert battery.stored_cost(b, dear, BatteryState(stored_price=0.40)) > 0.40
    d, _ = run(b, dear, BatteryState(stored_price=0.40))
    assert (d.power_w, d.reason) == (-900.0, battery.REASON_DISCHARGING)
    # In the cheap period it is kept for the dear one.
    d, _ = run(b, ctx(-900.0, **TARIFF), BatteryState(stored_price=0.40))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_DISCHARGE_NOT_WORTH)
    # Not where the wear alone is more than it saves.
    d, _ = run(batt(efficiency=0.85, cycle_cost=0.45), dear, BatteryState(stored_price=0.40))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_DISCHARGE_NOT_WORTH)
    # On a single tariff the price of now is all there is to go by.
    single = ctx(-900.0, cost_now=0.40, cost_best=0.40, gain_now=0.10)
    d, _ = run(b, single, BatteryState(stored_price=0.40))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_DISCHARGE_NOT_WORTH)


def test_a_full_battery_that_holds_back_says_why():
    """It read `full`, which is no reason not to discharge."""
    b = batt(soc=100.0, efficiency=0.85)
    d, _ = run(b, ctx(-900.0, **TARIFF), BatteryState(stored_price=0.40))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_DISCHARGE_NOT_WORTH)
    d, _ = run(replace(b, house_discharge=False), ctx(-900.0, **TARIFF))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_HOUSE_OFF)
    # With nothing to give it for, it is just full.
    d, _ = run(b, ctx(2000.0, **TARIFF), BatteryState(stored_price=0.40))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_FULL)


def test_the_price_is_kept_over_a_restart():
    state = BatteryState.from_dict(BatteryState(stored_price=0.2034).to_dict())
    assert state.stored_price == pytest.approx(0.203)
    assert BatteryState.from_dict({"stored_price": "nonsense"}).stored_price is None
    assert BatteryState.from_dict({}).stored_price is None


def test_under_the_reserve_the_sun_is_stored_whatever_it_pays():
    c = ctx(2000.0, cost_now=0.40, cost_best=0.40, gain_now=0.30, dual_tariff=True)
    d, _ = run(priced(soc=10.0), c)
    assert d.power_w == 2000.0


def test_off_peak_charges_from_the_grid_only_when_that_pays():
    night = dict(ceiling_w=3600.0, off_peak=True, dual_tariff=True)
    # 20 cents through 85 % plus 5 cents wear is 28.5: under the 40 of the day.
    d, _ = run(priced(mode=MODE_OFF_PEAK),
               ctx(-500.0, cost_now=0.20, cost_best=0.40, gain_now=0.10, **night))
    assert d.reason == battery.REASON_CHARGING_GRID
    # A night price of 32 cents makes it 42.6.
    d, _ = run(priced(mode=MODE_OFF_PEAK),
               ctx(-500.0, cost_now=0.32, cost_best=0.40, gain_now=0.10, **night))
    assert d.power_w <= 0
    assert d.reason != battery.REASON_CHARGING_GRID


def test_forced_and_charge_once_are_not_weighed():
    night = dict(ceiling_w=3600.0, cost_now=0.40, cost_best=0.40, gain_now=0.10)
    d, _ = run(priced(mode=MODE_FORCED), ctx(-500.0, **night))
    assert d.power_w == 3100.0
    d, _ = run(priced(charge_once=True), ctx(-500.0, **night))
    assert d.power_w == 3100.0


def test_restoring_the_reserve_is_not_weighed():
    c = ctx(-500.0, ceiling_w=3600.0, off_peak=True, dual_tariff=True,
            cost_now=0.39, cost_best=0.40, gain_now=0.10)
    d, _ = run(priced(soc=10.0), c)
    assert d.reason == battery.REASON_RESTORING


def test_a_small_deficit_is_not_discharged_for():
    state = BatteryState()
    for i in range(8):
        d, _ = run(batt(min_discharge_w=100.0), ctx(-60.0), state, NOW + timedelta(seconds=10 * i))
        assert (d.power_w, d.reason) == (0.0, battery.REASON_IDLE)


def test_a_deficit_that_lasts_is_discharged_for_and_held_down_to_half():
    state = BatteryState()
    for i in range(8):
        d, _ = run(batt(min_discharge_w=100.0), ctx(-150.0), state, NOW + timedelta(seconds=10 * i))
    assert d.power_w == -150.0
    for i in range(8, 20):
        d, _ = run(batt(min_discharge_w=100.0), ctx(-70.0), state, NOW + timedelta(seconds=10 * i))
    assert d.power_w == -70.0
    for i in range(20, 40):
        d, _ = run(batt(min_discharge_w=100.0), ctx(-40.0), state, NOW + timedelta(seconds=10 * i))
    assert d.power_w == 0.0


# ---- the cheap tariff period -------------------------------------------------

def test_in_the_cheap_period_what_is_kept_for_the_dear_one_is_not_discharged():
    night = dict(off_peak=True, dual_tariff=True)
    d, _ = run(batt(soc=50.0, offpeak_floor_soc=60.0), ctx(-900.0, **night))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_KEPT_FOR_PEAK)
    d, _ = run(batt(soc=70.0, offpeak_floor_soc=60.0), ctx(-900.0, **night))
    assert d.power_w == -900.0


def test_in_the_dear_period_it_discharges_to_the_reserve_as_before():
    d, _ = run(batt(soc=50.0, offpeak_floor_soc=60.0), ctx(-900.0, dual_tariff=True))
    assert d.power_w == -900.0


def test_what_is_kept_is_still_there_for_a_peak():
    c = ctx(-2600.0, peak_need_w=1800.0, off_peak=True, dual_tariff=True)
    d, _ = run(batt(soc=50.0, offpeak_floor_soc=100.0), c)
    assert (d.power_w, d.reason) == (-1800.0, battery.REASON_PEAK)


# ---- a boost ---------------------------------------------------------------

def test_a_boost_discharges_for_the_car():
    # The house is 300 W short and the car draws 3 kW: both are covered.
    d, _ = run(batt(), ctx(-300.0, boost_w=3000.0))
    assert (d.power_w, d.reason) == (-3300.0, battery.REASON_BOOST)


def test_a_boost_is_not_weighed_and_ignores_what_is_kept():
    c = ctx(-300.0, boost_w=3000.0, off_peak=True, dual_tariff=True,
            cost_now=0.12, cost_best=0.40, gain_now=0.10)
    d, _ = run(priced(offpeak_floor_soc=100.0, min_discharge_w=100.0), c)
    assert d.power_w == -3300.0


def test_at_its_floor_a_boost_covers_the_house_only():
    d, _ = run(batt(soc=40.0, boost_floor_soc=40.0), ctx(-300.0, boost_w=3000.0))
    assert (d.power_w, d.reason) == (-300.0, battery.REASON_DISCHARGING)


def test_a_boost_never_goes_under_the_reserve():
    d, _ = run(batt(soc=20.0, boost_floor_soc=5.0), ctx(-300.0, boost_w=3000.0))
    assert d.power_w == 0.0


# ---- a recorded evening: hogeheide, Saturday 12 December 2026 --------------
#
# A car charging on grid power, then cooking: the house alone went to 6 kW.
# EMS throttled the car and shed it at 17:50:25 UTC; High and Critical came
# on anyway, and the quarter was saved only because the cooking was switched
# off by hand at 17:53. The recording (tests/scenarios/
# hogeheide_cooking_load_charger_shed.jsonl) has no battery: here one is put
# in, and nobody switches anything off but EMS.

_COOKING = pathlib.Path(__file__).resolve().parent / "scenarios" / (
    "hogeheide_cooking_load_charger_shed.jsonl"
)
# The meter's quarter: its running average dropped back at 17:45:15.
_COOKING_START = datetime(2026, 12, 12, 17, 45, 15, tzinfo=timezone.utc)
_COOKING_END = _COOKING_START + timedelta(seconds=DEMAND_QUARTER_SECONDS)
# The month peak that evening: 4.0 kW (the minimal_peak_warning floor) less
# the 0.3 kW High safety.
_COOKING_HIGH_KW = 3.7


def _cooking_cycles() -> list[tuple[datetime, float, float]]:
    """(time, grid W, car amps) of each cycle in the quarter.

    From the first Critical cycle on, the recording shows the cooking being
    switched off by hand. That is left out: the house is held at the last
    draw recorded before it, with the car shed.
    """
    cycles: list[tuple[datetime, float, float]] = []
    held = None
    for line in _COOKING.read_text().splitlines():
        record = json.loads(line)
        now = datetime.fromisoformat(record["now"])
        if now >= _COOKING_END:
            break
        if held is None and record["kind"] != "optimize":
            held = cycles[-1][1]
        if now < _COOKING_START:
            continue
        if held is not None:
            cycles.append((now, held, 0.0))
            continue
        car = record["appliances"][0]["input"]
        cycles.append((now, record["energy"]["grid_w"], car["measured_amps"]))
    return cycles


def _replay_cooking(b: BatteryInput) -> dict:
    """Run the battery over the quarter as the shell would, cycle by cycle.

    The battery does what it is told; what it discharges comes off the meter.
    The peak need is worked out as in the coordinator: only once the car
    draws nothing, past the first minute, against the High limit.
    """
    voltage = 230.0
    cycles = _cooking_cycles()
    state = BatteryState()
    quarter_ws = discharged_ws = 0.0
    power = 0.0
    reasons: set[str] = set()
    beside_the_car = False
    for i, (now, grid_w, car_amps) in enumerate(cycles):
        until = cycles[i + 1][0] if i + 1 < len(cycles) else _COOKING_END
        live = replace(b, charge_w=max(power, 0.0), discharge_w=max(-power, 0.0))
        readings(live, state, now)
        discharge_w = state.seen_discharge_w
        done = (now - _COOKING_START).total_seconds()
        need = 0.0
        if car_amps <= NOT_CONSUMING_AMPS and done >= DEMAND_PROJECTION_SKIP_SECONDS:
            allowed_kw = rest_of_quarter_kw(
                quarter_ws / DEMAND_QUARTER_SECONDS / 1000.0,
                DEMAND_QUARTER_SECONDS - done, _COOKING_HIGH_KW,
            )
            need = battery.peak_need_w(grid_w - discharge_w, discharge_w, allowed_kw * 1000.0)
        house_w = grid_w - car_amps * voltage
        d = decide(live, state, ctx(-house_w, off_peak=True, dual_tariff=True,
                                    peak_need_w=need), now)
        power = d.power_w or 0.0
        if power < 0:
            reasons.add(d.reason)
            beside_the_car = beside_the_car or car_amps > NOT_CONSUMING_AMPS
        seconds = (until - now).total_seconds()
        quarter_ws += (grid_w + min(power, 0.0)) * seconds
        discharged_ws += max(-power, 0.0) * seconds
    return {
        "quarter_kw": quarter_ws / DEMAND_QUARTER_SECONDS / 1000.0,
        "discharged_kwh": discharged_ws / 3_600_000.0,
        "reasons": reasons,
        "beside_the_car": beside_the_car,
    }


def test_the_cooking_evening_without_a_battery_sets_a_new_peak():
    # Up to the first Critical cycle the replay is the recording; from there
    # the cooking stays on. That would have ended the quarter far over 3.7.
    r = _replay_cooking(batt(soc=100.0, max_discharge_w=0.0))
    assert r["quarter_kw"] > 5.0
    assert r["discharged_kwh"] == 0.0


@pytest.mark.parametrize("b", [
    # The weekend is cheap all day: in `off_peak` the battery sits full and
    # does not discharge for the house, only for a peak.
    batt(mode=MODE_OFF_PEAK, soc=100.0),
    # In winter in `full_solar` it sits at its reserve.
    batt(mode=MODE_FULL_SOLAR, soc=20.0),
], ids=["off_peak_full", "full_solar_at_reserve"])
def test_the_cooking_evening_is_held_at_the_high_limit_with_3_5_kw(b):
    r = _replay_cooking(replace(b, max_discharge_w=3500.0))
    assert r["quarter_kw"] <= _COOKING_HIGH_KW + 0.02
    assert r["quarter_kw"] >= _COOKING_HIGH_KW - 0.1  # no more than it takes
    assert r["reasons"] == {battery.REASON_PEAK}
    # The car is shed first: the battery never steps in beside it.
    assert r["beside_the_car"] is False
    # Within what the reserve holds above the floor (15 % of a 5 kWh battery).
    assert r["discharged_kwh"] < 0.75


def test_the_cooking_evening_is_not_saved_with_800_w():
    # The Anker's factory limit: it takes half a kW off the quarter, and the
    # peak is set all the same.
    r = _replay_cooking(batt(mode=MODE_OFF_PEAK, soc=100.0, max_discharge_w=800.0))
    assert r["reasons"] == {battery.REASON_PEAK}
    assert r["quarter_kw"] > 4.5


def test_only_off_peak_and_forced_charge_from_the_grid():
    assert battery.charges_from_grid(MODE_OFF_PEAK)
    assert battery.charges_from_grid(MODE_FORCED)
    for mode in (MODE_FULL_SOLAR, MODE_PARTIAL_SOLAR, MODE_UNMANAGED):
        assert not battery.charges_from_grid(mode)


# ---- writing the unchanged setpoint again ------------------------------------

def _writes(state, b, c, start, seconds):
    """How often the setpoint is written in ``seconds``, one cycle per 10 s."""
    count = 0
    for i in range(seconds // 10):
        d, _ = run(b, c, state, start + timedelta(seconds=10 * (i + 1)))
        count += d.write
    return count


def test_a_battery_that_does_what_it_was_told_is_written_again_once_an_hour():
    state = BatteryState()
    run(batt(soc=20.0), ctx(-500.0), state)      # at its reserve: 0 W
    assert _writes(state, batt(soc=20.0), ctx(-500.0), NOW, 3590) == 0
    d, _ = run(batt(soc=20.0), ctx(-500.0), state, NOW + timedelta(seconds=3600))
    assert (d.power_w, d.write) == (0.0, True)


def test_a_battery_that_does_not_follow_is_written_again_every_five_minutes():
    """Told to charge 1800 W and taking nothing: it may have forgotten."""
    state = BatteryState()
    run(batt(), ctx(1800.0), state)
    assert _writes(state, batt(charge_w=0.0), ctx(1800.0), NOW, 1800) == 6
    # Once it takes it, no more.
    t = NOW + timedelta(seconds=1800)
    assert _writes(state, batt(charge_w=1800.0), ctx(1800.0), t, 1200) == 0


def test_a_battery_that_runs_while_told_to_stop_is_written_again():
    state = BatteryState()
    run(batt(soc=20.0), ctx(-500.0), state)
    busy = batt(soc=20.0, charge_w=900.0)
    assert _writes(state, busy, ctx(-500.0), NOW, 600) == 2


@pytest.mark.parametrize("gone", [
    dict(soc=None), dict(charge_w=None), dict(available=False),
])
def test_back_after_it_could_not_be_reached_it_is_written_at_once(gone):
    """It may have restarted, and then it has forgotten its setpoint."""
    state = BatteryState()
    run(batt(soc=20.0), ctx(-500.0), state)
    d, _ = run(batt(soc=20.0), ctx(-500.0), state, NOW + timedelta(seconds=10))
    assert d.write is False
    d, _ = run(batt(**{"soc": 20.0, **gone}), ctx(-500.0), state, NOW + timedelta(seconds=20))
    assert (d.reason, d.write) == (battery.REASON_UNAVAILABLE, False)
    d, _ = run(batt(soc=20.0), ctx(-500.0), state, NOW + timedelta(seconds=30))
    assert (d.power_w, d.write) == (0.0, True)
    d, _ = run(batt(soc=20.0), ctx(-500.0), state, NOW + timedelta(seconds=40))
    assert d.write is False


# ---- a sensor that reads the device's own setpoint back -----------------------

def test_with_a_readback_that_agrees_nothing_is_written_again():
    """Not after an hour, and not while it takes less than it was told
    (tapering off near full): the device holds what it was given."""
    state = BatteryState()
    run(batt(setpoint_w=1800.0), ctx(1800.0), state)
    tapering = batt(setpoint_w=1800.0, charge_w=400.0)
    assert _writes(state, tapering, ctx(1800.0), NOW, 2 * 3600) == 0


def test_a_readback_that_shows_another_setpoint_is_written_after_a_minute():
    """The device restarted and holds 0 W: written again once the sensor
    has had time to follow, then every five minutes while it still differs."""
    state = BatteryState()
    run(batt(setpoint_w=0.0), ctx(1800.0), state)
    lost = batt(setpoint_w=0.0, charge_w=1800.0)
    d, _ = run(lost, ctx(1800.0), state, NOW + timedelta(seconds=50))
    assert d.write is False
    d, _ = run(lost, ctx(1800.0), state, NOW + timedelta(seconds=60))
    assert (d.power_w, d.write) == (1800.0, True)
    # Still another value (a device that limits what it is given): not every minute.
    assert _writes(state, lost, ctx(1800.0), NOW + timedelta(seconds=60), 290) == 0
    assert _writes(state, lost, ctx(1800.0), NOW + timedelta(seconds=350), 600) == 2
    # It agrees again: nothing more, and the next loss is answered within the minute.
    t = NOW + timedelta(seconds=950)
    assert _writes(state, batt(setpoint_w=1800.0, charge_w=1800.0), ctx(1800.0), t, 600) == 0
    assert state.readback_writes == 0


def test_a_readback_within_a_few_watts_is_the_same_setpoint():
    state = BatteryState()
    run(batt(setpoint_w=1790.0), ctx(1800.0), state)
    assert _writes(state, batt(setpoint_w=1790.0, charge_w=1800.0), ctx(1800.0), NOW, 3600) == 0


def test_a_readback_that_cannot_be_read_falls_back_on_the_clock():
    state = BatteryState()
    run(batt(soc=20.0), ctx(-500.0), state)
    assert _writes(state, batt(soc=20.0, setpoint_w=None), ctx(-500.0), NOW, 3600) == 1


# ---- discharging for the house switched off ---------------------------------

def test_with_discharging_for_the_house_off_it_keeps_everything_in_both_periods():
    """The battery is there for the quarter-hour peak alone."""
    off = batt(soc=80.0, house_discharge=False)
    d, _ = run(off, ctx(-900.0, dual_tariff=True))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_HOUSE_OFF)
    d, _ = run(off, ctx(-900.0, off_peak=True, dual_tariff=True))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_HOUSE_OFF)
    d, _ = run(off, ctx(-900.0))           # a single tariff
    assert (d.power_w, d.reason) == (0.0, battery.REASON_HOUSE_OFF)


def test_with_discharging_for_the_house_off_it_still_charges_on_the_sun():
    d, _ = run(batt(soc=80.0, house_discharge=False), ctx(1800.0))
    assert (d.power_w, d.reason) == (1800.0, battery.REASON_CHARGING_SOLAR)


def test_with_discharging_for_the_house_off_a_peak_is_still_answered():
    d, _ = run(batt(soc=80.0, house_discharge=False), ctx(-2600.0, peak_need_w=1800.0))
    assert (d.power_w, d.reason) == (-1800.0, battery.REASON_PEAK)
    # And waited for like any other, above the reserve too.
    d, _ = run(batt(soc=80.0, house_discharge=False), ctx(-2600.0, peak_need_w=700.0))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_PEAK_WAIT)


def test_with_discharging_for_the_house_off_a_boost_still_runs():
    """You asked for it."""
    d, _ = run(batt(soc=80.0, house_discharge=False), ctx(-300.0, boost_w=3000.0))
    assert (d.power_w, d.reason) == (-3300.0, battery.REASON_BOOST)


def test_the_choices_on_offer_follow_the_tariff():
    assert battery.discharge_choices(True) == ["always", "smart", "never", "off"]
    assert battery.discharge_choices(False) == ["always", "off"]
    # One that is about the cheap period says nothing without one.
    assert battery.discharge_choice("never", False) == "always"
    assert battery.discharge_choice("smart", False) == "always"
    assert battery.discharge_choice("off", False) == "off"
    assert battery.discharge_choice("never", True) == "never"
    assert battery.discharge_choice(None, True) == "always"
    assert battery.discharge_choice("gone", True) == "always"
