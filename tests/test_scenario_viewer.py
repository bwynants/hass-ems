"""The scenario viewer's replay (tools/scenario_viewer/sim.py) keeps working."""
import importlib.util
import pathlib
import sys

import pytest

_SIM = pathlib.Path(__file__).resolve().parents[1] / "tools" / "scenario_viewer" / "sim.py"
_spec = importlib.util.spec_from_file_location("scenario_viewer_sim", _SIM)
sim = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = sim  # dataclasses look the module up
_spec.loader.exec_module(sim)

COOKING = "hogeheide_cooking_load_charger_shed"


@pytest.mark.parametrize("name", sim.scenario_names())
def test_every_scenario_replays_with_and_without_a_battery(name):
    r = sim.replay_scenario(name, sim.BatteryOptions(soc=50.0))
    assert len(r["without"]["series"]) == len(r["with"]["series"]) == r["cycles"]
    for q in r["with"]["quarters"]:
        assert q["discharged_kwh"] >= 0.0


def test_without_a_battery_the_grid_is_the_recording():
    records = sim.load(COOKING)
    r = sim.replay_scenario(COOKING, None)
    for record, point in zip(records, r["without"]["series"]):
        if record["kind"] == "optimize":
            assert point["meter_w"] == round(record["energy"]["grid_w"], 1)


def test_the_meter_quarter_offset_comes_from_the_site():
    r = sim.replay_scenario(COOKING, None)
    assert r["offset_source"] == "site"
    assert 14.0 <= r["offset"] <= 18.0


def _evening(opts):
    r = sim.replay_scenario(COOKING, opts, hold_after_critical=True)
    run = r["with"] if opts else r["without"]
    # The quarter the cooking fell in: the meter's 17:45:15 UTC.
    return next(q for q in run["quarters"] if q["start"].startswith("2026-12-12T17:45"))


def test_the_cooking_evening_matches_the_battery_tests():
    # As in test_battery.py: no battery sets a new peak, 3.5 kW holds the
    # High limit (3.7 kW), 800 W does not.
    assert _evening(None)["avg_kw"] > 5.0
    held = _evening(sim.BatteryOptions(max_charge_w=3500.0, max_discharge_w=3500.0))
    assert held["avg_kw"] <= held["high_kw"] + 0.03
    assert _evening(sim.BatteryOptions(max_charge_w=800.0, max_discharge_w=800.0))["avg_kw"] > 4.5


def test_high_and_critical_follow_what_ems_did_that_evening():
    # Recorded: Critical 17:53:06-17:54:16 UTC, and a `high` announcement.
    # Worked out again on the recorded meter, within a cycle of that.
    series = sim.replay_scenario(COOKING, None)["without"]["series"]
    critical = [p["t"][11:19] for p in series if p["demand"]["level"] == "critical"]
    assert critical[0] <= "17:53:16" and critical[-1] >= "17:54:16"
    alerts = [a for p in series for a in p["demand"]["alerts"]]
    assert alerts == ["high"]


def test_a_battery_that_holds_the_quarter_is_not_announced():
    r = sim.replay_scenario(COOKING, sim.BatteryOptions(), hold_after_critical=True)
    assert not [a for p in r["with"]["series"] for a in p["demand"]["alerts"]]
    # Without it, nobody switching off ends in a Critical announcement.
    assert "critical" in [a for p in r["without"]["series"] for a in p["demand"]["alerts"]]


def test_a_battery_too_small_for_the_peak_does_not_silence_the_warning():
    # 800 W discharges for the peak all quarter and the quarter still ends
    # over 5 kW: Critical is announced as without a battery.
    r = sim.replay_scenario(
        COOKING, sim.BatteryOptions(max_charge_w=800.0, max_discharge_w=800.0),
        hold_after_critical=True,
    )
    assert "critical" in [a for p in r["with"]["series"] for a in p["demand"]["alerts"]]


def test_never_discharging_in_the_cheap_period_keeps_the_battery_for_the_peak():
    # The cooking evening was a Saturday: cheap all day. Full and in
    # `full_solar`, the battery covers the house; with "never" it only
    # gives for the peak.
    def reasons(offpeak):
        opts = sim.BatteryOptions(soc=100.0, mode="full_solar", offpeak_discharge=offpeak)
        series = sim.replay_scenario(COOKING, opts)["with"]["series"]
        return {p["battery_reason"] for p in series if p["battery_w"] < 0}
    assert "discharging" in reasons("always")
    assert reasons("never") == {"peak"}


