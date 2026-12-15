"""Tests for the per-appliance decision reasons and the decision log."""
from datetime import datetime, timedelta

from ems_core import DecisionLog, ApplianceDecision
from ems_core.optimizer import optimize, critical_shed, quarter_id
from ems_core.models import ApplianceInput, ApplianceState, EnergyInput
from ems_core.const import (
    DECISION_REASONS, DEMAND_QUARTER_SECONDS, PEAK_SHED_GUARD_SECONDS,
    PEAK_GATE_SHED_CYCLES,
    PEAK_CUT_HOLD_SECONDS, FIXED_AMPS_MAX_STEP_UP,
    MODE_FORCED, MODE_PARTIAL_SOLAR, MODE_FULL_SOLAR, MODE_OFF_PEAK, MODE_UNMANAGED,
)

T0 = datetime(2026, 7, 1, 8, 0, 0)
T_LATE = T0 + timedelta(seconds=DEMAND_QUARTER_SECONDS - PEAK_SHED_GUARD_SECONDS)


def _app(**kw):
    base = dict(
        name="a", priority=100, min_amps=6, max_amps=16, mode=MODE_PARTIAL_SOLAR,
        has_fixed_amps=False, fixed_amps_value=None, fixed_amps_hold_seconds=120,
        partial_min_excess_amps=4.0, hysteresis_seconds=120, averaging_window_seconds=180,
        connected=True, entity_on=False, measured_amps=None,
    )
    base.update(kw)
    base.setdefault("uid", base["name"])
    return ApplianceInput(**base)


def _energy(**kw):
    base = dict(
        grid_w=None, solar_w=0.0, house_load_w=0.0, voltage=230, off_peak=False,
        cost_peak=0.40, cost_offpeak=0.20, gain_peak=0.10, gain_offpeak=0.10,
    )
    base.update(kw)
    return EnergyInput(**base)


def _one(res):
    assert len(res.decisions) == 1
    return res.decisions[0]


def _run(app, states=None, excess=0.0, peak=None, now=T0, **energy):
    return optimize([app], {} if states is None else states, excess_amps=excess,
                    peak_amps=peak, energy=_energy(**energy), now=now)


# ---- reasons ---------------------------------------------------------------

def test_every_appliance_gets_exactly_one_decision_with_a_known_reason():
    apps = [
        _app(name="u", mode=MODE_UNMANAGED, entity_on=True),
        _app(name="f", mode=MODE_FORCED),
        _app(name="s", mode=MODE_FULL_SOLAR),
        _app(name="d", connected=False),
    ]
    res = optimize(apps, {}, excess_amps=2.0, peak_amps=None, energy=_energy(), now=T0)
    assert sorted(d.uid for d in res.decisions) == ["d", "f", "s", "u"]
    assert all(d.reason in DECISION_REASONS for d in res.decisions)
    # A decision says "on" exactly for the appliances the result activates
    # (the unmanaged one reports its own switch).
    on = {d.uid for d in res.decisions if d.on and d.reason != "unmanaged"}
    assert on == set(res.active)


def test_unmanaged_reports_its_own_switch_state():
    d = _one(_run(_app(mode=MODE_UNMANAGED, entity_on=True)))
    assert (d.on, d.reason) == (True, "unmanaged")


def test_not_connected():
    d = _one(_run(_app(connected=False), excess=20.0))
    assert (d.on, d.reason) == (False, "not_connected")


def test_forced_and_soc_forced():
    d = _one(_run(_app(mode=MODE_FORCED)))
    assert (d.on, d.reason, d.mode) == (True, "forced", MODE_FORCED)
    car = _app(mode=MODE_PARTIAL_SOLAR, soc=20.0, force_charge_below_soc=50.0)
    d = _one(_run(car))
    assert (d.on, d.reason, d.mode) == (True, "soc_forced", MODE_FORCED)
    # A one-off charge names itself; under both, the car-SoC rule is named.
    d = _one(_run(_app(mode=MODE_PARTIAL_SOLAR, charge_once=True)))
    assert (d.on, d.reason, d.mode) == (True, "charge_once", MODE_FORCED)
    d = _one(_run(_app(mode=MODE_PARTIAL_SOLAR, soc=20.0, force_charge_below_soc=50.0,
                       charge_once=True)))
    assert (d.on, d.reason) == (True, "soc_forced")


