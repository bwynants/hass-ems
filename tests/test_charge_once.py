"""Tests for the one-off charge: its phases and everything that ends it."""
from datetime import datetime, timedelta

from ems_core import charge_once
from ems_core.charge_once import (
    ChargeOnce, step, choices_for,
    OFF, NOW, NOW_BATTERY, NEXT_OFF_PEAK,
    PHASE_IDLE, PHASE_WAITING, PHASE_ACTIVE, PHASE_PAUSED,
    EVENT_STARTED, EVENT_PAUSED, EVENT_RESUMED,
    END_LEVEL, END_UNPLUGGED, END_STOPPED_DRAWING, END_CAR_SWAP, END_TIME_LIMIT,
    END_OFF_PEAK_OVER, END_UNMANAGED, END_NO_TARIFF,
    IDLE_END_SECONDS,
)
from ems_core.const import MODE_OFF_PEAK, MODE_UNMANAGED

T0 = datetime(2026, 12, 15, 20, 0, 0)


def _at(seconds):
    return T0 + timedelta(seconds=seconds)


def _asked(choice):
    state = ChargeOnce()
    state.request(choice)
    return state


def _step(state, seconds=0, **kw):
    base = dict(
        now=_at(seconds), mode=MODE_OFF_PEAK, dual_tariff=True, off_peak=False,
        connected=True,
    )
    base.update(kw)
    return step(state, **base)


def _running(choice=NOW, **kw):
    state = _asked(choice)
    assert _step(state, off_peak=True, **kw) == EVENT_STARTED
    return state


# ---- asking ------------------------------------------------------------------

def test_nothing_asked_does_nothing():
    state = ChargeOnce()
    assert _step(state) is None
    assert state.phase == PHASE_IDLE and not state.active


def test_next_off_peak_is_offered_only_with_a_tariff_sensor():
    assert choices_for(True) == [OFF, NOW, NEXT_OFF_PEAK]
    assert choices_for(False) == [OFF, NOW]


def test_asking_again_starts_over():
    state = _running()
    state.request(NEXT_OFF_PEAK)
    assert (state.choice, state.phase, state.started_at) == (NEXT_OFF_PEAK, PHASE_WAITING, None)
    state.request(OFF)
    assert (state.choice, state.phase) == (OFF, PHASE_IDLE)


# ---- starting ----------------------------------------------------------------

def test_now_starts_at_once_whatever_the_tariff():
    state = _asked(NOW)
    assert _step(state, off_peak=False) == EVENT_STARTED
    assert state.active and state.started_at == T0


def test_now_starts_without_a_tariff_sensor():
    state = _asked(NOW)
    assert _step(state, dual_tariff=False, off_peak=None) == EVENT_STARTED


def test_next_off_peak_waits_for_the_cheap_period():
    state = _asked(NEXT_OFF_PEAK)
    assert _step(state, off_peak=False) is None
    assert state.phase == PHASE_WAITING and not state.active
    assert _step(state, 3600, off_peak=True) == EVENT_STARTED
    assert state.active and state.started_at == _at(3600)


def test_next_off_peak_starts_at_once_when_it_is_already_cheap():
    state = _asked(NEXT_OFF_PEAK)
    assert _step(state, off_peak=True) == EVENT_STARTED


def test_a_waiting_charge_waits_for_the_car():
    # Asked for in the afternoon, plugged in during the night.
    state = _asked(NEXT_OFF_PEAK)
    assert _step(state, off_peak=True, connected=False) is None
    assert state.phase == PHASE_WAITING
    assert _step(state, 600, off_peak=True, connected=True) == EVENT_STARTED


def test_an_unknown_connection_does_not_hold_up_the_start():
    state = _asked(NOW)
    assert _step(state, connected=None) == EVENT_STARTED


def test_a_waiting_charge_is_not_ended_by_the_peak_hours():
    state = _asked(NEXT_OFF_PEAK)
    for seconds in range(0, 6 * 3600, 600):
        assert _step(state, seconds, off_peak=False) is None
    assert state.choice == NEXT_OFF_PEAK


# ---- ending ------------------------------------------------------------------

def test_ends_at_the_level():
    state = _running(soc=60.0, stop_soc=80.0)
    assert _step(state, 10, off_peak=True, soc=79.0, stop_soc=80.0) is None
    assert _step(state, 20, off_peak=True, soc=80.0, stop_soc=80.0) == END_LEVEL
    assert (state.choice, state.phase) == (OFF, PHASE_IDLE)


