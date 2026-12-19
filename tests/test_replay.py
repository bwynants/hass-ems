"""Replay tests: recorded cycles must decide today what they decided then.

Every ``tests/scenarios/*.jsonl`` is a run of cycle records (see
``ems_core.replay``), cut from a real recording or generated. A failure names
the scenario, the line and the appliance whose decision changed. If the
change is intended, run ``python tests/scenario_tool.py refresh`` and commit
the updated scenario with the code.
"""
import importlib.util
import json
import pathlib
from datetime import datetime, timedelta, timezone

import pytest

from ems_core import replay
from ems_core.models import ApplianceInput, ApplianceState, EnergyInput
from ems_core.optimizer import optimize, critical_shed, record_excess
from ems_core.const import MODE_FORCED, MODE_PARTIAL_SOLAR

_HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("scenario_tool", _HERE / "scenario_tool.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

T0 = datetime(2026, 7, 1, 8, 5, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("path", tool.scenario_paths(), ids=lambda p: p.stem)
def test_scenario_replays_as_recorded(path):
    problems = tool.check(path)
    assert not problems, "\n".join(problems[:20])


def test_there_is_at_least_one_scenario():
    assert tool.scenario_paths()


def _app(**kw):
    base = dict(
        uid="a", name="A", priority=1, min_amps=6, max_amps=16, mode=MODE_FORCED,
        has_fixed_amps=True, fixed_amps_value=10.0, fixed_amps_hold_seconds=120,
        partial_min_excess_amps=4.0, hysteresis_seconds=120,
        averaging_window_seconds=180, connected=True, entity_on=True,
        measured_amps=9.8, has_power_sensor=True, soc=41.0, force_charge_below_soc=50.0,
    )
    base.update(kw)
    return ApplianceInput(**base)


def _energy():
    return EnergyInput(grid_w=2500.0, solar_w=300.0, house_load_w=0.0, voltage=230,
                       off_peak=True, cost_peak=0.4, cost_offpeak=0.2,
                       gain_peak=0.1, gain_offpeak=0.1)


def _states():
    state = ApplianceState(
        is_on=True, last_change=T0 - timedelta(minutes=20), last_fixed_amps=10.0,
        last_fixed_amps_change=T0 - timedelta(seconds=45),
        peak_cut_at=T0 - timedelta(seconds=45), peak_gate_low_cycles=1,
    )
    state.excess_history.extend(float(i % 7) - 3 for i in range(200))
    return {"a": state}


def test_a_record_survives_json_and_replays_to_the_same_decision():
    apps, states = [_app(), _app(uid="b", name="B", priority=2, mode=MODE_PARTIAL_SOLAR,
                                 has_fixed_amps=False, fixed_amps_value=None,
                                 entity_on=False, measured_amps=0.0)], _states()
    args = dict(hold_ramp=False, proj_amps=14.0)
    record_excess(apps, states, -1.5)
    snapshot = replay.snapshot_optimize(apps, states, -1.5, 19.5, _energy(), T0, **args)
    result = optimize(apps, states, -1.5, 19.5, _energy(), T0, **args)
    record = json.loads(json.dumps(replay.with_result(snapshot, result)))
    assert replay.replay(record) == record["result"]
    assert replay.diff(record["result"], replay.replay(record)) == []


def test_the_snapshot_is_taken_before_the_call_mutates_the_state():
    apps, states = [_app()], _states()
    snapshot = replay.snapshot_optimize(apps, states, -30.0, 10.0, _energy(), T0)
    before = json.dumps(snapshot)
    optimize(apps, states, -30.0, 10.0, _energy(), T0)
    assert json.dumps(snapshot) == before


def test_restore_brings_back_datetimes_and_only_the_history_that_matters():
    apps, states = [_app()], _states()
    record = json.loads(json.dumps(
        replay.snapshot_optimize(apps, states, 0.0, 19.5, _energy(), T0)
    ))
    restored_apps, restored = replay.restore(record)
    assert restored_apps[0] == apps[0]
    state = restored["a"]
    assert state.last_change == T0 - timedelta(minutes=20)
    assert state.peak_cut_at == T0 - timedelta(seconds=45)
    # 180 s window at 10 s per sample: the last 18 samples, in order.
    assert list(state.excess_history) == list(states["a"].excess_history)[-18:]


def test_critical_cycles_replay_too():
    apps, states = [_app(fixed_amps_value=12.0)], _states()
    snapshot = replay.snapshot_critical(apps, states, T0)
    record = json.loads(json.dumps(
        replay.with_result(snapshot, critical_shed(apps, states, T0))
    ))
    assert record["result"]["decisions"]["a"]["reason"] == "critical_throttle"
    assert replay.replay(record) == record["result"]


def test_old_records_tolerate_added_and_removed_fields():
    apps, states = [_app()], _states()
    record = json.loads(json.dumps(
        replay.snapshot_optimize(apps, states, 0.0, 19.5, _energy(), T0)
    ))
    entry = record["appliances"][0]
    entry["input"]["a_field_from_the_future"] = 1
    entry["state"]["another_one"] = {"__dt__": T0.isoformat()}
    del entry["input"]["soc"]                 # has a default
    del entry["state"]["peak_gate_low_cycles"]
    restored_apps, restored = replay.restore(record)
    assert restored_apps[0].soc is None
    assert restored["a"].peak_gate_low_cycles == 0
    replay.replay(record)


def test_diff_names_the_appliance_and_what_changed():
    expected = {"active": ["a"], "commands": [["a", 10.0]],
                "decisions": {"a": {"on": True, "reason": "forced", "setpoint": 10.0}}}
    actual = {"active": [], "commands": [],
              "decisions": {"a": {"on": False, "reason": "peak_shed", "setpoint": None}}}
    lines = replay.diff(expected, actual, {"a": "Car"})
    assert len(lines) == 3
    assert any(line.startswith("Car: recorded") and "peak_shed" in line for line in lines)


def test_the_synthetic_scenario_is_what_the_generator_produces():
    # Guards the seed scenario against hand edits and a stale generator.
    path = tool.SCENARIOS / "synthetic_base_load_step.jsonl"
    recorded = tool.read(path)
    assert len(recorded) == 90
    reasons = {r["result"]["decisions"]["car"]["reason"] for r in recorded}
    # The step is answered by the peak logic, and the car survives the quarter.
    assert "peak_limited" in reasons
    assert recorded[-1]["result"]["active"] == ["car"]


# ---- the home battery ------------------------------------------------------

from ems_core import battery  # noqa: E402


def _battery_call():
    batt = battery.BatteryInput(
        uid="b", name="Battery", mode=MODE_PARTIAL_SOLAR, priority=50, soc=45.0,
        charge_w=0.0, discharge_w=600.0, max_charge_w=3000.0, max_discharge_w=800.0,
        reserve_soc=40.0, floor_soc=5.0, offpeak_floor_soc=100.0,
    )
    state = battery.BatteryState(
        power_w=-600.0, written_at=T0 - timedelta(seconds=40), last_sign=-1,
        active_at=T0 - timedelta(seconds=10), quarter=1996775, discharged_ws=12000.0,
    )
    state.deficits.extend([900.0, 950.0, 1000.0])
    state.surpluses.extend([-900.0, -950.0])
    state.surplus_at = T0 - timedelta(seconds=10)
    battery.readings(batt, state, T0)
    ctx = battery.BatteryContext(
        surplus_w=-1000.0, feedable_w=0.0, ceiling_w=3600.0, off_peak=False,
        dual_tariff=True, peak_need_w=0.0, cost_now=0.35, cost_best=0.35, gain_now=0.1,
    )
    return batt, state, ctx


def test_a_battery_call_survives_json_and_replays_to_the_same_decision():
    batt, state, ctx = _battery_call()
    snapshot = replay.snapshot_battery(batt, state, ctx, T0, meter_w=400.0)
    decision = battery.decide(batt, state, ctx, T0)
    apps, states = [_app()], _states()
    record = replay.with_result(
        replay.snapshot_optimize(apps, states, 0.0, 19.5, _energy(), T0),
        optimize(apps, states, 0.0, 19.5, _energy(), T0),
    )
    record = json.loads(json.dumps(replay.with_battery(record, snapshot, decision)))
    assert record["battery"]["meter_w"] == 400.0
    assert record["battery"]["result"]["reason"] == decision.reason
    assert replay.replay_battery(record) == record["battery"]["result"]
    assert replay.diff_battery(record["battery"]["result"], replay.replay_battery(record)) == []


def test_the_battery_snapshot_is_taken_before_the_call_mutates_the_state():
    batt, state, ctx = _battery_call()
    snapshot = replay.snapshot_battery(batt, state, ctx, T0)
    before = json.dumps(snapshot)
    battery.decide(batt, state, ctx, T0)
    assert json.dumps(snapshot) == before


def test_the_battery_state_comes_back_with_its_times_and_history():
    batt, state, ctx = _battery_call()
    record = json.loads(json.dumps(
        {"battery": replay.snapshot_battery(batt, state, ctx, T0)}
    ))
    restored_batt, restored, restored_ctx, now = replay.restore_battery(record)
    assert restored_batt == batt
    assert restored_ctx == ctx
    assert now == T0
    assert restored.written_at == state.written_at
    assert list(restored.deficits) == list(state.deficits)
    assert restored.deficits.maxlen == battery.DEFICIT_CYCLES
    assert list(restored.surpluses) == list(state.surpluses)
    assert restored.surpluses.maxlen == battery.SURPLUS_CYCLES
    assert restored.surplus_at == state.surplus_at


def test_a_record_without_a_battery_replays_none_for_it():
    apps, states = [_app()], _states()
    record = replay.snapshot_optimize(apps, states, 0.0, 19.5, _energy(), T0)
    assert replay.replay_battery(record) is None
    assert replay.with_battery(record, None, None) is record


def test_diff_names_a_changed_battery_decision():
    lines = replay.diff_battery(
        {"reason": "peak", "power_w": -800.0}, {"reason": "idle", "power_w": 0.0}
    )
    assert len(lines) == 1 and "battery" in lines[0] and "peak" in lines[0]