def test_a_recorded_battery_is_shown_as_it_was(monkeypatch):
    # A recording with a real battery: 500 W off the meter in every cycle.
    name = "hogeheide_night_charge_steady_quarter"
    plain = sim.load(name)

    def with_battery(_name):
        out = []
        for record in plain:
            record = dict(record)
            record["battery"] = {
                "now": record["now"], "meter_w": record["energy"]["grid_w"] - 500.0,
                "input": {"soc": 60.0, "charge_w": 0.0, "discharge_w": 500.0},
                "result": {"reason": "discharging"},
            }
            out.append(record)
        return out

    monkeypatch.setattr(sim, "load", with_battery)
    r = sim.replay_scenario(name, None)
    point = r["without"]["series"][0]
    assert point["recorded"]["battery_w"] == -500.0
    assert point["recorded"]["reason"] == "discharging"
    # The meter's quarter: what the recording drew, less the 500 W.
    q = next(q for q in r["without"]["quarters"] if q["complete"])
    assert q["real_avg_kw"] == pytest.approx(q["avg_kw"] - 0.5, abs=0.01)


ACROSS = "hogeheide_battery_waits_then_covers_quarter"


def _across(opts):
    r = sim.replay_scenario(ACROSS, opts)
    run = r["with"] if opts else r["without"]
    return next(q for q in run["quarters"] if q["start"].startswith("2026-12-23T22:30"))


def test_without_the_battery_only_critical_is_announced_when_the_draw_no_longer_fits():
    # 23 December, 23:30 local: the house at 3.6 kW put the estimate over
    # High from minute 6, but that draw still ended the quarter under the
    # month peak; the jump to 4.2 kW at 22:42:10 UTC did not.
    series = sim.replay_scenario(ACROSS, None)["without"]["series"]
    announced = [(p["t"][11:19], p["demand"]["alerts"]) for p in series if p["demand"]["alerts"]]
    assert announced == [("22:42:10", ["critical"])]
    assert _across(None)["avg_kw"] > 3.66


def test_a_battery_that_waits_for_the_peak_holds_back_the_warnings():
    # The real battery waited from 22:31:50 UTC and discharged from 22:42:40:
    # EMS raised no High or Critical, and the quarter ended under High.
    q = _across(sim.BatteryOptions(max_charge_w=3500.0, max_discharge_w=3500.0,
                                   offpeak_discharge="off"))
    assert q["level"] is None and q["alerts"] == []
    assert q["avg_kw"] <= q["high_kw"] + 0.005


def test_a_cycle_past_the_quarter_end_counts_in_the_next_quarter():
    # The meter's quarter ends 4.3 s after the 22:45:10 cycle: its other
    # 5.7 s belong to the quarter after, not this one.
    r = sim.replay_scenario(ACROSS, None)["without"]
    last = next(p for p in r["series"] if p["t"][11:19] == "22:45:10")
    q = next(q for q in r["quarters"] if q["start"].startswith("2026-12-23T22:30"))
    in_quarter = 900 - last["quarter_done"]
    assert q["avg_kw"] == pytest.approx(
        last["avg_start_kw"] + last["meter_w"] / 1000.0 * in_quarter / 900, abs=0.002
    )


def test_the_whole_quarter_replays_as_the_meter_read_it():
    # The same quarter cut from its boundary: complete, and the real meter
    # (with the real battery) where the replayed battery ends it.
    r = sim.replay_scenario("hogeheide_battery_waits_then_covers_quarter",
                            sim.BatteryOptions(offpeak_discharge="off"))
    for run in (r["without"], r["with"]):
        first = run["quarters"][0]
        # Its last seconds only, but EMS's own figure for it is taken over.
        assert first["real_avg_kw"] == first["avg_kw"]
    q = next(q for q in r["with"]["quarters"] if q["start"].startswith("2026-12-23T22:30"))
    assert q["complete"] and q["level"] is None
    assert q["real_avg_kw"] == pytest.approx(3.365, abs=0.01)
    assert q["avg_kw"] == pytest.approx(q["real_avg_kw"], abs=0.01)