def test_a_car_already_at_the_level_is_not_started():
    state = _asked(NOW)
    assert _step(state, soc=100.0, stop_soc=100.0) == END_LEVEL
    assert not state.active


def test_an_unknown_state_of_charge_ends_nothing():
    state = _running(soc=60.0, stop_soc=80.0)
    assert _step(state, 10, off_peak=True, soc=None, stop_soc=80.0) is None
    assert state.active


def test_ends_when_unplugged_while_charging():
    state = _running()
    assert _step(state, 10, off_peak=True, connected=False) == END_UNPLUGGED
    assert state.choice == OFF


def test_an_unknown_connection_ends_nothing():
    state = _running()
    assert _step(state, 10, off_peak=True, connected=None) is None
    assert state.active


def test_ends_when_another_car_is_plugged_in():
    state = _running(car="Megane")
    assert _step(state, 10, off_peak=True, car="Megane") is None
    assert _step(state, 20, off_peak=True, car=None) is None      # sensor dropout
    assert _step(state, 30, off_peak=True, car="X1") == END_CAR_SWAP


def test_the_car_is_learned_when_its_name_comes_late():
    state = _running(car=None)
    assert _step(state, 10, off_peak=True, car="Megane") is None
    assert _step(state, 20, off_peak=True, car="X1") == END_CAR_SWAP


def test_ends_at_the_time_limit_counted_from_the_start():
    state = _asked(NEXT_OFF_PEAK)
    _step(state, off_peak=False)
    # Three hours of waiting do not count.
    assert _step(state, 3 * 3600, off_peak=True, max_hours=2) == EVENT_STARTED
    assert _step(state, 5 * 3600 - 10, off_peak=True, max_hours=2) is None
    assert _step(state, 5 * 3600, off_peak=True, max_hours=2) == END_TIME_LIMIT


def test_no_time_limit_at_zero_hours():
    state = _running(max_hours=0)
    assert _step(state, 40 * 3600, off_peak=True, max_hours=0) is None
    assert state.active


def test_next_off_peak_ends_when_the_cheap_period_is_over():
    state = _running(NEXT_OFF_PEAK)
    assert _step(state, 3600, off_peak=True) is None
    assert _step(state, 7200, off_peak=False) == END_OFF_PEAK_OVER
    assert state.choice == OFF


def test_now_is_not_ended_by_the_tariff():
    state = _running(NOW)
    assert _step(state, 3600, off_peak=False) is None
    assert _step(state, 7200, off_peak=None) is None
    assert state.active


def test_ends_when_the_car_stops_drawing():
    # A car that stops at its own limit of 80 % never reaches 100 %.
    state = _running(soc=70.0, stop_soc=100.0)
    kw = dict(off_peak=True, soc=80.0, stop_soc=100.0, switched_on=True)
    assert _step(state, 10, drawing_amps=16.0, **kw) is None
    assert _step(state, 20, drawing_amps=0.0, **kw) is None
    assert _step(state, 20 + IDLE_END_SECONDS - 10, drawing_amps=0.0, **kw) is None
    assert _step(state, 20 + IDLE_END_SECONDS, drawing_amps=0.0, **kw) == END_STOPPED_DRAWING


def test_a_car_that_never_drew_is_not_done():
    # That is a charger that does not start: the "not consuming" warning's
    # business, not a finished charge.
    state = _running()
    for seconds in range(10, 3 * IDLE_END_SECONDS, 10):
        assert _step(state, seconds, off_peak=True, switched_on=True, drawing_amps=0.0) is None
    assert state.active


def test_drawing_nothing_while_ems_has_it_off_is_not_done():
    # Shed for the peak: the car did not stop by itself.
    state = _running()
    _step(state, 10, off_peak=True, switched_on=True, drawing_amps=16.0)
    for seconds in range(20, 3 * IDLE_END_SECONDS, 10):
        assert _step(state, seconds, off_peak=True, switched_on=False, drawing_amps=0.0) is None
    # Back on: the idle time counts from here.
    start = 3 * IDLE_END_SECONDS
    assert _step(state, start, off_peak=True, switched_on=True, drawing_amps=0.0) is None
    assert _step(
        state, start + IDLE_END_SECONDS - 10, off_peak=True, switched_on=True, drawing_amps=0.0
    ) is None