def test_solar_reasons():
    d = _one(_run(_app(mode=MODE_FULL_SOLAR), excess=3.0))
    assert (d.on, d.reason) == (False, "no_surplus")
    d = _one(_run(_app(mode=MODE_PARTIAL_SOLAR), excess=10.0))
    assert (d.on, d.reason) == (True, "solar")
    assert d.draw == 6 and d.available == 10.0


def test_full_solar_spike_is_named():
    app = _app(mode=MODE_FULL_SOLAR)
    states = {"a": ApplianceState()}
    states["a"].excess_history.extend([0.0] * 17 + [10.0])
    d = _one(_run(app, states, excess=10.0))
    assert (d.on, d.reason) == (False, "solar_spike")


def test_off_peak_mode_reasons():
    app = _app(mode=MODE_OFF_PEAK)
    d = _one(_run(app, off_peak=True))
    assert (d.on, d.reason) == (True, "off_peak_tariff")
    d = _one(_run(app, off_peak=False))
    assert (d.on, d.reason) == (False, "below_breakeven")


def test_hysteresis_delays_are_named_with_the_wait():
    app = _app(mode=MODE_PARTIAL_SOLAR)
    # Off 30 s ago, surplus is back: the start waits for the rest of the window.
    states = {"a": ApplianceState(is_on=False, last_change=T0 - timedelta(seconds=30))}
    d = _one(_run(app, states, excess=10.0))
    assert (d.on, d.reason, d.wait_seconds) == (False, "start_delayed", 90)
    # On 30 s ago, surplus gone: the stop waits.
    states = {"a": ApplianceState(is_on=True, last_change=T0 - timedelta(seconds=30))}
    d = _one(_run(_app(mode=MODE_PARTIAL_SOLAR, entity_on=True), states, excess=0.0))
    assert (d.on, d.reason, d.wait_seconds) == (True, "stop_delayed", 90)


def test_not_connected_wins_over_no_room_under_the_peak():
    # Nothing plugged in and the house over the limit: "not connected".
    d = _one(_run(_app(mode=MODE_FORCED, connected=False), excess=-10.0, peak=12.0))
    assert (d.on, d.reason, d.available) == (False, "not_connected", None)


def test_not_connected_wins_over_the_peak_lockout():
    states = {"a": ApplianceState(is_on=False, peak_shed_quarter=quarter_id(T0))}
    d = _one(_run(_app(mode=MODE_FORCED, connected=False), states, excess=5.0, peak=12.0))
    assert (d.on, d.reason, d.wait_seconds) == (False, "not_connected", None)


def test_peak_blocked_when_no_room_to_start():
    d = _one(_run(_app(mode=MODE_FORCED), excess=-10.0, peak=12.0))
    assert (d.on, d.reason) == (False, "peak_blocked")
    assert d.available == 2.0


def test_mode_reason_stays_when_the_peak_has_no_room_either():
    # Peak hours, no surplus: the mode keeps the charger off. The house load
    # swinging over the limit and back must not change the reason — each
    # change is a new entry in the decision log.
    app = _app(mode=MODE_OFF_PEAK)
    states, log, seen = {}, DecisionLog(), []
    for i, excess in enumerate([-2.0, -10.0, -2.0, -10.0, -2.0]):
        now = T0 + timedelta(seconds=10 * i)
        res = _run(app, states, excess=excess, peak=12.0, now=now)
        log.record(res.decisions, {}, now)
        seen.append(_one(res).reason)
    assert seen == ["below_breakeven"] * 5
    assert len(log.entries) == 1


def test_peak_blocked_when_the_mode_would_start_it():
    # Cheap tariff: the mode wants it on, the peak is what keeps it off.
    d = _one(_run(_app(mode=MODE_OFF_PEAK), excess=-10.0, peak=12.0, off_peak=True))
    assert (d.on, d.reason) == (False, "peak_blocked")


def test_peak_limited_when_the_ceiling_holds_the_setpoint_down():
    app = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6)
    d = _one(_run(app, excess=0.0, peak=10.0))
    assert (d.on, d.reason) == (True, "peak_limited")
    assert d.setpoint is not None and d.setpoint < 16
    # With room for the maximum it is plain "forced".
    d = _one(_run(app, excess=0.0, peak=30.0))
    assert (d.on, d.reason) == (True, "forced")


