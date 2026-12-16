"""The home battery's decision core (ems_core.battery)."""
from datetime import datetime, timedelta, timezone

import pytest

from ems_core import battery
from ems_core.battery import (
    BatteryContext, BatteryInput, BatteryState, decide, readings,
)
from ems_core.const import (
    MODE_FORCED, MODE_FULL_SOLAR, MODE_OFF_PEAK, MODE_PARTIAL_SOLAR, MODE_UNMANAGED,
)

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
    assert d.power_w == -900.0


def test_discharge_is_capped_at_its_maximum():
    d, _ = run(batt(max_discharge_w=800.0), ctx(-2500.0))
    assert d.power_w == -800.0


# ---- the peak --------------------------------------------------------------

def test_goes_below_the_reserve_for_a_peak():
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=700.0, dual_tariff=True))
    assert (d.power_w, d.reason) == (-700.0, battery.REASON_PEAK)


def test_a_peak_discharge_never_exceeds_the_house():
    d, _ = run(batt(soc=12.0), ctx(-400.0, peak_need_w=1500.0))
    assert d.power_w == -400.0


def test_no_peak_discharge_at_the_floor():
    d, _ = run(batt(soc=5.0), ctx(-2600.0, peak_need_w=700.0))
    assert d.power_w == 0.0


def test_a_peak_discharge_does_not_wait_to_change_direction():
    state = BatteryState()
    run(batt(soc=12.0), ctx(1000.0, dual_tariff=True), state)
    d, _ = run(batt(soc=12.0), ctx(-2600.0, peak_need_w=700.0, dual_tariff=True),
               state, NOW + timedelta(seconds=10))
    assert d.power_w == -700.0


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
    d, _ = run(batt(), ctx(1900.0), state, NOW + timedelta(seconds=20))
    assert (d.power_w, d.write) == (1900.0, True)


def test_going_to_zero_is_always_written():
    state = BatteryState()
    run(batt(), ctx(40.0), state)
    d, _ = run(batt(), ctx(0.0), state, NOW + timedelta(seconds=10))
    assert (d.power_w, d.write) == (0.0, True)


def test_changing_direction_stops_first():
    state = BatteryState()
    run(batt(), ctx(1800.0), state)
    d, _ = run(batt(), ctx(-900.0), state, NOW + timedelta(seconds=10))
    assert (d.power_w, d.reason) == (0.0, battery.REASON_SWITCH_DELAY)
    d, _ = run(batt(), ctx(-900.0), state, NOW + timedelta(seconds=80))
    assert d.power_w == -900.0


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