def test_a_power_sensor_dropout_is_not_a_car_that_stopped():
    state = _running()
    _step(state, 10, off_peak=True, switched_on=True, drawing_amps=16.0)
    _step(state, 20, off_peak=True, switched_on=True, drawing_amps=0.0)
    assert _step(state, 30, off_peak=True, switched_on=True, drawing_amps=None) is None
    # The count starts again after the dropout.
    assert _step(state, 40, off_peak=True, switched_on=True, drawing_amps=0.0) is None
    assert _step(
        state, 30 + IDLE_END_SECONDS, off_peak=True, switched_on=True, drawing_amps=0.0
    ) is None
    assert state.active


def test_drawing_again_resets_the_idle_time():
    state = _running()
    kw = dict(off_peak=True, switched_on=True)
    _step(state, 10, drawing_amps=16.0, **kw)
    _step(state, 20, drawing_amps=0.0, **kw)
    _step(state, 200, drawing_amps=8.0, **kw)
    assert _step(state, 20 + IDLE_END_SECONDS, drawing_amps=0.0, **kw) is None
    assert state.active


# ---- unmanaged, single tariff ------------------------------------------------

def test_an_unmanaged_appliance_is_never_charged_once():
    state = _asked(NOW)
    assert _step(state, mode=MODE_UNMANAGED) == END_UNMANAGED
    assert state.choice == OFF and not state.active


def test_next_off_peak_ends_when_the_tariff_sensor_is_removed():
    state = _asked(NEXT_OFF_PEAK)
    assert _step(state, dual_tariff=False, off_peak=None) == END_NO_TARIFF
    assert state.choice == OFF


# ---- tariff unknown ----------------------------------------------------------

def test_an_unknown_tariff_pauses_and_the_cheap_period_resumes():
    state = _running(NEXT_OFF_PEAK)
    assert _step(state, 900, off_peak=None) == EVENT_PAUSED
    assert state.phase == PHASE_PAUSED and not state.active
    assert _step(state, 910, off_peak=None) is None
    assert _step(state, 1800, off_peak=True) == EVENT_RESUMED
    # The start is the first one: the time limit does not begin again.
    assert state.active and state.started_at == T0


def test_a_paused_charge_ends_when_the_tariff_comes_back_as_peak():
    state = _running(NEXT_OFF_PEAK)
    _step(state, 900, off_peak=None)
    assert _step(state, 1800, off_peak=False) == END_OFF_PEAK_OVER


def test_a_paused_charge_ends_when_unplugged():
    state = _running(NEXT_OFF_PEAK)
    _step(state, 900, off_peak=None)
    assert _step(state, 910, off_peak=None, connected=False) == END_UNPLUGGED


def test_a_waiting_charge_keeps_waiting_while_the_tariff_is_unknown():
    state = _asked(NEXT_OFF_PEAK)
    assert _step(state, off_peak=None) is None
    assert state.phase == PHASE_WAITING


# ---- persistence -------------------------------------------------------------

def test_survives_a_save():
    state = _running(NEXT_OFF_PEAK, car="Megane")
    _step(state, 10, off_peak=True, switched_on=True, drawing_amps=16.0)
    restored = ChargeOnce.from_dict(state.to_dict(), datetime.fromisoformat)
    assert restored == ChargeOnce(
        choice=NEXT_OFF_PEAK, phase=PHASE_ACTIVE, started_at=T0, drew=True, car="Megane",
    )


def test_a_boost_survives_a_save():
    state = _running(NOW_BATTERY)
    restored = ChargeOnce.from_dict(state.to_dict(), datetime.fromisoformat)
    assert restored.choice == NOW_BATTERY and restored.boost
    assert restored.started_at == state.started_at


def test_a_waiting_charge_survives_a_save():
    state = _asked(NEXT_OFF_PEAK)
    restored = ChargeOnce.from_dict(state.to_dict(), datetime.fromisoformat)
    assert restored == ChargeOnce(choice=NEXT_OFF_PEAK, phase=PHASE_WAITING)


def test_a_broken_save_reads_as_nothing_asked():
    for raw in ({}, {"choice": "later", "phase": "active"}, {"choice": NOW, "phase": "?"},
                {"choice": NOW, "phase": PHASE_IDLE}):
        assert ChargeOnce.from_dict(raw, datetime.fromisoformat) == ChargeOnce()


def test_defaults():
    assert charge_once.DEFAULT_STOP_SOC == 100
    assert charge_once.DEFAULT_MAX_HOURS == 8