def test_peak_throttle_then_pending_then_shed_then_lockout():
    states = {"a": ApplianceState(is_on=True, last_change=T_LATE - timedelta(hours=1),
                                  last_fixed_amps=12.0)}
    app = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=12.0,
               entity_on=True, measured_amps=12.0)
    d = _one(_run(app, states, excess=-10.0, peak=12.0, now=T_LATE))
    assert (d.on, d.reason) == (True, "peak_throttle")
    # Now at the minimum: the debounce runs, then the shed, then the lockout.
    at_min = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6.0,
                  entity_on=True, measured_amps=6.0)
    states["a"].last_fixed_amps = 6.0
    seen = []
    for i in range(PEAK_GATE_SHED_CYCLES):
        now = T_LATE + timedelta(seconds=10 * (i + 1))
        seen.append(_one(_run(at_min, states, excess=-10.0, peak=12.0, now=now)).reason)
    assert seen[:-1] == ["peak_shed_pending"] * (PEAK_GATE_SHED_CYCLES - 1)
    assert seen[-1] == "peak_shed"
    assert states["a"].peak_shed_quarter == quarter_id(T_LATE)
    off = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6.0)
    d = _one(_run(off, states, excess=5.0, peak=12.0, now=T_LATE + timedelta(seconds=50)))
    assert (d.on, d.reason) == (False, "peak_lockout")
    assert 0 < d.wait_seconds <= PEAK_SHED_GUARD_SECONDS


def test_critical_shed_decisions():
    apps = [
        _app(name="hi", has_fixed_amps=True, fixed_amps_value=12.0, entity_on=True),
        _app(name="min", has_fixed_amps=True, fixed_amps_value=6.0, entity_on=True),
        _app(name="off"),
        _app(name="u", mode=MODE_UNMANAGED, entity_on=True),
    ]
    res = critical_shed(apps, {}, T0)
    got = {d.uid: (d.on, d.reason) for d in res.decisions}
    assert got == {
        "hi": (True, "critical_throttle"),
        "min": (False, "critical_off"),
        "off": (False, "critical_off"),
        "u": (True, "unmanaged"),
    }


# ---- the log ---------------------------------------------------------------

def _d(reason, on=True, setpoint=None, uid="a"):
    return ApplianceDecision(uid, on, reason, setpoint=setpoint)


def test_log_records_changes_not_cycles():
    log = DecisionLog()
    names = {"a": "Car"}
    for i in range(5):
        log.record([_d("solar", setpoint=8.0)], names, T0 + timedelta(seconds=10 * i))
    assert len(log.entries) == 1
    entry = log.entries[0]
    assert (entry["appliance"], entry["reason"], entry["time"]) == ("Car", "solar", T0)
    assert log.current["a"]["since"] == T0


def test_log_setpoint_move_is_logged_but_keeps_since():
    log = DecisionLog()
    log.record([_d("solar", setpoint=8.0)], {}, T0)
    t1 = T0 + timedelta(seconds=10)
    log.record([_d("solar", setpoint=9.0)], {}, t1)
    assert [e["setpoint"] for e in log.entries] == [8.0, 9.0]
    assert log.current["a"]["since"] == T0


def test_log_reason_change_restarts_since():
    log = DecisionLog()
    log.record([_d("solar")], {}, T0)
    t1 = T0 + timedelta(seconds=10)
    current = log.record([_d("no_surplus", on=False)], {}, t1)
    assert current["a"]["since"] == t1
    assert [e["reason"] for e in log.entries] == ["solar", "no_surplus"]


def test_log_drops_removed_appliances_and_is_bounded():
    log = DecisionLog(maxlen=3)
    log.record([_d("solar", uid="a"), _d("solar", uid="b")], {}, T0)
    current = log.record([_d("solar", uid="a")], {}, T0)
    assert set(current) == {"a"}
    for i in range(10):
        log.record([_d("solar", setpoint=float(i))], {}, T0)
    assert len(log.entries) == 3


# ---- an appliance that is on but draws nothing ------------------------------

def test_idle_appliance_with_a_power_sensor_releases_its_share():
    # A full car: switched on, power sensor reads 0. Nothing is deducted for
    # it, so the next appliance gets the whole surplus.
    car = _app(name="car", priority=1, has_fixed_amps=True, fixed_amps_value=10.0,
               entity_on=True, measured_amps=0.0, has_power_sensor=True,
               partial_min_excess_amps=0)
    boiler = _app(name="boiler", priority=2, min_amps=8, max_amps=8)
    states = {"car": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1),
                                    last_fixed_amps=10.0)}
    res = optimize([car, boiler], states, excess_amps=10.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["car", "boiler"]
    got = {d.uid: (d.reason, d.draw) for d in res.decisions}
    assert got == {"car": ("solar", 0.0), "boiler": ("solar", 8)}
    assert res.decided_amps == 8


# ---- grid measurement lost ---------------------------------------------------

def _lost(apps, states, now=T0):
    return optimize(apps, states, excess_amps=50.0, peak_amps=20.0,
                    energy=_energy(), now=now, measurement_lost=True)


def test_measurement_lost_holds_a_running_appliance_at_min():
    app = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=14.0,
               entity_on=True, measured_amps=13.8)
    states = {"a": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1),
                                  last_fixed_amps=14.0)}
    res = _lost([app], states)
    assert res.active == ["a"]
    assert [(c.uid, c.value) for c in res.fixed_amps_commands] == [("a", 6.0)]
    d = _one(res)
    assert (d.on, d.reason, d.setpoint) == (True, "measurement_lost", 6.0)
    # Counts as a grid-driven cut: the ramp back up is held and stepped.
    assert states["a"].peak_cut_at == T0 and states["a"].last_fixed_amps == 6.0
    # Once the entity reads the minimum, nothing more is written.
    at_min = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6.0,
                  entity_on=True, measured_amps=6.0)
    res = _lost([at_min], states, T0 + timedelta(seconds=10))
    assert res.active == ["a"] and res.fixed_amps_commands == []


def test_measurement_lost_starts_nothing_and_stops_nothing():
    off = _app(name="off", mode=MODE_FORCED)
    plug = _app(name="plug", entity_on=True)   # on/off appliance, no setpoint
    states = {"plug": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1))}
    res = _lost([off, plug], states)
    assert res.active == ["plug"] and res.fixed_amps_commands == []
    got = {d.uid: (d.on, d.reason) for d in res.decisions}
    assert got == {"off": (False, "measurement_lost"), "plug": (True, "measurement_lost")}
    assert states["off"].is_on is False


def test_measurement_lost_still_releases_a_disconnected_appliance():
    app = _app(connected=False, entity_on=True)
    states = {"a": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1))}
    res = _lost([app], states)
    assert res.active == []
    assert (_one(res).on, _one(res).reason) == (False, "not_connected")
    assert states["a"].is_on is False


def test_after_the_measurement_returns_the_setpoint_ramps_up_gradually():
    app = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=14.0,
               entity_on=True, measured_amps=13.8)
    states = {"a": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1),
                                  last_fixed_amps=14.0)}
    _lost([app], states)
    back = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6.0,
                entity_on=True, measured_amps=6.0)
    # Straight after: the post-cut hold keeps it at the minimum.
    res = optimize([back], states, excess_amps=6.0, peak_amps=30.0, energy=_energy(),
                   now=T0 + timedelta(seconds=10))
    assert res.active == ["a"] and res.fixed_amps_commands == []
    # After the hold: up by one bounded step, not back to 14 A.
    res = optimize([back], states, excess_amps=6.0, peak_amps=30.0, energy=_energy(),
                   now=T0 + timedelta(seconds=PEAK_CUT_HOLD_SECONDS + 10))
    assert [c.value for c in res.fixed_amps_commands] == [6.0 + FIXED_AMPS_MAX_STEP_UP]


# ---- fixed-current (on/off) appliance ----------------------------------------
# What the shell builds for an appliance with a fixed current and no setpoint
# entity: min_amps == max_amps, has_fixed_amps False.

def _plug(**kw):
    base = dict(name="plug", min_amps=9.0, max_amps=9.0, has_fixed_amps=False,
                mode=MODE_FULL_SOLAR, has_power_sensor=True)
    base.update(kw)
    return _app(**base)


def test_fixed_current_appliance_starts_only_when_its_whole_current_fits():
    # 9.2 A of surplus: under 9 A + the 0.5 A start margin.
    d = _one(_run(_plug(), excess=9.2))
    assert (d.on, d.reason) == (False, "no_surplus")
    res = _run(_plug(), excess=9.6)
    d = _one(res)
    assert (d.on, d.reason, d.draw, d.setpoint) == (True, "solar", 9.0, None)
    # Nothing to write: there is no setpoint.
    assert res.fixed_amps_commands == []


def test_fixed_current_appliance_is_never_throttled_only_shed():
    # Running at 9 A on grid power, base load leaves 5 A under the limit, in
    # the last guard period of the quarter: no throttle step, the shed
    # debounce runs and then it is switched off.
    states = {"plug": ApplianceState(is_on=True, last_change=T_LATE - timedelta(hours=1))}
    plug = _plug(mode=MODE_FORCED, entity_on=True, measured_amps=9.0)
    seen = []
    for i in range(PEAK_GATE_SHED_CYCLES):
        res = _run(plug, states, excess=-10.0, peak=15.0,
                   now=T_LATE + timedelta(seconds=10 * i))
        assert res.fixed_amps_commands == []
        seen.append(_one(res).reason)
    assert "peak_throttle" not in seen
    assert seen[-1] == "peak_shed"
    assert states["plug"].is_on is False


def test_fixed_current_appliance_is_blocked_when_the_peak_has_no_room():
    d = _one(_run(_plug(mode=MODE_FORCED), excess=-10.0, peak=15.0))
    assert (d.on, d.reason) == (False, "peak_blocked")
    # With room for the whole 9 A it starts.
    d = _one(_run(_plug(mode=MODE_FORCED), excess=-5.0, peak=15.0))
    assert (d.on, d.reason) == (True, "forced")


def test_fixed_current_appliance_critical_shed_switches_it_off():
    res = critical_shed([_plug(entity_on=True)], {}, T0)
    assert res.kept == [] and res.fixed_amps_commands == []
    assert (_one(res).on, _one(res).reason) == (False, "critical_off")


def test_idle_plug_is_not_reported_as_over_the_high_limit():
    # A plug that is on and draws nothing, beside a house load that leaves
    # less than its minimum under the High limit this moment while the
    # quarter has room. Nothing is over a limit: the reason stays "forced"
    # while the house load swings around the limit.
    states = {"plug": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1))}
    plug = _plug(mode=MODE_FORCED, entity_on=True, measured_amps=0.0,
                 has_power_sensor=True)
    log, seen = DecisionLog(), []
    for i, excess in enumerate([-8.0, -12.0, -8.0, -12.0]):
        now = T0 + timedelta(seconds=300 + 10 * i)
        res = optimize([plug], states, excess_amps=excess, peak_amps=15.0,
                       energy=_energy(), now=now, proj_amps=30.0)
        log.record(res.decisions, {}, now)
        seen.append(_one(res).reason)
        assert res.peak_limited == []
    assert seen == ["forced"] * 4
    assert len(log.entries) == 1


def test_drawing_plug_over_the_high_limit_is_still_reported():
    states = {"plug": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1))}
    plug = _plug(mode=MODE_FORCED, entity_on=True, measured_amps=9.0,
                 has_power_sensor=True)
    res = optimize([plug], states, excess_amps=-12.0, peak_amps=15.0,
                   energy=_energy(), now=T0 + timedelta(seconds=300), proj_amps=30.0)
    assert _one(res).reason == "peak_keep"


# ---- the car in the decision log ---------------------------------------------

def test_log_carries_the_car_and_logs_a_swap():
    log = DecisionLog()
    log.record([_d("forced")], {}, T0, cars={"a": "Megane"})
    assert log.current["a"]["car"] == "Megane"
    # The same car: nothing new. Another car under the same reason: an entry,
    # and the reason's "since" stands.
    log.record([_d("forced")], {}, T0 + timedelta(seconds=10), cars={"a": "Megane"})
    current = log.record([_d("forced")], {}, T0 + timedelta(seconds=20), cars={"a": "X1"})
    assert [e["car"] for e in log.entries] == ["Megane", "X1"]
    assert current["a"]["since"] == T0


def test_log_without_cars_is_unchanged():
    log = DecisionLog()
    log.record([_d("solar")], {}, T0)
    log.record([_d("solar")], {}, T0 + timedelta(seconds=10))
    assert len(log.entries) == 1 and log.current["a"]["car"] is None
