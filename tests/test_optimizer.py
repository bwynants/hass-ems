"""Tests for ems_core.optimizer — allocation, throttling, hysteresis, shed."""
import logging
from datetime import datetime, timedelta

from ems_core.optimizer import (
    optimize, critical_shed, record_excess, force_charge_active, effective_mode,
    not_consuming,
)
import pytest
from ems_core.const import (
    NOT_CONSUMING_GRACE_SECONDS, SOC_FULL_PERCENT, PEAK_GATE_SHED_CYCLES,
    PEAK_CUT_HOLD_SECONDS, FIXED_AMPS_MAX_STEP_UP, PEAK_SHED_GUARD_SECONDS,
    PEAK_CUT_SETTLE_SECONDS, SETPOINT_GAP_MAX_AMPS, SETPOINT_HOLD_BACK_SECONDS,
    DEMAND_QUARTER_SECONDS,
)
from ems_core.models import (
    ApplianceInput, ApplianceState, EnergyInput, SetFixedAmps, OptimizeResult,
)
from ems_core.optimizer import quarter_id
from ems_core.const import (
    MODE_FORCED, MODE_PARTIAL_SOLAR, MODE_FULL_SOLAR, MODE_OFF_PEAK, MODE_UNMANAGED,
    RESERVE_MARGIN_AMPS,
)

T0 = datetime(2026, 7, 1, 8, 0, 0)
# The last guard period of the quarter: shedding cannot wait any longer
# there (PEAK_SHED_GUARD_SECONDS), so the gate sheds on the debounce alone.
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
        grid_w=None, solar_w=0.0, voltage=230, off_peak=False,
        cost_peak=0.40, cost_offpeak=0.20, gain_peak=0.10, gain_offpeak=0.10,
    )
    base.update(kw)
    return EnergyInput(**base)


def test_forced_additive_budget_uses_solar_on_top_of_grid():
    # forced appliance, solar surplus 4A + peak headroom 16A => can scale high.
    app = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6, max_amps=16)
    states = {}
    res = optimize([app], states, excess_amps=4.0, peak_amps=16.0,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    # forced_budget = remaining(4) + peak(16) = 20 -> scaled clamps to max 16 ->
    # first fixed_amps write rounds 16 to 16.
    assert res.fixed_amps_commands[0].value == 16.0


def test_solar_funded_draw_not_capped_by_peak_headroom():
    # partial_solar with a big surplus and a tiny peak headroom: the demand
    # ceiling is a GRID-import allowance, so surplus-funded draw must scale past
    # it (the meter reads export — nothing is being imported to limit).
    app = _app(mode=MODE_PARTIAL_SOLAR, has_fixed_amps=True, fixed_amps_value=6,
               min_amps=6, max_amps=32, partial_min_excess_amps=0)
    states = {}
    res = optimize([app], states, excess_amps=16.0, peak_amps=8.0,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    # scaled = 16 (surplus, under max 32) -> well above the 8 A headroom; first
    # write quantises down-with-margin (0.5 A step, 0.25 A deadband) to 15.5.
    assert res.fixed_amps_commands[0].value == 15.5


def test_solar_mode_runs_when_grid_headroom_below_min():
    # Headroom 3 A < min 6 A, but 16 A of surplus covers the appliance outright.
    # Pre-fix this was switched off on the headroom alone.
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, partial_min_excess_amps=0)
    states = {}
    res = optimize([app], states, excess_amps=16.0, peak_amps=3.0,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]


def test_peak_headroom_sheds_when_below_min():
    # No surplus, so the whole draw would come off the grid: headroom 3 A <
    # min 6 A => the appliance cannot run.
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, partial_min_excess_amps=0)
    states = {}
    res = optimize([app], states, excess_amps=0.0, peak_amps=3.0,
                   energy=_energy(), now=T0)
    assert res.active == []


def test_min_amps_floor_grid_topup_bounded_by_headroom():
    # Surplus (0.2 A) below min_amps: `scaled_amps` floors the setpoint at min,
    # so the appliance really does import the 5.8 A difference. The gate bounds
    # exactly that top-up — solar 0.2 + headroom 5.9 = 6.1 >= min 6, so it runs.
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, partial_min_excess_amps=0)
    res = optimize([app], {}, excess_amps=0.2, peak_amps=5.9,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    # Same surplus, less headroom: 0.2 + 5.0 = 5.2 < 6 -> the grid can't fund
    # the floor, so it stays off.
    res = optimize([app], {}, excess_amps=0.2, peak_amps=5.0,
                   energy=_energy(), now=T0)
    assert res.active == []


def test_priority_order_high_priority_claims_headroom_first():
    # No solar (excess 0) so the winner consumes GRID headroom; headroom only
    # covers one appliance at min (6A) — the lower priority number wins.
    a1 = _app(name="hi", priority=1, min_amps=6, mode=MODE_PARTIAL_SOLAR, partial_min_excess_amps=0)
    a2 = _app(name="lo", priority=50, min_amps=6, mode=MODE_PARTIAL_SOLAR, partial_min_excess_amps=0)
    states = {}
    res = optimize([a2, a1], states, excess_amps=0.0, peak_amps=6.0,
                   energy=_energy(), now=T0)
    assert res.active == ["hi"]


def test_full_solar_off_when_not_covered():
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, partial_min_excess_amps=0)
    states = {}
    res = optimize([app], states, excess_amps=3.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == []


def test_full_solar_on_when_covered():
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6)
    states = {}
    res = optimize([app], states, excess_amps=8.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]


def test_full_solar_off_on_transient_spike(caplog):
    # Current budget covers (10 >= 6) but the sustained average does not (2 < 6)
    # -> full_solar must NOT commit (would import once the spike passes).
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, averaging_window_seconds=180)
    st = ApplianceState()
    st.excess_history.extend([2.0, 2.0, 2.0])
    states = {"a": st}
    with caplog.at_level(logging.INFO, logger="ems_core.optimizer"):
        res = optimize([app], states, excess_amps=10.0, peak_amps=None,
                       energy=_energy(), now=T0)
    assert res.active == []

    def spike_infos():
        return [
            r for r in caplog.records
            if r.levelno == logging.INFO and "transient spike" in r.getMessage()
        ]

    # The transient-spike reason is surfaced at INFO once, on entry...
    assert len(spike_infos()) == 1
    # ...and repeats of the same condition don't log INFO again (edge-triggered).
    with caplog.at_level(logging.INFO, logger="ems_core.optimizer"):
        res2 = optimize([app], states, excess_amps=10.0, peak_amps=None,
                        energy=_energy(),
                        now=T0 + timedelta(seconds=10))
    assert res2.active == []
    assert len(spike_infos()) == 1


def test_full_solar_on_when_sustained_and_current():
    # Both the sustained average and the current budget cover -> runs.
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, averaging_window_seconds=180)
    st = ApplianceState()
    st.excess_history.extend([8.0, 8.0, 8.0])
    states = {"a": st}
    res = optimize([app], states, excess_amps=8.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]


def test_full_solar_running_survives_short_drop_on_average():
    # A long-running full_solar appliance (hysteresis window already expired)
    # rides through a single-cycle solar drop because the sustained average
    # still covers it — the instantaneous budget alone would drop it too soon.
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, hysteresis_seconds=120,
               averaging_window_seconds=180)
    st = ApplianceState()
    st.is_on = True
    st.last_change = T0 - timedelta(seconds=3600)  # running for an hour
    st.excess_history.extend([10.0] * 18)          # healthy sustained solar
    states = {"a": st}
    # One cycle at 0 A: avg = (17*10 + 0)/18 ~= 9.4 A >= 6 -> stays on.
    res = optimize([app], states, excess_amps=0.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]


def test_full_solar_running_turns_off_when_average_falls():
    # The asymmetric hold is not a latch: a *sustained* drop that pulls the
    # rolling average below min still turns a running appliance off (past the
    # hysteresis window).
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, hysteresis_seconds=120,
               averaging_window_seconds=180)
    st = ApplianceState()
    st.is_on = True
    st.last_change = T0 - timedelta(seconds=3600)
    st.excess_history.extend([2.0] * 18)  # average well below min
    states = {"a": st}
    res = optimize([app], states, excess_amps=2.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == []


def test_full_solar_start_still_requires_current_and_average():
    # Starting (currently off) is unchanged: the sustained average alone is not
    # enough — the current budget must cover too, or a spike would commit it.
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, averaging_window_seconds=180)
    st = ApplianceState()
    st.is_on = False
    st.excess_history.extend([10.0] * 18)  # avg healthy...
    states = {"a": st}
    # ...but the current budget is below min -> must NOT start.
    res = optimize([app], states, excess_amps=3.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == []


def test_off_peak_runs_free_during_off_peak_hours():
    # Baseline unchanged: off_peak mode runs freely in the off-peak window even
    # while importing (excess negative).
    app = _app(mode=MODE_OFF_PEAK, min_amps=6)
    states = {}
    res = optimize([app], states, excess_amps=-10.0, peak_amps=None,
                   energy=_energy(off_peak=True), now=T0)
    assert res.active == ["a"]


def test_off_peak_gated_by_breakeven_when_peak_dearer():
    # Peak hours, peak dearer than off-peak (default 0.40 > 0.20), importing ->
    # the solar breakeven gate keeps it OFF.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6)
    states = {}
    res = optimize([app], states, excess_amps=-10.0, peak_amps=None,
                   energy=_energy(off_peak=False), now=T0)
    assert res.active == []


def test_off_peak_breakeven_uses_peak_period_export_gain():
    # Peak hours: the solar the appliance would self-consume is otherwise
    # exported at the PEAK export price, so only gain_peak enters the gate.
    # 6 A min + 0.5 A start margin = 6.5 A; breakeven = 6.5*(0.40-0.20)/(0.40-0.10)
    # = 4.33 A. An off-peak export price near the peak import price would
    # saturate the gate to +inf if it were (wrongly) used — it must not be.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6)
    res = optimize([app], {}, excess_amps=5.0, peak_amps=None,
                   energy=_energy(off_peak=False, gain_peak=0.10, gain_offpeak=0.39), now=T0)
    assert res.active == ["a"]
    # Conversely a dear peak export price gates it even though gain_offpeak is low.
    res = optimize([app], {}, excess_amps=5.0, peak_amps=None,
                   energy=_energy(off_peak=False, gain_peak=0.39, gain_offpeak=0.10), now=T0)
    assert res.active == []


def test_off_peak_waits_while_exporting_beats_the_off_peak_price():
    # Peak hours with plenty of sun: sold at 0.25 now and bought back at 0.20
    # tonight, so not even a full solar run is worth it.
    def run(gain, mode=MODE_OFF_PEAK, is_on=False):
        st = ApplianceState()
        st.is_on = is_on
        st.last_change = T0 - timedelta(seconds=3600)
        st.excess_history.extend([12.0] * 18)
        app = _app(mode=mode, min_amps=6, entity_on=is_on)
        return optimize([app], {"a": st}, excess_amps=12.0, peak_amps=None,
                        energy=_energy(off_peak=False, gain_peak=gain), now=T0).active

    assert run(0.25) == []
    assert run(0.25, is_on=True) == []      # one that runs is stopped
    assert run(0.20) == ["a"]               # no difference: use the sun
    assert run(0.10) == ["a"]
    assert run(0.25, mode=MODE_PARTIAL_SOLAR) == ["a"]  # a solar mode ignores prices


def test_energy_input_gain_now_follows_tariff_period():
    e = _energy(off_peak=False, gain_peak=0.06, gain_offpeak=0.04)
    assert e.gain_now == 0.06
    e = _energy(off_peak=True, gain_peak=0.06, gain_offpeak=0.04)
    assert e.gain_now == 0.04


def test_off_peak_runs_free_when_peak_cheaper_than_off_peak():
    # Dynamic tariff inversion: during PEAK hours but peak price BELOW off-peak
    # price -> peak is the cheap period, so run freely even while importing
    # (this is the case the old breakeven-only gate would drop under heavy import).
    app = _app(mode=MODE_OFF_PEAK, min_amps=6)
    states = {}
    res = optimize([app], states, excess_amps=-10.0, peak_amps=None,
                   energy=_energy(off_peak=False, cost_peak=0.15, cost_offpeak=0.20),
                   now=T0)
    assert res.active == ["a"]


def test_off_peak_free_run_still_respects_peak_headroom():
    # Running "freely" is only about eligibility — the quarter-hour demand cap
    # still sheds it when headroom is below min.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6)
    states = {}
    res = optimize([app], states, excess_amps=0.0, peak_amps=3.0,
                   energy=_energy(off_peak=False, cost_peak=0.15, cost_offpeak=0.20),
                   now=T0)
    assert res.active == []


def test_importing_above_ceiling_blocks_start_in_solar_mode():
    # 2026-10-18 09:31: Saturday (off-peak), hob on, house importing 3.9 kW
    # (-17 A) against a 3.6 kW High limit (15.65 A). off_peak "runs free" on
    # eligibility, but the gate must net the import out: -17 + 15.65 < 6 A min.
    # Pre-fix the import was clamped away and the charger started.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6, max_amps=20)
    states = {}
    res = optimize([app], states, excess_amps=-17.0, peak_amps=15.65,
                   energy=_energy(off_peak=True, solar_w=380.0), now=T0)
    assert res.active == []
    assert not states["a"].is_on


def test_importing_below_ceiling_still_allows_grid_topup():
    # Modest import (-2 A) with 15.65 A ceiling: -2 + 15.65 = 13.65 >= 6, so the
    # headroom funds the min_amps floor and an eligible (off-peak, run-free)
    # appliance runs at min rather than being blocked by the import alone.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6, max_amps=20,
               has_fixed_amps=True, fixed_amps_value=6.0)
    res = optimize([app], {}, excess_amps=-2.0, peak_amps=15.65,
                   energy=_energy(off_peak=True, solar_w=380.0), now=T0)
    assert res.active == ["a"]
    assert res.fixed_amps_commands[0].value == 6.0


def test_running_solar_mode_shed_after_debounce_when_import_exceeds_ceiling():
    # A running off_peak charger: its own 6 A is added back, so excess reads the
    # base-load import only (-17 A). Budget -17 + 15.65 < 6 -> throttled for
    # PEAK_GATE_SHED_CYCLES - 1 cycles, then shed on the last one.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6, max_amps=20, entity_on=True,
               measured_amps=6.0)
    st = ApplianceState()
    st.is_on = True
    st.last_change = T0 - timedelta(seconds=3600)
    states = {"a": st}
    for i in range(PEAK_GATE_SHED_CYCLES - 1):
        res = optimize([app], states, excess_amps=-17.0, peak_amps=15.65,
                       energy=_energy(off_peak=True, solar_w=380.0),
                       now=T0 + timedelta(seconds=10 * i))
        assert res.active == ["a"], f"cycle {i} should still be throttled, not shed"
    res = optimize([app], states, excess_amps=-17.0, peak_amps=15.65,
                   energy=_energy(off_peak=True, solar_w=380.0),
                   now=T0 + timedelta(seconds=10 * (PEAK_GATE_SHED_CYCLES - 1)))
    assert res.active == []
    assert not states["a"].is_on


def test_off_peak_night_scales_like_forced():
    # off_peak mode, off-peak hours, sundown (no solar): scales up on cheap grid
    # like forced (additive budget, up to max within the peak limit), not min.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=6.0)
    states = {}
    res = optimize([app], states, excess_amps=0.0, peak_amps=20.0,
                   energy=_energy(off_peak=True, solar_w=0.0), now=T0)
    assert res.active == ["a"]
    # forced_budget = 0 + 20 = 20 -> scaled to max 16.
    assert res.fixed_amps_commands[0].value == 16.0


def test_off_peak_day_does_not_grid_scale():
    # Off-peak but with solar (daytime): NOT sundown -> solar-following, so with
    # no surplus it runs at min, not scaled up on grid.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=6.0)
    states = {}
    res = optimize([app], states, excess_amps=0.0, peak_amps=20.0,
                   energy=_energy(off_peak=True, solar_w=3000.0), now=T0)
    assert res.active == ["a"]
    assert res.fixed_amps_commands[0].value == 6.0


def test_off_peak_peak_hours_no_grid_scale_even_at_sundown():
    # Sundown but PEAK hours (peak cheaper so it still runs): the forced-like
    # grid scaling is gated on off-peak hours -> runs at min, not scaled up.
    app = _app(mode=MODE_OFF_PEAK, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=6.0)
    states = {}
    res = optimize([app], states, excess_amps=0.0, peak_amps=20.0,
                   energy=_energy(off_peak=False, solar_w=0.0,
                                  cost_peak=0.15, cost_offpeak=0.20),
                   now=T0)
    assert res.active == ["a"]
    assert res.fixed_amps_commands[0].value == 6.0


def test_hold_ramp_prevents_setpoint_climb():
    # hold_ramp (grid frozen): a running appliance's setpoint must not climb,
    # even with a big budget — this is the guard against the surplus-add-back
    # runaway when the grid can't confirm the extra draw.
    def run(hold):
        app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16,
                   has_fixed_amps=True, fixed_amps_value=10.0, fixed_amps_hold_seconds=0)
        st = ApplianceState()
        st.is_on = True
        st.last_change = T0 - timedelta(seconds=3600)
        st.last_fixed_amps = 10.0
        st.last_fixed_amps_change = T0 - timedelta(seconds=3600)
        return optimize([app], {"a": st}, excess_amps=0.0, peak_amps=20.0,
                        energy=_energy(), now=T0, hold_ramp=hold)
    # Without the guard the big budget ramps the setpoint above 10 A.
    up = run(False)
    assert up.fixed_amps_commands and up.fixed_amps_commands[0].value > 10.0
    # With the guard it's clamped to the held 10 A — no command above it.
    held = run(True)
    assert all(c.value <= 10.0 for c in held.fixed_amps_commands)


@pytest.mark.parametrize("mode, energy", [
    (MODE_FORCED, {}), (MODE_OFF_PEAK, {"off_peak": True}), (MODE_PARTIAL_SOLAR, {}),
])
def test_without_a_grid_reading_nothing_is_started(mode, energy):
    # The surplus stands in as 0 and the full ceiling seems free.
    def decide(is_on, no_start):
        app = _app(mode=mode, has_fixed_amps=True, fixed_amps_value=6, entity_on=is_on,
                   measured_amps=6.0 if is_on else 0.0)
        state = ApplianceState(is_on=is_on, last_change=T0 - timedelta(hours=1))
        state.excess_history.extend([8.0] * 18)      # a healthy average from before
        res = optimize([app], {"a": state}, excess_amps=0.0, peak_amps=16.0,
                       energy=_energy(**energy), now=T0, hold_ramp=True, no_start=no_start)
        return res.active, res.decisions[0].reason, state.is_on
    assert decide(False, False)[0] == ["a"]
    assert decide(False, True) == ([], "measurement_lost", False)
    # One that runs is not touched.
    assert decide(True, True)[0] == ["a"]


def test_hold_ramp_still_allows_ramp_down():
    # The guard caps the top, not the bottom: a shrinking budget still throttles.
    app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=12.0, fixed_amps_hold_seconds=0)
    st = ApplianceState()
    st.is_on = True
    st.last_change = T0 - timedelta(seconds=3600)
    st.last_fixed_amps = 12.0
    st.last_fixed_amps_change = T0 - timedelta(seconds=3600)
    res = optimize([app], {"a": st}, excess_amps=0.0, peak_amps=8.0,
                   energy=_energy(), now=T0, hold_ramp=True)
    assert res.active == ["a"]
    assert res.fixed_amps_commands[0].value < 12.0


def test_setpoint_cleared_on_turn_off():
    # After a turn-off, re-activation must write a fresh setpoint immediately
    # instead of holding the stale high value through the hold window.
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=16.0,
               hysteresis_seconds=0, fixed_amps_hold_seconds=120)
    states = {}
    r1 = optimize([app], states, excess_amps=20.0, peak_amps=None,
                  energy=_energy(), now=T0)
    assert r1.fixed_amps_commands == [SetFixedAmps("a", 16.0)]
    # Surplus gone -> off; setpoint tracking must be cleared.
    r2 = optimize([app], states, excess_amps=0.0, peak_amps=None,
                  energy=_energy(), now=T0 + timedelta(seconds=10))
    assert r2.active == []
    assert states["a"].last_fixed_amps is None
    # Modest surplus re-activates within the old hold window: fresh write at 6,
    # not a silent hold at the stale 16.
    r3 = optimize([app], states, excess_amps=6.5, peak_amps=None,
                  energy=_energy(), now=T0 + timedelta(seconds=20))
    assert r3.active == ["a"]
    assert r3.fixed_amps_commands == [SetFixedAmps("a", 6.0)]


def test_on_off_hysteresis_holds_recent_state():
    # full_solar: a running appliance stays on while its rolling average covers
    # it, so here the excess drops straight to 0 and the average follows down —
    # the switch-off is gated only by the on/off hysteresis window.
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, hysteresis_seconds=120)
    # Cycle 1: turns on at T0
    states = {}
    optimize([app], states, excess_amps=10.0, peak_amps=None,
             energy=_energy(), now=T0)
    assert states["a"].is_on is True
    # Cycle 2: 30s later, condition now false, but within hysteresis -> stays on
    res = optimize([app], states, excess_amps=0.0, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=30))
    assert res.active == ["a"]
    # Cycle 3: 200s later, condition still false, past hysteresis -> turns off
    res2 = optimize([app], states, excess_amps=0.0, peak_amps=None,
                    energy=_energy(), now=T0 + timedelta(seconds=230))
    assert res2.active == []


def test_start_needs_min_amps_plus_on_off_margin():
    # On/off deadband: an OFF appliance starts only once min_amps + 0.5 A is
    # available (partial threshold out of reach, so only the min-amps gate decides).
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, partial_min_excess_amps=100_000)
    states = {}
    res = optimize([app], states, excess_amps=6.3, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == []
    res = optimize([app], states, excess_amps=6.5, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=10))
    assert res.active == ["a"]


def test_running_appliance_stays_on_down_to_min_amps():
    # ...but once ON it holds down to min_amps itself, even after the time
    # hysteresis window has expired — the 0.5 A gap is the hysteresis.
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, partial_min_excess_amps=100_000,
               hysteresis_seconds=0)
    states = {}
    optimize([app], states, excess_amps=8.0, peak_amps=None, energy=_energy(), now=T0)
    assert states["a"].is_on is True
    res = optimize([app], states, excess_amps=6.2, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=10))
    assert res.active == ["a"]
    res = optimize([app], states, excess_amps=5.9, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=20))
    assert res.active == []


def test_on_off_margin_is_independent_of_the_setpoint_step():
    # A 0.1 A charger tracks its setpoint in 0.1 A steps, but the start margin
    # is still the fixed 0.5 A, not half its step.
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, partial_min_excess_amps=100_000,
               has_fixed_amps=True, fixed_amps_value=6, fixed_amps_step=0.1)
    states = {}
    res = optimize([app], states, excess_amps=6.4, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == []
    res = optimize([app], states, excess_amps=6.55, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=10))
    assert res.active == ["a"]
    assert res.fixed_amps_commands == [SetFixedAmps("a", 6.5)]


def test_activation_ignores_zero_measured():
    # An OFF appliance's power sensor reads 0.0 — the activation cycle must
    # budget the commanded/min draw, not the meaningless measured 0, or the
    # same surplus gets allocated twice.
    a1 = _app(name="a1", uid="a1", mode=MODE_FULL_SOLAR, min_amps=6,
              measured_amps=0.0, entity_on=False)
    a2 = _app(name="a2", uid="a2", mode=MODE_FULL_SOLAR, min_amps=6,
              measured_amps=0.0, entity_on=False, priority=200)
    states = {}
    res = optimize([a1, a2], states, excess_amps=8.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["a1"]
    assert res.decided_amps == 6


def test_running_appliance_uses_measured():
    # While actually running, the measured draw takes precedence for budgeting.
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, measured_amps=9.0, entity_on=True)
    states = {}
    res = optimize([app], states, excess_amps=10.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.decided_amps == 9.0


def test_peak_cap_off_goes_through_state_machine():
    # A peak-cap hard-off must record the transition (so re-activation is
    # hysteresis-damped, no 10s relay flapping) and clear the setpoint
    # tracking (so it comes back with a fresh write).
    app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=16.0, hysteresis_seconds=60)
    # 700 s into the quarter, no headroom at all: the 6 A for one more guard
    # period (60 of the 200 s left = 1.8 A) does not fit, so the shed cannot wait.
    t = T0 + timedelta(seconds=700)
    states = {}
    r1 = optimize([app], states, excess_amps=0.0, peak_amps=20.0,
                  energy=_energy(), now=t)
    assert r1.active == ["a"]
    assert r1.fixed_amps_commands == [SetFixedAmps("a", 16.0)]
    # Headroom collapses below min. Throttle first: the cut to min skips the
    # 120 s write window and goes out once the settle time since the last
    # write is over; until the setpoint is at min the debounce does not count.
    low = dict(excess_amps=0.0, peak_amps=0.0, energy=_energy())
    r = optimize([app], states, now=t + timedelta(seconds=10), **low)
    assert r.active == ["a"] and r.fixed_amps_commands == []
    r = optimize([app], states, now=t + timedelta(seconds=PEAK_CUT_SETTLE_SECONDS), **low)
    assert r.active == ["a"]
    assert r.fixed_amps_commands == [SetFixedAmps("a", 6.0)]
    assert states["a"].peak_gate_low_cycles == 0
    # At min and still short: NOT shed on the first short cycles (debounce).
    t = t + timedelta(seconds=PEAK_CUT_SETTLE_SECONDS)
    for i in range(1, PEAK_GATE_SHED_CYCLES):
        r = optimize([app], states, now=t + timedelta(seconds=10 * i), **low)
        assert r.active == ["a"], f"grace cycle {i} must keep it on"
        assert states["a"].is_on is True
        assert states["a"].peak_gate_low_cycles == i
    # The PEAK_GATE_SHED_CYCLES-th consecutive short cycle -> hard off, state
    # machine updated.
    t_off = t + timedelta(seconds=10 * PEAK_GATE_SHED_CYCLES)
    r2 = optimize([app], states, now=t_off, **low)
    assert r2.active == []
    assert states["a"].is_on is False
    assert states["a"].last_fixed_amps is None
    assert states["a"].peak_gate_low_cycles == 0
    # Headroom recovers within the hysteresis window -> stays off (damped).
    r3 = optimize([app], states, excess_amps=0.0, peak_amps=8.0,
                  energy=_energy(), now=t_off + timedelta(seconds=10))
    assert r3.active == []
    # Past the window but still in the same quarter -> still off: a peak
    # shed locks the appliance out until the next quarter (0.7).
    r3b = optimize([app], states, excess_amps=0.0, peak_amps=8.0,
                   energy=_energy(), now=t_off + timedelta(seconds=80))
    assert r3b.active == []
    # Next quarter -> on again with a FRESH setpoint write. Budget = the 8 A
    # peak ceiling -> written 7.5 A (not the stale 16).
    r4 = optimize([app], states, excess_amps=0.0, peak_amps=8.0,
                  energy=_energy(), now=t_off + timedelta(seconds=900))
    assert r4.active == ["a"]
    assert r4.fixed_amps_commands == [SetFixedAmps("a", 7.5)]


def test_peak_gate_grace_resets_when_budget_recovers():
    # The real-world case: a charger starts, the grid meter shows the full
    # import at once but the charger's power sensor (slower poll) still reports
    # the ramp, so the add-back is short and the budget reads below min for ONE
    # cycle. The running appliance must survive that cycle, and the counter
    # must reset once the budget covers min again — short cycles only shed
    # when consecutive.
    app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=12.0, hysteresis_seconds=60,
               fixed_amps_hold_seconds=0)
    states = {"a": ApplianceState(is_on=True, last_change=T_LATE - timedelta(hours=1),
                                  last_fixed_amps=12.0, last_fixed_amps_change=T_LATE)}
    energy = _energy()
    # Stale add-back: budget -10 + 15.5 = 5.5 A < 6 A min. Kept on, but
    # throttled to min meanwhile (a real overload is curbed at once). The
    # throttle comes before any shed: no debounce cycle is counted for it.
    r1 = optimize([app], states, excess_amps=-10.0, peak_amps=15.5,
                  energy=energy, now=T_LATE)
    assert r1.active == ["a"]
    assert r1.fixed_amps_commands == [SetFixedAmps("a", 6.0)]
    assert states["a"].peak_gate_low_cycles == 0
    # Fresh add-back: budget -2.7 + 15.5 = 12.8 A -> fine, counter cleared and
    # the setpoint scales back up. The grace throttle is NOT a grid cut (no
    # ramp-up hold), but the ramp cap applies: 6 -> 8 A on this write, the
    # rest on the following ones.
    r2 = optimize([app], states, excess_amps=-2.7, peak_amps=15.5,
                  energy=energy, now=T_LATE + timedelta(seconds=10))
    assert r2.active == ["a"]
    assert states["a"].peak_gate_low_cycles == 0
    assert states["a"].peak_cut_at is None
    assert r2.fixed_amps_commands == [SetFixedAmps("a", 8.0)]
    # Another short cycle: throttled to min again (8 > 6), still no count;
    # only a short cycle AT min starts the debounce.
    r3 = optimize([app], states, excess_amps=-10.0, peak_amps=15.5,
                  energy=energy, now=T_LATE + timedelta(seconds=20))
    assert r3.active == ["a"]
    assert r3.fixed_amps_commands == [SetFixedAmps("a", 6.0)]
    assert states["a"].peak_gate_low_cycles == 0
    r4 = optimize([app], states, excess_amps=-10.0, peak_amps=15.5,
                  energy=energy, now=T_LATE + timedelta(seconds=30))
    assert r4.active == ["a"]
    assert states["a"].peak_gate_low_cycles == 1


def _running_plug(states, **kw):
    """An on/off plug (no setpoint) started with ample budget, then reported
    as running with the given measured draw."""
    start = _app(mode=MODE_FORCED, min_amps=8, max_amps=16)
    r = optimize([start], states, excess_amps=0.0, peak_amps=19.6,
                 energy=_energy(), now=T0)
    assert r.active == ["a"]
    base = dict(mode=MODE_FORCED, min_amps=8, max_amps=16, entity_on=True)
    base.update(kw)
    return _app(**base)


def test_peak_gate_judges_a_running_plug_on_its_measured_draw():
    # 2026-12-05: a plug drawing 9 A on an 8 A minimum. Base load 11 A under a
    # 19.6 A ceiling leaves 8.6 A: enough for min_amps, not for what the plug
    # actually draws. It cannot be throttled, so it is shed after the debounce.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    low = dict(excess_amps=-11.0, peak_amps=19.6, energy=_energy())
    for i in range(1, PEAK_GATE_SHED_CYCLES):
        r = optimize([app], states, now=T_LATE + timedelta(seconds=10 * i), **low)
        assert r.active == ["a"], f"grace cycle {i} must keep it on"
        assert r.peak_limited == ["a"]
    r = optimize([app], states,
                 now=T_LATE + timedelta(seconds=10 * PEAK_GATE_SHED_CYCLES), **low)
    assert r.active == []
    assert r.peak_limited == ["a"]
    assert states["a"].peak_shed_quarter == quarter_id(T_LATE)


def test_peak_gate_keeps_a_running_plug_whose_draw_fits():
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    for i in range(1, PEAK_GATE_SHED_CYCLES + 2):
        r = optimize([app], states, excess_amps=-10.5, peak_amps=19.6,
                     energy=_energy(), now=T0 + timedelta(seconds=10 * i))
        assert r.active == ["a"]
        assert r.peak_limited == []


def test_peak_gate_never_judges_below_min_amps():
    # A power sensor that lags (or a car tapering off) must not loosen the
    # gate: the need is at least min_amps.
    states = {}
    app = _running_plug(states, measured_amps=2.0)
    low = dict(excess_amps=-12.0, peak_amps=19.6, energy=_energy())  # 7.6 A
    for i in range(1, PEAK_GATE_SHED_CYCLES + 1):
        r = optimize([app], states, now=T_LATE + timedelta(seconds=10 * i), **low)
    assert r.active == []


def test_peak_gate_measured_draw_does_not_gate_a_throttleable_appliance():
    # With a setpoint the appliance is cut to what fits, so min_amps stays the
    # bar however much it draws right now.
    app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=16.0)
    states = {}
    optimize([app], states, excess_amps=0.0, peak_amps=20.0,
             energy=_energy(), now=T0)
    running = _app(mode=MODE_FORCED, min_amps=6, max_amps=16, has_fixed_amps=True,
                   fixed_amps_value=16.0, entity_on=True, measured_amps=16.0)
    for i in range(1, PEAK_GATE_SHED_CYCLES + 2):
        r = optimize([running], states, excess_amps=-12.0, peak_amps=19.6,
                     energy=_energy(), now=T0 + timedelta(seconds=10 * i))
        assert r.active == ["a"]
    assert states["a"].peak_gate_low_cycles == 0


def test_keep_ceiling_holds_a_running_plug_while_the_quarter_has_room():
    # 2026-12-05 13:43 at Ief: base load 12.2 A + a 9 A plug is over the
    # 19.6 A High ceiling, but the quarter started quietly — the projected
    # ceiling is 32.5 A (estimate 3.9 kW on a 4.3 kW shed limit). No shed.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    for i in range(1, PEAK_GATE_SHED_CYCLES + 3):
        r = optimize([app], states, excess_amps=-12.2, peak_amps=19.6,
                     proj_amps=32.5, energy=_energy(),
                     now=T0 + timedelta(seconds=10 * i))
        assert r.active == ["a"]
        assert r.peak_limited == ["a"]          # visible as peak-limited
        assert states["a"].peak_gate_low_cycles == 0
    assert states["a"].peak_shed_quarter is None


def test_keep_ceiling_sheds_when_the_quarter_has_no_room_either():
    # 14:32 the same day: the projection (18.3 A) is the tighter ceiling.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    low = dict(excess_amps=-10.4, peak_amps=19.6, proj_amps=18.3, energy=_energy())
    for i in range(1, PEAK_GATE_SHED_CYCLES + 1):
        r = optimize([app], states, now=T_LATE + timedelta(seconds=10 * i), **low)
    assert r.active == []
    assert states["a"].peak_shed_quarter == quarter_id(T_LATE)


def test_keep_ceiling_needs_a_projection():
    # First minute of a quarter: no projection, the High limit decides alone.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    low = dict(excess_amps=-12.2, peak_amps=19.6, proj_amps=None, energy=_energy())
    for i in range(1, PEAK_GATE_SHED_CYCLES + 1):
        r = optimize([app], states, now=T_LATE + timedelta(seconds=10 * i), **low)
    assert r.active == []


def test_keep_ceiling_off_while_the_grid_reading_is_stale():
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    low = dict(excess_amps=-12.2, peak_amps=19.6, proj_amps=32.5,
               energy=_energy(), hold_ramp=True)
    for i in range(1, PEAK_GATE_SHED_CYCLES + 1):
        r = optimize([app], states, now=T0 + timedelta(seconds=10 * i), **low)
    assert r.active == []


def test_an_idle_plug_is_not_reported_as_shed_deferred_in_the_first_minute():
    # 2026-12-21 01:15:32 at Ief: a full car on a 9 A on/off plug, base load
    # 9.6 A under an 18.5 A High ceiling, first minute of the quarter (no
    # projection). The plug draws nothing, so nothing is to be cut; it used
    # to read `peak_shed_deferred` for that minute and `forced` again once
    # the projection came back.
    def decide(measured, proj, excess=-9.6, seconds=30):
        states = {}
        app = _running_plug(states, min_amps=9, max_amps=9, measured_amps=measured,
                            has_power_sensor=True)
        return optimize([app], states, excess_amps=excess, peak_amps=18.5,
                        proj_amps=proj, energy=_energy(),
                        now=T0 + timedelta(seconds=seconds))

    r = decide(0.0, None)
    assert r.active == ["a"]
    assert r.decisions[0].reason == "forced"
    assert r.peak_limited == []
    # A quarter that really has no room for it still says so (01:30:42,
    # the projection back after the first minute).
    r = decide(0.0, 18.6, excess=-11.4, seconds=70)
    assert r.active == ["a"]
    assert r.decisions[0].reason == "peak_shed_deferred"
    # And a plug that does draw is still judged as before.
    r = decide(9.0, None)
    assert r.active == ["a"]
    assert r.decisions[0].reason == "peak_shed_deferred"


def test_keep_ceiling_never_starts_an_appliance():
    app = _app(mode=MODE_FORCED, min_amps=8, max_amps=16)
    r = optimize([app], {}, excess_amps=-12.2, peak_amps=19.6, proj_amps=32.5,
                 energy=_energy(), now=T0)
    assert r.active == []
    assert r.peak_limited == []


def test_keep_ceiling_scales_a_setpoint_to_the_quarter_budget():
    # A throttleable charger is kept on, not shed, at what the quarter still
    # allows: -15 + 30 projected = 15 A.
    app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=16.0)
    states = {}
    optimize([app], states, excess_amps=0.0, peak_amps=19.6,
             energy=_energy(), now=T0)
    running = _app(mode=MODE_FORCED, min_amps=6, max_amps=16, has_fixed_amps=True,
                   fixed_amps_value=16.0, entity_on=True, measured_amps=16.0)
    t = T0 + timedelta(seconds=300)             # past the setpoint hold window
    for i in range(PEAK_GATE_SHED_CYCLES + 2):
        r = optimize([running], states, excess_amps=-15.0, peak_amps=19.6,
                     proj_amps=30.0, energy=_energy(),
                     now=t + timedelta(seconds=10 * i))
        assert r.active == ["a"]
    assert states["a"].last_fixed_amps == 15.0


def _at_max_for_a_while(states):
    """A charger that was started at its 16 A maximum, and runs there."""
    app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=16.0)
    optimize([app], states, excess_amps=0.0, peak_amps=19.6,
             energy=_energy(), now=T0)
    return _app(mode=MODE_FORCED, min_amps=6, max_amps=16, has_fixed_amps=True,
                fixed_amps_value=16.0, entity_on=True, measured_amps=16.0)


def test_quarter_budget_keeps_a_running_setpoint_past_the_high_limit():
    # The quarter started quietly: the projection allows 30 A. A running
    # charger may use all of that: -9.6 + 30 = 20.4 A, so it stays at its
    # 16 A maximum instead of the 10 A the High limit alone leaves.
    states = {}
    running = _at_max_for_a_while(states)
    r = optimize([running], states, excess_amps=-9.6, peak_amps=19.6,
                 proj_amps=30.0, energy=_energy(), now=T0 + timedelta(seconds=300))
    assert r.active == ["a"]
    assert r.fixed_amps_commands == []
    assert r.peak_limited == []


def test_quarter_budget_is_spread_over_a_minimum_horizon():
    # One minute before the end the same projection counts for a third of
    # what it allows beyond the High limit (60 s of a 180 s horizon):
    # 19.6 + (30 - 19.6) / 3 = 23.07, so -9.6 + 23.07 = 13.47 -> 13.5 A.
    states = {}
    running = _at_max_for_a_while(states)
    r = optimize([running], states, excess_amps=-9.6, peak_amps=19.6,
                 proj_amps=30.0, energy=_energy(), now=T0 + timedelta(seconds=840))
    assert r.fixed_amps_commands == [SetFixedAmps("a", 13.5)]
    assert r.peak_limited == ["a"]


def test_minimum_horizon_leaves_a_tighter_projection_alone():
    # A projection under the High limit is a quarter that is nearly full:
    # it binds as it is, also in the last minute (-9.6 + 17 = 7.4 -> 7.5 A).
    states = {}
    running = _at_max_for_a_while(states)
    r = optimize([running], states, excess_amps=-9.6, peak_amps=19.6,
                 proj_amps=17.0, energy=_energy(), now=T0 + timedelta(seconds=840))
    assert r.fixed_amps_commands == [SetFixedAmps("a", 7.5)]


def test_first_setpoint_does_not_use_the_quarter_budget():
    # No setpoint written yet (after a restart): the first one is written in
    # one go, so it stays at what the High limit allows (-9.6 + 19.6 = 10 A,
    # 9.5 with the deadband) and climbs in steps from there.
    states = {"a": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1))}
    running = _app(mode=MODE_FORCED, min_amps=6, max_amps=16, has_fixed_amps=True,
                   fixed_amps_value=6.0, entity_on=True, measured_amps=6.0)
    at = T0 + timedelta(seconds=300)
    r = optimize([running], states, excess_amps=-9.6, peak_amps=19.6,
                 proj_amps=30.0, energy=_energy(), now=at)
    assert r.fixed_amps_commands == [SetFixedAmps("a", 9.5)]
    r = optimize([running], states, excess_amps=-9.6, peak_amps=19.6,
                 proj_amps=30.0, energy=_energy(), now=at + timedelta(seconds=300))
    assert r.fixed_amps_commands == [SetFixedAmps("a", 11.5)]


def test_quarter_budget_is_gone_at_the_quarter_boundary():
    # No projection in the first minute of the new quarter: the High limit
    # is the ceiling again and the setpoint is cut back to it at once
    # (-9.6 + 19.6 = 10 A), despite the 120 s write window.
    states = {"a": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1),
                                  last_fixed_amps=15.0,
                                  last_fixed_amps_change=T0 - timedelta(seconds=40))}
    running = _app(mode=MODE_FORCED, min_amps=6, max_amps=16, has_fixed_amps=True,
                   fixed_amps_value=15.0, entity_on=True, measured_amps=15.0)
    r = optimize([running], states, excess_amps=-9.6, peak_amps=19.6,
                 proj_amps=None, energy=_energy(), now=T0)
    assert r.fixed_amps_commands == [SetFixedAmps("a", 10.0)]


def test_quarter_budget_never_starts_an_appliance():
    # Off, base load 15 A: -15 + 19.6 = 4.6 A < 6 A. The projection's room
    # is for a running appliance only.
    app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16, has_fixed_amps=True)
    r = optimize([app], {}, excess_amps=-15.0, peak_amps=19.6, proj_amps=30.0,
                 energy=_energy(), now=T0 + timedelta(seconds=300))
    assert r.active == []


def test_quarter_budget_off_while_the_grid_reading_is_stale():
    states = {"a": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1),
                                  last_fixed_amps=8.0,
                                  last_fixed_amps_change=T0 - timedelta(hours=1))}
    running = _app(mode=MODE_FORCED, min_amps=6, max_amps=16, has_fixed_amps=True,
                   fixed_amps_value=8.0, entity_on=True, measured_amps=8.0)
    r = optimize([running], states, excess_amps=-9.6, peak_amps=19.6, proj_amps=30.0,
                 energy=_energy(), now=T0 + timedelta(seconds=300), hold_ramp=True)
    assert r.fixed_amps_commands == []

def test_kept_plug_rides_into_the_next_quarter_then_sheds_if_the_load_stays():
    # Kept on to the end of a quiet quarter. The new quarter starts with the
    # same load: no shed while the house alone still fits the quarter (9 A for
    # one more guard period is 0.6 A at the start, 1.2 A halfway, against the
    # room the shrinking projection leaves). Once that room is gone ->
    # debounce, shed, locked out for the NEW quarter.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    load = dict(excess_amps=-12.2, peak_amps=19.6, energy=_energy())
    r = optimize([app], states, proj_amps=200.0,
                 now=T0 + timedelta(seconds=890), **load)
    assert r.active == ["a"]
    t_next = T0 + timedelta(seconds=900)
    for sec, proj in ((0, None), (30, None), (60, 18.6), (200, 17.5), (350, 15.5),
                      (450, 14.0)):
        r = optimize([app], states, proj_amps=proj,
                     now=t_next + timedelta(seconds=sec), **load)
        assert r.active == ["a"], f"{sec}s into the quarter"
        assert r.peak_limited == ["a"]
        assert states["a"].peak_gate_low_cycles == 0
    for i in range(PEAK_GATE_SHED_CYCLES):
        # 13.4 - 12.2 = 1.2 A of room < 9 A * 60 / 400 s = 1.35 A.
        r = optimize([app], states, proj_amps=13.4,
                     now=t_next + timedelta(seconds=500 + 10 * i), **load)
    assert r.active == []
    assert states["a"].peak_shed_quarter == quarter_id(t_next)


def test_shed_deferral_ends_when_the_peak_passes():
    # The peak at the start of the quarter is over before the deferral ends:
    # the plug was never switched off and is no longer peak-limited.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    t = T0 + timedelta(seconds=900)
    r = optimize([app], states, excess_amps=-12.2, peak_amps=19.6, proj_amps=18.6,
                 energy=_energy(), now=t + timedelta(seconds=120))
    assert r.active == ["a"] and r.peak_limited == ["a"]
    r = optimize([app], states, excess_amps=-5.0, peak_amps=19.6, proj_amps=17.0,
                 energy=_energy(), now=t + timedelta(seconds=240))
    assert r.active == ["a"] and r.peak_limited == []
    assert states["a"].peak_shed_quarter is None


def test_shed_deferral_ends_sooner_for_a_heavier_appliance():
    # 1 A of room left for the house, 60 s into the quarter (840 s left). One
    # more guard period of an 18 A charger is 18 * 60 / 840 = 1.3 A: does not
    # fit, the normal debounce sheds. A 9 A plug (0.64 A) can still wait.
    low = dict(excess_amps=-18.6, peak_amps=19.6, proj_amps=19.6, energy=_energy())
    states = {}
    start = _app(mode=MODE_FORCED, min_amps=16, max_amps=32)
    optimize([start], states, excess_amps=20.0, peak_amps=19.6,
             energy=_energy(), now=T0)
    app = _app(mode=MODE_FORCED, min_amps=16, max_amps=32, entity_on=True,
               measured_amps=18.0)
    for i in range(PEAK_GATE_SHED_CYCLES):
        r = optimize([app], states, now=T0 + timedelta(seconds=60 + 10 * i), **low)
    assert r.active == []
    assert states["a"].peak_shed_quarter == quarter_id(T0)

    states = {}
    plug = _running_plug(states, measured_amps=9.0)
    for i in range(PEAK_GATE_SHED_CYCLES + 2):
        r = optimize([plug], states, now=T0 + timedelta(seconds=60 + 10 * i), **low)
        assert r.active == ["a"] and r.peak_limited == ["a"]
    assert states["a"].peak_gate_low_cycles == 0


def test_short_burst_late_in_the_quarter_does_not_shed():
    # 2026-12-06 16:51: 6m22 into the quarter a 30 s burst took the house to
    # 13 A. The estimate passed the shed limit (no keep: -13 + 19.9 = 6.9 A <
    # 9 A), but the house alone left 6.9 A of room and one more guard period
    # of the plug costs 9 * 60 / 518 = 1.0 A: the shed waits, the burst ends,
    # the plug was never switched off.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    t = T0 + timedelta(seconds=382)
    for i in range(PEAK_GATE_SHED_CYCLES + 1):
        r = optimize([app], states, excess_amps=-13.0, peak_amps=19.6, proj_amps=19.9,
                     energy=_energy(), now=t + timedelta(seconds=10 * i))
        assert r.active == ["a"] and r.peak_limited == ["a"]
        assert states["a"].peak_gate_low_cycles == 0
    r = optimize([app], states, excess_amps=-6.0, peak_amps=19.6, proj_amps=19.5,
                 energy=_energy(), now=t + timedelta(seconds=40))
    assert r.active == ["a"] and r.peak_limited == []
    assert states["a"].peak_shed_quarter is None


def test_shed_comes_when_the_house_alone_fills_the_quarter():
    # Same moment, but the house itself takes (nearly) all the quarter has
    # left: 19.9 - 19.2 = 0.7 A < 1.0 A. Waiting no longer fits -> shed.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    t = T0 + timedelta(seconds=382)
    for i in range(PEAK_GATE_SHED_CYCLES):
        r = optimize([app], states, excess_amps=-19.2, peak_amps=19.6, proj_amps=19.9,
                     energy=_energy(), now=t + timedelta(seconds=10 * i))
    assert r.active == []
    assert states["a"].peak_shed_quarter == quarter_id(t)


def test_last_guard_period_is_the_plain_budget_check():
    # With no more than the guard left, "one more guard period" is the rest
    # of the quarter: 9 A against 8.9 A of room does not fit.
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    t = T0 + timedelta(seconds=DEMAND_QUARTER_SECONDS - PEAK_SHED_GUARD_SECONDS)
    for i in range(PEAK_GATE_SHED_CYCLES):
        r = optimize([app], states, excess_amps=-10.0, peak_amps=18.9, proj_amps=18.9,
                     energy=_energy(), now=t + timedelta(seconds=10 * i))
    assert r.active == []


def test_shed_deferral_off_while_the_grid_reading_is_stale():
    states = {}
    app = _running_plug(states, measured_amps=9.0)
    low = dict(excess_amps=-12.2, peak_amps=19.6, proj_amps=18.6,
               energy=_energy(), hold_ramp=True)
    for i in range(PEAK_GATE_SHED_CYCLES):
        r = optimize([app], states, now=T0 + timedelta(seconds=60 + 10 * i), **low)
    assert r.active == []


def test_shed_deferral_never_starts_an_appliance():
    app = _app(mode=MODE_FORCED, min_amps=8, max_amps=16)
    r = optimize([app], {}, excess_amps=-12.2, peak_amps=19.6, proj_amps=18.6,
                 energy=_energy(), now=T0 + timedelta(seconds=120))
    assert r.active == []


def test_peak_gate_blocks_start_without_grace():
    # Debounce applies to a RUNNING appliance only: one that is off must not be
    # started on a budget that can't reach min, not even for a cycle.
    app = _app(mode=MODE_FORCED, min_amps=6)
    states = {"a": ApplianceState(is_on=False, last_change=T0 - timedelta(hours=1))}
    res = optimize([app], states, excess_amps=0.0, peak_amps=3.0,
                   energy=_energy(), now=T0)
    assert res.active == []
    assert states["a"].peak_gate_low_cycles == 0


def test_solar_covered_draw_keeps_peak_headroom():
    # A non-forced appliance running fully on solar must not consume grid
    # peak headroom — a downstream forced appliance still gets the grid budget.
    solar_app = _app(name="s", uid="s", priority=1, mode=MODE_FULL_SOLAR, min_amps=6)
    forced_app = _app(name="f", uid="f", priority=50, mode=MODE_FORCED, min_amps=6)
    states = {}
    # 10 A solar, 6 A grid headroom: solar app uses 6 A of solar (headroom
    # untouched), forced app then runs on remaining 4 A solar + 6 A grid.
    res = optimize([solar_app, forced_app], states, excess_amps=10.0, peak_amps=6.0,
                   energy=_energy(), now=T0)
    assert res.active == ["s", "f"]


def test_forced_scales_to_the_full_high_ceiling():
    # Without a projection (the first minute of a quarter) a forced appliance
    # may use the whole instantaneous ceiling: no reserve is held back, the
    # projected ceiling's shed margin is the only safety (0.8). 10.3 A of
    # ceiling and no solar -> 10.0 A written (quantised down, not 9.x).
    app = _app(mode=MODE_FORCED, min_amps=6, max_amps=16,
               has_fixed_amps=True, fixed_amps_value=6.0)
    states = {}
    res = optimize([app], states, excess_amps=0.0, peak_amps=10.3,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.fixed_amps_commands[0].value == 10.0


def test_forced_additive_split_seen_by_second_appliance():
    # The forced solar/grid split must leave the correct budgets for the NEXT
    # appliance: with 10 solar + 2 grid there is no room for two minimums, so
    # the first takes the 12 and the second sees 0 solar + 0 grid -> off.
    f1 = _app(name="f1", uid="f1", priority=1, mode=MODE_FORCED, min_amps=6,
              max_amps=16, has_fixed_amps=True, fixed_amps_value=16.0,
              fixed_amps_step=0.1)
    f2 = _app(name="f2", uid="f2", priority=50, mode=MODE_FORCED, min_amps=6)
    states = {}
    res = optimize([f1, f2], states, excess_amps=10.0, peak_amps=2.0,
                   energy=_energy(), now=T0)
    assert res.active == ["f1"]
    # Room for both minimums (10 solar + 10 grid): the first leaves the
    # second its minimum plus the margin and both start.
    states1 = {}
    res1 = optimize([f1, f2], states1, excess_amps=10.0, peak_amps=10.0,
                    energy=_energy(), now=T0)
    assert res1.active == ["f1", "f2"]
    assert res1.fixed_amps_commands[0].value == pytest.approx(
        20.0 - 6.0 - RESERVE_MARGIN_AMPS, abs=0.11)
    # With more headroom the second one fits again (0 solar + 10 grid >= 6).
    states2 = {}
    res2 = optimize([f1, f2], states2, excess_amps=10.0, peak_amps=16.0,
                    energy=_energy(), now=T0)
    assert res2.active == ["f1", "f2"]


def test_duplicate_names_commands_keyed_by_uid():
    # Two appliances with the SAME display name: the active list and the
    # fixed_amps commands must carry the uid of the one that actually won the
    # budget, so the shell can't misdirect a command.
    a1 = _app(uid="sub1", name="dup", priority=1, mode=MODE_FULL_SOLAR, min_amps=6,
              has_fixed_amps=True, fixed_amps_value=6.0)
    a2 = _app(uid="sub2", name="dup", priority=50, mode=MODE_FULL_SOLAR, min_amps=6)
    states = {}
    # 8 A covers one appliance's minimum but not both.
    res = optimize([a1, a2], states, excess_amps=8.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["sub1"]
    assert all(cmd.uid == "sub1" for cmd in res.fixed_amps_commands)


def test_state_keyed_by_uid_not_name():
    # Two appliances sharing a display name must not share runtime state.
    a1 = _app(uid="sub1", name="dup")
    a2 = _app(uid="sub2", name="dup")
    states = {}
    record_excess([a1, a2], states, 8.0)
    assert set(states) == {"sub1", "sub2"}
    # A rename (same uid, new name) keeps the accumulated state.
    renamed = _app(uid="sub1", name="renamed")
    record_excess([renamed], states, 9.0)
    assert set(states) == {"sub1", "sub2"}
    assert list(states["sub1"].excess_history) == [8.0, 9.0]


def test_unmanaged_left_alone():
    app = _app(mode=MODE_UNMANAGED, entity_on=True)
    states = {}
    res = optimize([app], states, excess_amps=10.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == []
    assert res.fixed_amps_commands == []


def test_critical_shed_throttles_then_off():
    # Above min with adjustable setpoint -> throttled to min & kept
    throttleable = _app(name="t", entity_on=True, has_fixed_amps=True,
                        fixed_amps_value=12, min_amps=6)
    # Already at min -> shed off
    atmin = _app(name="m", entity_on=True, has_fixed_amps=True,
                 fixed_amps_value=6, min_amps=6)
    # No adjustable setpoint -> off
    plain = _app(name="p", entity_on=True, has_fixed_amps=False, min_amps=6)
    states = {}
    res = critical_shed([throttleable, atmin, plain], states, now=T0)
    assert res.kept == ["t"]
    assert res.kept_amps == 6
    assert res.fixed_amps_commands == [SetFixedAmps("t", 6.0)]
    assert states["m"].is_on is False and states["p"].is_on is False


# ---- Startup state adoption -------------------------------------------------
# The shell seeds is_on / last_change / last_fixed_amps from the appliances'
# real state before the first cycle after a restart or reload. These cover what
# that seeding has to buy: a restart must not power-cycle a running appliance,
# while a genuine off decision must still get through.


def test_seeded_running_appliance_survives_a_bad_first_budget():
    app = _app(mode=MODE_PARTIAL_SOLAR, entity_on=True, hysteresis_seconds=120,
               partial_min_excess_amps=4.0)
    states = {"a": ApplianceState(is_on=True, last_change=T0)}
    res = optimize([app], states, excess_amps=0.0, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=10))
    assert res.active == ["a"]
    assert states["a"].is_on is True


def test_seeded_running_appliance_still_switches_off_after_the_window():
    app = _app(mode=MODE_PARTIAL_SOLAR, entity_on=True, hysteresis_seconds=120,
               partial_min_excess_amps=4.0)
    states = {"a": ApplianceState(is_on=True, last_change=T0)}
    res = optimize([app], states, excess_amps=0.0, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=121))
    assert res.active == []
    assert states["a"].is_on is False


def test_unseeded_running_appliance_is_dropped_immediately():
    # The regression this guards: with no runtime state the core starts from
    # is_on=False and last_change=None, so one blank budget switches a running
    # appliance off with nothing to damp it — and the recovery back on is
    # equally undamped. Hence the shell must seed before its first cycle.
    app = _app(mode=MODE_PARTIAL_SOLAR, entity_on=True, hysteresis_seconds=120,
               partial_min_excess_amps=4.0)
    states = {}
    res = optimize([app], states, excess_amps=0.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == []
    assert states["a"].last_change is None  # nothing arms the hysteresis window


def test_seeded_setpoint_is_not_rewritten_on_the_first_cycle():
    app = _app(mode=MODE_FORCED, entity_on=True, has_fixed_amps=True,
               fixed_amps_value=10.0, measured_amps=10.0, min_amps=6, max_amps=16)
    states = {"a": ApplianceState(is_on=True, last_change=T0,
                                  last_fixed_amps=10.0, last_fixed_amps_change=T0)}
    res = optimize([app], states, excess_amps=10.0, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=10))
    assert res.active == ["a"]
    assert res.fixed_amps_commands == []


def test_setpoint_uses_the_appliances_own_step():
    # A 0.1 A "ampere to use" entity: 7.85 A of budget is run at 7.8 (quantised
    # down by the 0.05 A half-step deadband), keeping the 0.3 A the default step
    # would have thrown away.
    app = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6,
               fixed_amps_step=0.1)
    res = optimize([app], {}, excess_amps=7.85, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.fixed_amps_commands == [SetFixedAmps("a", 7.8)]


def test_setpoint_falls_back_to_the_default_step():
    # Same budget, no step from the entity -> the 0.5 A default applies.
    app = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6)
    res = optimize([app], {}, excess_amps=7.85, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.fixed_amps_commands == [SetFixedAmps("a", 7.5)]


# ---------------------------------------------------------------------------
# Car-SoC force-charge override (EV chargers)
# ---------------------------------------------------------------------------

def test_force_charge_pure_rule():
    ev = dict(mode=MODE_PARTIAL_SOLAR, soc=30, force_charge_below_soc=50)
    assert force_charge_active(_app(**ev)) is True
    assert effective_mode(_app(**ev)) == MODE_FORCED
    # Not plugged in -> the car's SoC is irrelevant.
    assert force_charge_active(_app(**{**ev, "connected": False})) is False
    # No SoC reading (sensor unavailable / no car) -> fail safe, no forcing.
    assert force_charge_active(_app(**{**ev, "soc": None})) is False
    # No threshold (appliance has no SoC sensor configured) -> feature off.
    assert force_charge_active(_app(**{**ev, "force_charge_below_soc": None})) is False
    # Release exactly at the threshold; strictly below forces.
    assert force_charge_active(_app(**{**ev, "soc": 50})) is False
    assert force_charge_active(_app(**{**ev, "soc": 49.9})) is True
    # Threshold 0 (the default) can never force.
    assert force_charge_active(_app(**{**ev, "soc": 0, "force_charge_below_soc": 0})) is False
    # Unmanaged is never overridden.
    unmanaged = _app(**{**ev, "mode": MODE_UNMANAGED})
    assert force_charge_active(unmanaged) is False
    assert effective_mode(unmanaged) == MODE_UNMANAGED


def test_charge_once_drives_the_appliance_as_forced():
    # Importing (surplus -3 A): full_solar would stay off; the one-off charge
    # runs it on grid power, and scales it like `forced`.
    app = _app(mode=MODE_FULL_SOLAR, has_fixed_amps=True, fixed_amps_value=6,
               max_amps=16, charge_once=True)
    assert effective_mode(app) == MODE_FORCED
    res = optimize([app], {}, excess_amps=-3.0, peak_amps=20.0, energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.fixed_amps_commands[0].value == 16.0
    # It is not the car-SoC rule: the force-charging flag stays off.
    assert res.forced == []
    assert res.decisions[0].reason in ("charge_once", "peak_limited")
    assert res.decisions[0].mode == MODE_FORCED


def test_charge_once_still_obeys_the_peak_limit():
    # 2 A of room under the limit: a 6 A appliance cannot start.
    app = _app(mode=MODE_PARTIAL_SOLAR, charge_once=True)
    res = optimize([app], {}, excess_amps=0.0, peak_amps=2.0, energy=_energy(), now=T0)
    assert res.active == []
    assert res.decisions[0].reason == "peak_blocked"


def test_charge_once_never_overrides_unmanaged():
    app = _app(mode=MODE_UNMANAGED, charge_once=True, entity_on=False)
    assert effective_mode(app) == MODE_UNMANAGED
    res = optimize([app], {}, excess_amps=-3.0, peak_amps=20.0, energy=_energy(), now=T0)
    assert res.active == []
    assert res.decisions[0].reason == "unmanaged"


def test_force_charge_partial_solar_runs_on_grid():
    # Importing (surplus -3 A): partial_solar would stay off, but the car is
    # plugged in below its threshold -> driven as forced, charges from the grid.
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, soc=30, force_charge_below_soc=50)
    states = {}
    res = optimize([app], states, excess_amps=-3.0, peak_amps=20.0,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.forced == ["a"]
    # Control: same appliance with a charged car -> the mode's own gate applies.
    full = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, soc=90, force_charge_below_soc=50)
    res2 = optimize([full], {}, excess_amps=-3.0, peak_amps=20.0,
                    energy=_energy(), now=T0)
    assert res2.active == []
    assert res2.forced == []


def test_force_charge_full_solar_ignores_average_gate():
    # full_solar with a starved rolling average would never start; the override
    # must reach the run condition too (not only the budget path).
    app = _app(mode=MODE_FULL_SOLAR, min_amps=6, soc=30, force_charge_below_soc=50)
    st = ApplianceState()
    st.excess_history.extend([0.0] * 18)
    states = {"a": st}
    res = optimize([app], states, excess_amps=0.0, peak_amps=20.0,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.forced == ["a"]


def test_force_charge_uses_additive_budget():
    # Mirror of test_forced_additive_budget_uses_solar_on_top_of_grid, but the
    # appliance is partial_solar and only forced by the car SoC: the budget path
    # must use the effective mode, so solar 4 A + grid headroom (16 - 1) A -> 16.
    app = _app(mode=MODE_PARTIAL_SOLAR, has_fixed_amps=True, fixed_amps_value=6,
               max_amps=16, soc=30, force_charge_below_soc=50)
    res = optimize([app], {}, excess_amps=4.0, peak_amps=16.0,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.fixed_amps_commands[0].value == 16.0
    # Without the override the same surplus scales on solar only: 4 A < 6 A min
    # -> floors at min_amps.
    plain = _app(mode=MODE_PARTIAL_SOLAR, has_fixed_amps=True, fixed_amps_value=6,
                 max_amps=16, partial_min_excess_amps=0)
    res2 = optimize([plain], {}, excess_amps=4.0, peak_amps=16.0,
                    energy=_energy(), now=T0)
    assert res2.fixed_amps_commands[0].value == 6.0


def test_force_charge_still_respects_peak_gate():
    # Forcing never buys a way past the quarter-hour cap: with 3 A of grid
    # headroom the 6 A minimum is unreachable -> off, but still reported forced
    # ("EMS wants to force-charge; the peak limit is what blocks it").
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, soc=30, force_charge_below_soc=50)
    states = {}
    res = optimize([app], states, excess_amps=0.0, peak_amps=3.0,
                   energy=_energy(), now=T0)
    assert res.active == []
    assert res.forced == ["a"]
    assert states["a"].is_on is False


def test_force_charge_not_when_unplugged():
    app = _app(mode=MODE_PARTIAL_SOLAR, connected=False, soc=10, force_charge_below_soc=50)
    res = optimize([app], {}, excess_amps=-3.0, peak_amps=20.0,
                   energy=_energy(), now=T0)
    assert res.active == []
    assert res.forced == []


def test_force_charge_not_when_soc_unknown():
    app = _app(mode=MODE_PARTIAL_SOLAR, soc=None, force_charge_below_soc=50)
    res = optimize([app], {}, excess_amps=-3.0, peak_amps=20.0,
                   energy=_energy(), now=T0)
    assert res.active == []
    assert res.forced == []


def test_force_charge_not_when_threshold_unset():
    app = _app(mode=MODE_PARTIAL_SOLAR, soc=10, force_charge_below_soc=None)
    res = optimize([app], {}, excess_amps=-3.0, peak_amps=20.0,
                   energy=_energy(), now=T0)
    assert res.active == []
    assert res.forced == []


def test_force_charge_releases_at_threshold():
    states = {}
    low = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, hysteresis_seconds=0,
               soc=49, force_charge_below_soc=50)
    r1 = optimize([low], states, excess_amps=-3.0, peak_amps=20.0,
                  energy=_energy(), now=T0)
    assert r1.active == ["a"] and r1.forced == ["a"]
    # Next cycle the car reached the threshold: override released and, still
    # importing, the partial_solar gate switches it off.
    done = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, hysteresis_seconds=0,
                soc=50, force_charge_below_soc=50)
    r2 = optimize([done], states, excess_amps=-3.0, peak_amps=20.0,
                  energy=_energy(), now=T0 + timedelta(seconds=10))
    assert r2.forced == []
    assert r2.active == []


def test_force_charge_never_overrides_unmanaged():
    app = _app(mode=MODE_UNMANAGED, entity_on=True, has_fixed_amps=True,
               fixed_amps_value=6, soc=5, force_charge_below_soc=50)
    res = optimize([app], {}, excess_amps=-3.0, peak_amps=20.0,
                   energy=_energy(), now=T0)
    assert res.active == []
    assert res.forced == []
    assert res.fixed_amps_commands == []


def test_force_charge_without_demand_feature_runs_at_min():
    # No quarterly-demand sensors (peak_amps None): forced is not additive, so a
    # negative surplus floors the setpoint at min_amps — same as `forced` today.
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, has_fixed_amps=True,
               fixed_amps_value=6, soc=30, force_charge_below_soc=50)
    res = optimize([app], {}, excess_amps=-3.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.forced == ["a"]
    assert res.fixed_amps_commands == [SetFixedAmps("a", 6.0)]


def test_forced_list_defaults_empty():
    assert OptimizeResult(active=[], decided_amps=0.0, fixed_amps_commands=[]).forced == []
    app = _app(mode=MODE_FORCED)
    res = optimize([app], {}, excess_amps=10.0, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.forced == []


def test_force_charge_logs_transitions_once(caplog):
    states = {}
    low = _app(mode=MODE_PARTIAL_SOLAR, soc=30, force_charge_below_soc=50)
    high = _app(mode=MODE_PARTIAL_SOLAR, soc=60, force_charge_below_soc=50)
    with caplog.at_level(logging.INFO, logger="ems_core.optimizer"):
        optimize([low], states, excess_amps=-3.0, peak_amps=20.0, energy=_energy(), now=T0)
        optimize([low], states, excess_amps=-3.0, peak_amps=20.0, energy=_energy(),
                 now=T0 + timedelta(seconds=10))
        optimize([high], states, excess_amps=-3.0, peak_amps=20.0, energy=_energy(),
                 now=T0 + timedelta(seconds=20))
        optimize([high], states, excess_amps=-3.0, peak_amps=20.0, energy=_energy(),
                 now=T0 + timedelta(seconds=30))
    forcing = [r for r in caplog.records if "forcing grid charge" in r.getMessage()]
    released = [r for r in caplog.records if "force charge released" in r.getMessage()]
    assert len(forcing) == 1
    assert len(released) == 1


# ---------------------------------------------------------------------------
# "Switched on but not consuming" problem flag
# ---------------------------------------------------------------------------

GRACE = timedelta(seconds=NOT_CONSUMING_GRACE_SECONDS)


def _idle(**kw):
    # A forced appliance with a power sensor reading zero: EMS wants it on.
    base = dict(mode=MODE_FORCED, has_power_sensor=True, measured_amps=0.0, entity_on=True)
    base.update(kw)
    return _app(**base)


def _cycles(app_by_time, states):
    last = None
    for offset, app in app_by_time:
        last = optimize([app], states, excess_amps=10.0, peak_amps=None,
                        energy=_energy(), now=T0 + timedelta(seconds=offset))
    return last


def test_not_consuming_flags_after_grace_only():
    states = {}
    r = _cycles([(0, _idle())], states)
    assert r.active == ["a"] and r.not_consuming == []          # timer just started
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS - 1, _idle())], states)
    assert r.not_consuming == []                                # still within grace
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS, _idle())], states)
    assert r.not_consuming == ["a"]                             # grace elapsed


def test_not_consuming_resets_when_draw_returns():
    states = {}
    _cycles([(0, _idle())], states)
    _cycles([(100, _idle(measured_amps=6.2))], states)          # drawing -> reset
    assert states["a"].not_consuming_since is None
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS + 100, _idle())], states)
    assert r.not_consuming == []                                # timer restarted at +grace+100


def test_not_consuming_exempt_when_car_nearly_full():
    states = {}
    full = _idle(soc=SOC_FULL_PERCENT, force_charge_below_soc=0)
    _cycles([(0, full)], states)
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS * 2, full)], states)
    assert r.not_consuming == []
    # Just under the "full" mark the taper exemption does not apply.
    low = _idle(soc=SOC_FULL_PERCENT - 1, force_charge_below_soc=0)
    states2 = {}
    _cycles([(0, low)], states2)
    r2 = _cycles([(NOT_CONSUMING_GRACE_SECONDS, low)], states2)
    assert r2.not_consuming == ["a"]


def test_not_consuming_requires_power_sensor_and_reading():
    # No power sensor: unknowable, never flagged.
    states = {}
    _cycles([(0, _idle(has_power_sensor=False, measured_amps=None))], states)
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS, _idle(has_power_sensor=False, measured_amps=None))], states)
    assert r.not_consuming == []
    # Power sensor dropout (None) is not a fault either.
    states2 = {}
    _cycles([(0, _idle(measured_amps=None))], states2)
    r2 = _cycles([(NOT_CONSUMING_GRACE_SECONDS, _idle(measured_amps=None))], states2)
    assert r2.not_consuming == []


def test_not_consuming_ignores_held_reading_during_power_dropout():
    # The shell holds the last reading (0 A) while the power sensor is
    # unavailable and marks it measured_live=False. That is a link outage,
    # not a charging failure: never flagged, and the timer is cleared.
    states = {}
    _cycles([(0, _idle())], states)                              # live 0 A: timer starts
    held = _idle(measured_amps=0.0, measured_live=False)
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS * 3, held)], states)
    assert r.active == ["a"] and r.not_consuming == []
    assert states["a"].not_consuming_since is None
    # Once the reading is live again the grace period starts over.
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS * 3 + 10, _idle())], states)
    assert r.not_consuming == []
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS * 4 + 10, _idle())], states)
    assert r.not_consuming == ["a"]


def test_not_consuming_ignores_unavailable_controlled_entity():
    # The switch itself is unavailable: EMS cannot have switched it on, so a
    # zero draw proves nothing. Never flagged, timer cleared.
    states = {}
    gone = _idle(entity_available=False)
    _cycles([(0, gone)], states)
    r = _cycles([(NOT_CONSUMING_GRACE_SECONDS * 2, gone)], states)
    assert r.active == ["a"] and r.not_consuming == []
    assert states["a"].not_consuming_since is None


def test_not_consuming_only_when_ems_switched_it_on():
    # partial_solar with no surplus: EMS keeps it OFF, so zero draw is expected.
    states = {}
    off = _idle(mode=MODE_PARTIAL_SOLAR)
    for offset in (0, NOT_CONSUMING_GRACE_SECONDS):
        r = optimize([off], states, excess_amps=-3.0, peak_amps=None,
                     energy=_energy(), now=T0 + timedelta(seconds=offset))
    assert r.active == [] and r.not_consuming == []
    assert states["a"].not_consuming_since is None
    # Unmanaged: left alone, never flagged, timer cleared.
    states2 = {"a": ApplianceState(not_consuming_since=T0 - GRACE)}
    r2 = optimize([_idle(mode=MODE_UNMANAGED)], states2, excess_amps=10.0, peak_amps=None,
                  energy=_energy(), now=T0)
    assert r2.not_consuming == []
    assert states2["a"].not_consuming_since is None


def test_not_consuming_pure_helper():
    st = ApplianceState()
    assert not_consuming(_idle(), st, active=True, now=T0) is False
    assert st.not_consuming_since == T0
    assert not_consuming(_idle(), st, active=True, now=T0 + GRACE) is True
    assert not_consuming(_idle(), st, active=False, now=T0 + GRACE) is False
    assert st.not_consuming_since is None


def test_partial_threshold_has_on_off_deadband():
    # partial_solar threshold gate carries the same 0.5 A deadband as the
    # min-amps gate: start only once the averaged excess clears the threshold
    # by ON_OFF_HYSTERESIS_AMPS, stay on down to the threshold itself.
    # Threshold 3 A. One-sample averaging and no time hysteresis so only the
    # amps gate decides; excess stays under min_amps so the instantaneous
    # min-amps gate never short-circuits the decision.
    app = _app(mode=MODE_PARTIAL_SOLAR, min_amps=6, partial_min_excess_amps=3.0,
               hysteresis_seconds=0, averaging_window_seconds=10)
    states = {}
    res = optimize([app], states, excess_amps=3.4, peak_amps=None,
                   energy=_energy(), now=T0)
    assert res.active == []
    res = optimize([app], states, excess_amps=3.5, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=10))
    assert res.active == ["a"]
    res = optimize([app], states, excess_amps=3.1, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=20))
    assert res.active == ["a"]
    res = optimize([app], states, excess_amps=2.9, peak_amps=None,
                   energy=_energy(), now=T0 + timedelta(seconds=30))
    assert res.active == []


# --- Proactive peak control (0.7): projected ceiling, lockout, ramp hold ----

# A 3.6 kW High limit at 230 V, the house of the 2026-11-03 evening.
HIGH_KW = 3.6
PEAK_A = HIGH_KW * 1000 / 230          # 15.65 A instantaneous ceiling
BASE_A = -3.0                          # ~0.7 kW base import (signed surplus)


def _proj(kw):
    """A projected ceiling (kW, as the demand side publishes it) in amps."""
    return kw * 1000 / 230


def _charger(**kw):
    base = dict(mode=MODE_FORCED, min_amps=6, max_amps=16, has_fixed_amps=True,
                fixed_amps_value=11.5, fixed_amps_hold_seconds=0, hysteresis_seconds=0)
    base.update(kw)
    return _app(**base)


def _running(last=11.5):
    return {"a": ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1),
                                last_fixed_amps=last, last_fixed_amps_change=T0 - timedelta(hours=1))}


def test_projected_ceiling_lowers_setpoint_before_the_gate():
    # Instantaneous budget: -3 + 15.65 = 12.65 A, room to spare.
    # But the quarter has over-consumed: the demand side projects that only
    # 2.1 kW = 9.13 A may be drawn from now on. The setpoint is cut to what
    # fits (9.13 - 3.0 base = 6.13 -> 6.0) at once; the appliance keeps
    # running (6.13 >= min 6), nothing is shed.
    app = _charger()
    states = _running()
    res = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                   energy=_energy(), now=T0 + timedelta(seconds=60),
                   proj_amps=_proj(2.1))
    assert res.active == ["a"]
    assert res.fixed_amps_commands == [SetFixedAmps("a", 6.0)]
    assert res.peak_limited == ["a"]
    assert states["a"].peak_cut_at == T0 + timedelta(seconds=60)
    assert states["a"].peak_gate_low_cycles == 0
    assert states["a"].peak_shed_quarter is None


def test_acting_on_an_appliance_that_draws_nothing_is_no_peak_action():
    # The same cut, on a charger whose car draws nothing: the setpoint still
    # comes down, but nothing is taken off the grid, so it is not reported
    # as a peak action and does not hold the High announcement (Ief,
    # 2026-12-12: a plug at 0 W shed about once an hour through a night).
    # A car that draws is reported as before.
    for measured, expected in ((0.0, []), (11.0, ["a"])):
        app = _charger(has_power_sensor=True, entity_on=True, measured_amps=measured)
        res = optimize([app], _running(), excess_amps=BASE_A, peak_amps=PEAK_A,
                       energy=_energy(), now=T0 + timedelta(seconds=60),
                       proj_amps=_proj(2.1))
        assert res.fixed_amps_commands and res.fixed_amps_commands[0].value < 7.0
        assert res.peak_limited == expected


def test_a_charger_whose_car_draws_nothing_is_kept_on_quietly():
    # Hogeheide, 2026-12-26 10:00: a full car at the Peblar, setpoint at its
    # 6 A minimum, beside a hob cycling between 0.9 and 2.2-3.1 kW. Each
    # swing above the High limit left less than 6 A and read `peak_keep`,
    # each swing back the mode's reason: a new reason every 10 to 30 s for
    # an hour, for a car that drew nothing. As for an on/off plug (above):
    # with room in the quarter it stays on with its mode's reason.
    def decide(measured, proj_kw):
        app = _charger(has_power_sensor=True, entity_on=True,
                       measured_amps=measured, fixed_amps_value=6.0)
        return optimize([app], _running(last=6.0), excess_amps=-11.0,
                        peak_amps=PEAK_A, energy=_energy(),
                        now=T0 + timedelta(seconds=300), proj_amps=_proj(proj_kw))

    # -11 + 15.65 = 4.65 A under the High limit: the 6 A minimum does not
    # fit now, the quarter has room for it.
    r = decide(0.0, 6.0)
    assert r.active == ["a"]
    assert r.decisions[0].reason == "forced"
    assert r.peak_limited == []
    # A car that draws is kept on for the quarter's room, and says so.
    r = decide(6.0, 6.0)
    assert r.decisions[0].reason == "peak_keep"
    assert r.peak_limited == ["a"]
    # No room in the quarter for the minimum: still said, drawing or not.
    assert decide(0.0, 3.0).decisions[0].reason == "peak_shed_deferred"
    assert decide(0.0, 2.2).decisions[0].reason == "peak_shed_pending"


def test_looser_projection_ramps_a_running_charger_in_capped_steps():
    # A quiet quarter: the projection would allow 9.3 kW. Without it the High
    # ceiling gives -3 + 15.65 = 12.65 -> 12.0 A; with it the charger may go
    # to its maximum, in steps of FIXED_AMPS_MAX_STEP_UP.
    app = _charger()
    without = optimize([app], _running(), excess_amps=BASE_A, peak_amps=PEAK_A,
                       energy=_energy(), now=T0)
    assert without.fixed_amps_commands == [SetFixedAmps("a", 12.0)]
    with_ = optimize([app], _running(), excess_amps=BASE_A, peak_amps=PEAK_A,
                     energy=_energy(), now=T0 + timedelta(seconds=60),
                     proj_amps=_proj(9.3))
    assert with_.fixed_amps_commands == [SetFixedAmps("a", 11.5 + FIXED_AMPS_MAX_STEP_UP)]
    assert with_.active == without.active == ["a"]
    assert with_.peak_limited == []


def test_grid_ramp_up_uses_the_short_ramp_interval():
    # Forced mode, 120 s write window, last write 40 s ago: the next 2 A step
    # goes out after FIXED_AMPS_RAMP_UP_SECONDS, not after the full window.
    app = _charger(fixed_amps_hold_seconds=120, fixed_amps_value=8.0)
    states = _running(last=8.0)
    states["a"].last_fixed_amps_change = T0 - timedelta(seconds=20)
    r = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                 energy=_energy(), now=T0)
    assert r.fixed_amps_commands == []
    r = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                 energy=_energy(), now=T0 + timedelta(seconds=10))
    assert r.fixed_amps_commands == [SetFixedAmps("a", 10.0)]


def test_solar_ramp_up_keeps_the_write_window():
    app = _charger(mode=MODE_FULL_SOLAR, fixed_amps_hold_seconds=120, fixed_amps_value=8.0)
    states = _running(last=8.0)
    states["a"].last_fixed_amps_change = T0 - timedelta(seconds=40)
    r = optimize([app], states, excess_amps=12.0, peak_amps=PEAK_A,
                 energy=_energy(), now=T0)
    assert r.active == ["a"] and r.fixed_amps_commands == []


def test_planned_setpoint_ignores_a_burst_and_follows_a_load_that_stays():
    # A running charger on grid power is planned on the median surplus of
    # the last three minutes, as long as it can still make up for what this
    # cycle shows. 8 A setpoint, usual surplus -3 A: budget 12.65 A.
    app = _charger(fixed_amps_value=8.0)
    states = _running(last=8.0)
    for _ in range(18):
        record_excess([app], states, -3.0)
    r = optimize([app], states, excess_amps=-3.0, peak_amps=PEAK_A,
                 energy=_energy(), now=T0)
    assert r.fixed_amps_commands == [SetFixedAmps("a", 10.0)]   # +2 A per write
    # A burst: the house draws 4 A more for three cycles. The median has not
    # moved, so neither does the setpoint (the instantaneous budget, 8.65 A,
    # would have cut it).
    for i in range(3):
        record_excess([app], states, -7.0)
        r = optimize([_charger(fixed_amps_value=10.0)], states, excess_amps=-7.0,
                     peak_amps=PEAK_A, energy=_energy(),
                     now=T0 + timedelta(seconds=40 + 10 * i))
        assert all(c.value >= 10.0 for c in r.fixed_amps_commands)
    # It stays: once it has lasted half the window the median is the new
    # level and the setpoint follows, in one write.
    for _ in range(7):
        record_excess([app], states, -7.0)
    setpoint = states["a"].last_fixed_amps
    r = optimize([_charger(fixed_amps_value=setpoint)], states, excess_amps=-7.0,
                 peak_amps=PEAK_A, energy=_energy(), now=T0 + timedelta(seconds=200))
    assert r.fixed_amps_commands == [SetFixedAmps("a", 8.5)]


def test_setpoint_is_cut_at_once_when_the_quarter_cannot_wait():
    # Late in the quarter with the projection nearly used up: running on for
    # another guard period would end over the limit, so this cycle's reading
    # decides and the cut is written now, whatever the median says.
    app = _charger(fixed_amps_value=12.0)
    states = _running(last=12.0)
    for _ in range(18):
        record_excess([app], states, -3.0)
    record_excess([app], states, -8.0)
    r = optimize([app], states, excess_amps=-8.0, peak_amps=PEAK_A,
                 energy=_energy(), now=T_LATE, proj_amps=_proj(3.2))
    # 3.2 kW = 13.9 A projected, less the 8 A the house draws: 5.9 -> min.
    assert r.fixed_amps_commands == [SetFixedAmps("a", 6.0)]


def _full_car(**kw):
    base = dict(fixed_amps_value=11.5, entity_on=True, has_power_sensor=True,
                measured_amps=0.0, soc=100.0)
    base.update(kw)
    return _charger(**base)


def test_idle_car_setpoint_does_not_rise():
    # Car drawing nothing (full: hogeheide 2026-12-10 02:46-07:00 local; no
    # charge card: 2026-12-11 from 18:22 local, SoC 3 %): the budget has room
    # to spare at the start of a quarter, and before this the setpoint went
    # up with it and was cut at the boundary, every quarter. Now it is not
    # raised, whatever the SoC, and the gap learnt while tapering is dropped.
    for soc in (100.0, 61.0, 3.0, None):
        states = _running(last=11.5)
        states["a"].setpoint_gap = 2.0
        app = _full_car(soc=soc)
        for _ in range(18):
            record_excess([app], states, BASE_A + 11.5)
        r = optimize([app], states, excess_amps=BASE_A + 11.5, peak_amps=PEAK_A,
                     energy=_energy(), now=T0 + timedelta(seconds=300))
        assert r.active == ["a"]
        assert r.fixed_amps_commands == []
        assert states["a"].setpoint_gap == 0.0


def test_idle_car_setpoint_may_come_down():
    # Late in a quarter with the budget used up the setpoint of an idle car
    # is still lowered: a car that starts drawing then starts no higher
    # than the budget allows.
    states = _running(last=11.5)
    app = _full_car()
    for _ in range(18):
        record_excess([app], states, BASE_A + 11.5)
    r = optimize([app], states, excess_amps=BASE_A + 11.5, peak_amps=PEAK_A,
                 energy=_energy(), now=T_LATE, proj_amps=_proj(2.0))
    assert all(c.value <= 11.5 for c in r.fixed_amps_commands)


def test_full_car_that_draws_again_is_steered():
    # The same full car waking up (preconditioning, 10 A) with the quarter
    # nearly used up: it is steered as usual, the cut is written at once.
    states = _running(last=11.5)
    app = _full_car(measured_amps=10.0)
    for _ in range(18):
        record_excess([app], states, BASE_A + 1.5)
    r = optimize([app], states, excess_amps=BASE_A + 1.5, peak_amps=PEAK_A,
                 energy=_energy(), now=T_LATE, proj_amps=_proj(2.0))
    assert r.fixed_amps_commands and r.fixed_amps_commands[0].value < 11.5


def test_drawing_car_setpoint_still_rises():
    # A car that draws is steered up after the room as before.
    states = _running(last=11.5)
    app = _full_car(soc=80.0, measured_amps=11.0)
    for _ in range(18):
        record_excess([app], states, BASE_A + 11.5)
    r = optimize([app], states, excess_amps=BASE_A + 11.5, peak_amps=PEAK_A,
                 energy=_energy(), now=T0 + timedelta(seconds=300))
    assert r.fixed_amps_commands and r.fixed_amps_commands[0].value > 11.5


def _steady_quarter(aim_safety=None, gap=0.0, quarters=1, shed_safety=0.2, base_kw=0.7):
    """Closed loop, 10 s cycles: a forced charger on a steady base load.

    The charger draws ``gap`` amps less than its setpoint (never under what
    it draws at min) and its power sensor shows that. ``base_kw`` may be a
    function of the seconds since the start. Returns per quarter
    ``(final kW, worst estimate kW, setpoint writes, lowest setpoint)``.
    """
    from ems_core.demand import compute_demand
    volt = 230.0
    month_max = HIGH_KW + 0.3
    states = _running(last=6.0)
    setpoint, out = 6.0, []
    base_at = base_kw if callable(base_kw) else (lambda _t: base_kw)

    def car(sp):
        return max(sp - gap, 0.0)

    for q in range(quarters):
        energy_kws, worst, writes, lowest = 0.0, 0.0, 0, setpoint
        for sec in range(0, 900, 10):
            base_kw = base_at(q * 900 + sec)
            draw_kw = base_kw + car(setpoint) * volt / 1000
            d = compute_demand(
                current_so_far=energy_kws / 900, power_consumed=draw_kw,
                month_max_src=month_max, minimal=0.0, high_safety=0.3,
                crit_safety=0.2, seconds_done=sec, minute_in_quarter=sec // 60,
                high_on=False, critical_on=False, shed_safety=shed_safety,
                aim_safety=aim_safety, sheddable_on=True,
            )
            worst = max(worst, d.estimate)
            amps = lambda kw: None if kw is None else kw * 1000 / volt
            extra = {} if aim_safety is None else dict(
                aim_amps=amps(d.aim_ceiling), high_proj_amps=amps(d.high_ceiling))
            app = _charger(fixed_amps_value=setpoint, measured_amps=car(setpoint),
                           entity_on=True, has_power_sensor=True, fixed_amps_step=0.1)
            excess = -base_kw * 1000 / volt
            record_excess([app], states, excess)
            r = optimize([app], states, excess_amps=excess,
                         peak_amps=PEAK_A, energy=_energy(),
                         now=T0 + timedelta(seconds=q * 900 + sec),
                         proj_amps=amps(d.projected_ceiling), **extra)
            assert r.active == ["a"]
            if r.fixed_amps_commands:
                setpoint = r.fixed_amps_commands[0].value
                writes += 1
            lowest = min(lowest, setpoint)
            energy_kws += (base_kw + car(setpoint) * volt / 1000) * 10
        out.append((energy_kws / 900, worst, writes, lowest))
    return out


def test_steady_forced_quarter_without_an_aim_ends_at_the_shed_limit():
    # No aim limit given (an old recording, a caller that has none): the
    # setpoint steers on the shed projection, as an on/off appliance is
    # judged, and the estimate stays under High all quarter.
    (final, worst, _, _), = _steady_quarter()
    assert worst < HIGH_KW
    assert abs(final - (HIGH_KW - 0.2)) < 0.05


def test_steady_forced_quarters_end_at_the_aim_limit_under_high():
    # With the aim limit 0.1 kW under High the quarters end there: over the
    # shed limit (a charger above its minimum is its own reserve), under
    # High. The first quarter starts from 6 A, so judge the ones after it.
    quarters = _steady_quarter(aim_safety=0.1, quarters=3)
    for final, _, writes, _ in quarters[1:]:
        assert abs(final - (HIGH_KW - 0.1)) < 0.05
        assert final < HIGH_KW
        assert writes <= 3
    # Once it is steady the estimate never reaches High either.
    assert quarters[-1][1] < HIGH_KW


def test_a_charger_drawing_under_its_setpoint_still_ends_at_the_aim():
    # The charger draws 1.2 A less than it is allowed (hogeheide,
    # 2026-12-09: 11.3 A at a 12.5 A limit). Uncorrected that is 0.28 kW
    # left unused all quarter, the projection piling it up and the setpoint
    # creeping after it. With the gap learned the quarter ends at the aim
    # and the setpoint stands still: a handful of writes, not one every
    # other cycle.
    quarters = _steady_quarter(aim_safety=0.1, gap=1.2, quarters=3)
    for final, _, writes, _ in quarters[1:]:
        assert abs(final - (HIGH_KW - 0.1)) < 0.05
        assert final < HIGH_KW
        assert writes <= 3


def _base_with(extra_kw, start, end):
    """A 0.7 kW base load with ``extra_kw`` on top in [start, end) seconds."""
    return lambda t: 0.7 + (extra_kw if start <= t < end else 0.0)


def test_a_kettle_is_absorbed_instead_of_chased():
    # Third quarter, steady at about 12 A; a 2 kW kettle runs for a minute
    # from 5:00. Taken out of the setpoint at once and in full that is a cut
    # to the minimum, a hold and a climb back (hogeheide, 2026-12-09 22:11:
    # 13.9 -> 11.6 A, three writes to recover). Planned on the median, the
    # setpoint does not follow the kettle at all; it gives the kettle's
    # energy back over the rest of the quarter, which is under 1 A, and the
    # quarter still ends at the aim.
    start = 2 * 900 + 300
    quarters = _steady_quarter(aim_safety=0.1, gap=1.2, quarters=3,
                               base_kw=_base_with(2.0, start, start + 60))
    final, _, writes, lowest = quarters[-1]
    assert final < HIGH_KW
    assert abs(final - (HIGH_KW - 0.1)) < 0.05
    assert lowest >= 12.0
    assert writes <= 4


def test_a_load_that_stays_is_followed_down():
    # An oven instead: 1.5 kW from 5:00 to the end of the quarter. After
    # half the window the median is the new level and the setpoint goes down
    # to what is left; the quarter ends under High.
    start = 2 * 900 + 300
    quarters = _steady_quarter(aim_safety=0.1, gap=1.2, quarters=3,
                               base_kw=_base_with(1.5, start, 3 * 900))
    final, _, _, lowest = quarters[-1]
    assert final < HIGH_KW
    assert lowest < 9.0


def test_a_late_step_is_cut_at_once():
    # 1.5 kW from 13:00: two minutes at the planned current would end the
    # quarter over High, and there is no time left to plan it away. The
    # appliance can no longer wait, the current cycle decides, and the
    # quarter ends under High.
    start = 2 * 900 + 780
    quarters = _steady_quarter(aim_safety=0.1, gap=1.2, quarters=3,
                               base_kw=_base_with(1.5, start, 3 * 900))
    final, _, _, lowest = quarters[-1]
    assert final < HIGH_KW
    assert lowest <= 8.0


def test_setpoint_gap_is_capped_for_a_car_that_holds_back():
    # The car takes 8 A whatever it is offered (its own limit, a nearly full
    # battery). That is not the charger's gap: the learned gap stops at the
    # cap, so the setpoint can end that much over the budget (-3 + 15.65 =
    # 12.65 A) and no further. It does not get there: a car that far under
    # its setpoint is not raised after a minute (SETPOINT_HOLD_BACK_SECONDS).
    states = _running(last=12.0)
    setpoint = 12.0
    for i in range(60):
        app = _charger(fixed_amps_value=setpoint, measured_amps=8.0, entity_on=True,
                       has_power_sensor=True)
        r = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                     energy=_energy(), now=T0 + timedelta(seconds=10 * i))
        if r.fixed_amps_commands:
            setpoint = r.fixed_amps_commands[0].value
    assert abs(states["a"].setpoint_gap - SETPOINT_GAP_MAX_AMPS) < 0.01
    assert 12.0 <= setpoint <= 12.65 + SETPOINT_GAP_MAX_AMPS
    assert states["a"].holding_back_since is not None


def test_setpoint_gap_waits_for_the_reading_to_follow_a_write():
    # Just after a write the power sensor still shows the old draw: that
    # difference is lag, not a gap, and is not learned.
    app = _charger(fixed_amps_value=12.0, measured_amps=8.0, entity_on=True,
                   has_power_sensor=True)
    states = _running(last=12.0)
    states["a"].last_fixed_amps_change = T0 - timedelta(seconds=10)
    optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
             energy=_energy(), now=T0)
    assert states["a"].setpoint_gap == 0.0


def test_throttlable_appliance_is_kept_on_against_the_high_limit():
    # Steered to the aim limit, the quarter runs over the shed limit by
    # design, and late in it the shed projection has nothing left (0.2 kW).
    # A charger above its minimum is not throttled or shed for that: it is
    # judged on the projection to the High limit (2.6 kW), which has room.
    app = _charger(fixed_amps_value=8.0, measured_amps=8.0, entity_on=True)
    states = _running(last=8.0)
    r = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                 energy=_energy(), now=T0 + timedelta(seconds=600),
                 proj_amps=_proj(0.2), aim_amps=_proj(2.53), high_proj_amps=_proj(2.6))
    assert r.active == ["a"]
    assert r.decisions[0].reason == "peak_limited"
    # 2.53 kW = 11.0 A aim, less 3 A base: 8.0 A. No write.
    assert r.fixed_amps_commands == []


def test_on_off_appliance_keeps_the_shed_limit():
    # The same quarter for a plug without a setpoint: nothing to lower, so
    # the shed limit still decides, and it has no room.
    states = {}
    plug = _running_plug(states, measured_amps=8.0)
    r = optimize([plug], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                 energy=_energy(), now=T_LATE,
                 proj_amps=_proj(0.2), aim_amps=_proj(2.53), high_proj_amps=_proj(2.6))
    assert r.decisions[0].reason in ("peak_shed_pending", "peak_shed")


def test_projected_shed_locks_out_until_next_quarter():
    # A 0.3 kW = 1.3 A projected ceiling minus 3 A base: nothing fits.
    # Throttled to min first (one cycle), then through the grace cycles,
    # then shed and locked out for the quarter (T0 is 08:00:00, so the
    # quarter runs to 08:15).
    app = _charger()
    states = _running()
    for i in range(PEAK_GATE_SHED_CYCLES):
        res = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                       energy=_energy(), now=T0 + timedelta(seconds=60 + 10 * i),
                       proj_amps=_proj(0.3))
        assert res.active == ["a"]
        assert res.peak_limited == ["a"]
        if i == 0:
            assert res.fixed_amps_commands == [SetFixedAmps("a", 6.0)]
    t_shed = T0 + timedelta(seconds=60 + 10 * PEAK_GATE_SHED_CYCLES)
    res = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                   energy=_energy(), now=t_shed, proj_amps=_proj(0.3))
    assert res.active == []
    assert res.peak_limited == ["a"]
    assert states["a"].peak_shed_quarter == quarter_id(T0)
    # Same quarter, generous budget (a load switched off, hysteresis long
    # expired): still off. This is the restart-into-the-same-projection case.
    app_off = _charger(entity_on=False)
    res = optimize([app_off], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                   energy=_energy(), now=t_shed + timedelta(seconds=600), proj_amps=_proj(9.0))
    assert res.active == []
    assert states["a"].peak_shed_quarter == quarter_id(T0)
    # Next quarter: the lockout clears and it restarts on the first cycle
    # with room.
    res = optimize([app_off], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                   energy=_energy(), now=t_shed + timedelta(seconds=900), proj_amps=_proj(9.0))
    assert res.active == ["a"]
    assert states["a"].peak_shed_quarter is None


def test_peak_cut_does_not_wait_for_the_write_window():
    # A base-load step with the charger at 11.5 A, written 40 s ago on a
    # 120 s window: budget -8 + 15.65 = 7.65 A. The cut for the grid ceiling
    # goes out at once instead of two minutes later.
    app = _charger(fixed_amps_hold_seconds=120)
    states = _running()
    states["a"].last_fixed_amps_change = T0 - timedelta(seconds=40)
    res = optimize([app], states, excess_amps=-8.0, peak_amps=PEAK_A,
                   energy=_energy(), now=T0)
    assert res.fixed_amps_commands == [SetFixedAmps("a", 7.5)]
    assert res.peak_limited == ["a"]


def test_peak_cut_waits_out_the_settle_time_after_a_write():
    # Right after a write the charger's own power sensor lags the meter and
    # the budget reads short for a cycle: no cut inside the settle time.
    app = _charger(fixed_amps_hold_seconds=120)
    states = _running()
    states["a"].last_fixed_amps_change = T0 - timedelta(seconds=10)
    res = optimize([app], states, excess_amps=-8.0, peak_amps=PEAK_A,
                   energy=_energy(), now=T0)
    assert res.fixed_amps_commands == []
    res = optimize([app], states, excess_amps=-8.0, peak_amps=PEAK_A,
                   energy=_energy(), now=T0 + timedelta(seconds=10))
    assert res.fixed_amps_commands == [SetFixedAmps("a", 7.5)]


def test_solar_setpoint_reduction_still_waits_for_the_write_window():
    # A cloud, not the peak: a solar mode's setpoint follows the surplus and
    # keeps its anti-saw window in both directions.
    app = _charger(mode=MODE_FULL_SOLAR, fixed_amps_hold_seconds=120)
    states = _running()
    states["a"].last_fixed_amps_change = T0 - timedelta(seconds=40)
    res = optimize([app], states, excess_amps=8.0, peak_amps=PEAK_A,
                   energy=_energy(), now=T0)
    assert res.active == ["a"]
    assert res.fixed_amps_commands == []


def test_charger_above_min_is_throttled_not_shed():
    # The shed is judged on min_amps, the draw the charger is being brought
    # down to, not on the 11.5 A it still draws: however long the budget is
    # short, a setpoint above min is answered with the cut, never the shed.
    # Back at 7 A after the cut the budget (-9 + 15.65 = 6.65 A) covers min.
    app = _charger(fixed_amps_hold_seconds=120, entity_on=True, measured_amps=11.5)
    states = _running()
    res = optimize([app], states, excess_amps=-11.0, peak_amps=PEAK_A,
                   energy=_energy(), now=T_LATE)
    assert res.active == ["a"]
    assert res.fixed_amps_commands == [SetFixedAmps("a", 6.0)]
    assert states["a"].peak_gate_low_cycles == 0
    app = _charger(fixed_amps_hold_seconds=120, fixed_amps_value=6.0,
                   entity_on=True, measured_amps=6.0)
    for i in range(1, PEAK_GATE_SHED_CYCLES + 2):
        res = optimize([app], states, excess_amps=-9.0, peak_amps=PEAK_A,
                       energy=_energy(), now=T_LATE + timedelta(seconds=10 * i))
        assert res.active == ["a"]
    assert states["a"].peak_shed_quarter is None


def test_setpoint_within_the_deadband_of_min_is_shed_normally():
    # Ief, 2026-12-06 13:16: a 9.1 A setpoint on a 9 A minimum. The quantiser
    # holds it (within half a step of min), so "throttle to min first" would
    # never finish and the charger was never shed. It counts as at min: the
    # debounce runs and the shed follows.
    app = _charger(min_amps=9, max_amps=16, fixed_amps_value=9.1, fixed_amps_step=0.5,
                   fixed_amps_hold_seconds=120, entity_on=True, measured_amps=9.0)
    states = _running(last=9.1)
    for i in range(PEAK_GATE_SHED_CYCLES):
        res = optimize([app], states, excess_amps=-14.0, peak_amps=PEAK_A,
                       energy=_energy(), now=T_LATE + timedelta(seconds=10 * i))
    assert res.active == []
    assert states["a"].peak_shed_quarter == quarter_id(T_LATE)


def test_grid_cut_holds_ramp_up_then_ramps_in_steps():
    # A 1.2 kW base-load step: budget -8 + 15.65 = 7.65 A -> cut 11.5 -> 7.5
    # at once (ramp-down is never damped). The load goes away 10 s later but
    # the setpoint stays put for PEAK_CUT_HOLD_SECONDS, then climbs by at most
    # FIXED_AMPS_MAX_STEP_UP per write.
    app = _charger()
    states = _running()
    r = optimize([app], states, excess_amps=-8.0, peak_amps=PEAK_A, energy=_energy(), now=T0)
    assert r.fixed_amps_commands == [SetFixedAmps("a", 7.5)]
    assert r.peak_limited == ["a"]
    assert states["a"].peak_cut_at == T0
    # (the entity follows each write; a lagging one would be re-asserted)
    r = optimize([_charger(fixed_amps_value=7.5)], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                 energy=_energy(), now=T0 + timedelta(seconds=10))
    assert r.active == ["a"] and r.fixed_amps_commands == []
    assert r.peak_limited == []
    t = T0 + timedelta(seconds=PEAK_CUT_HOLD_SECONDS)
    r = optimize([_charger(fixed_amps_value=7.5)], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                 energy=_energy(), now=t)
    assert r.fixed_amps_commands == [SetFixedAmps("a", 7.5 + FIXED_AMPS_MAX_STEP_UP)]
    r = optimize([_charger(fixed_amps_value=9.5)], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                 energy=_energy(), now=t + timedelta(seconds=10))
    assert r.fixed_amps_commands == [SetFixedAmps("a", 7.5 + 2 * FIXED_AMPS_MAX_STEP_UP)]
    # 12.65 A budget quantises down with the half-step deadband to 12.0, and
    # holds there (12.65 is inside the [11.75, 12.75) band of 12.0).
    r = optimize([_charger(fixed_amps_value=11.5)], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                 energy=_energy(), now=t + timedelta(seconds=20))
    assert r.fixed_amps_commands == [SetFixedAmps("a", 12.0)]
    r = optimize([_charger(fixed_amps_value=12.0)], states, excess_amps=BASE_A,
                 peak_amps=PEAK_A, energy=_energy(), now=t + timedelta(seconds=30))
    assert r.fixed_amps_commands == []


def test_cut_hold_still_reasserts_a_drifted_entity():
    # During the hold an upward move is clamped, but an entity that was
    # changed by hand is still written back to the held setpoint.
    app = _charger()
    states = _running()
    optimize([app], states, excess_amps=-8.0, peak_amps=PEAK_A, energy=_energy(), now=T0)
    drifted = _charger(fixed_amps_value=16.0)
    r = optimize([drifted], states, excess_amps=BASE_A, peak_amps=PEAK_A, energy=_energy(),
                 now=T0 + timedelta(seconds=10))
    assert r.fixed_amps_commands == [SetFixedAmps("a", 7.5)]


def test_ramp_cap_only_with_the_demand_feature():
    # No instantaneous ceiling (no demand feature): a forced appliance on a
    # growing surplus may jump straight to what the budget allows.
    app = _charger()
    states = _running(last=6.0)
    r = optimize([app], states, excess_amps=12.0, peak_amps=None, energy=_energy(), now=T0)
    assert r.fixed_amps_commands == [SetFixedAmps("a", 11.5)]


def test_solar_funded_reduction_is_not_a_grid_cut():
    # partial_solar on a 12 A surplus at 11.5 A; a cloud drops the surplus to
    # 8 A. The setpoint follows the sun down, nothing was imported: no hold.
    app = _charger(mode=MODE_PARTIAL_SOLAR, partial_min_excess_amps=0)
    states = _running()
    states["a"].excess_history.extend([12.0] * 6)
    r = optimize([app], states, excess_amps=8.0, peak_amps=PEAK_A, energy=_energy(), now=T0)
    assert r.active == ["a"]
    assert r.fixed_amps_commands and r.fixed_amps_commands[0].value < 11.5
    assert states["a"].peak_cut_at is None
    assert r.peak_limited == []


def test_critical_shed_sets_lockout_and_cut_hold():
    throttled = _charger(name="t", entity_on=True, fixed_amps_value=12.0)
    at_min = _charger(name="m", entity_on=True, fixed_amps_value=6.0)
    states = {"t": ApplianceState(is_on=True), "m": ApplianceState(is_on=True)}
    res = critical_shed([throttled, at_min], states, T0)
    assert res.kept == ["t"]
    assert states["t"].peak_cut_at == T0 and states["t"].peak_shed_quarter is None
    assert states["m"].peak_shed_quarter == quarter_id(T0) and not states["m"].is_on
    # The shed one stays off for the rest of the quarter even with room.
    off = _charger(name="m", entity_on=False)
    r = optimize([off], states, excess_amps=BASE_A, peak_amps=PEAK_A, energy=_energy(),
                 now=T0 + timedelta(seconds=300), proj_amps=_proj(9.0))
    assert r.active == []


def test_lockout_is_cleared_by_a_quarter_change_even_while_on():
    # Adopted at a restart with the appliance physically on and a lockout
    # from an earlier quarter: the stale lockout clears, control is normal.
    app = _charger()
    states = _running()
    states["a"].peak_shed_quarter = quarter_id(T0) - 1
    r = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A, energy=_energy(),
                 now=T0, proj_amps=_proj(9.0))
    assert r.active == ["a"]
    assert states["a"].peak_shed_quarter is None


# ---- two appliances sharing the quarter --------------------------------------

def _shared_quarters(high_kw, specs, quarters=3, base_kw=0.7, gap=1.4):
    """Closed loop, 10 s cycles: several forced appliances on one connection.

    ``specs`` are dicts with ``name``, ``priority``, ``throttle`` (a charger
    with a setpoint, 6-16 A, drawing ``gap`` under it) or not (an 8 A plug),
    and optionally ``on`` (False: starts off). ``base_kw`` may be a function
    of the seconds since the start. The limits: aim ``high_kw - 0.1``, shed
    ``high_kw - 0.2``. Returns per quarter ``{"end": kW, name: {...}}`` with
    per appliance ``writes``, ``switches``, ``on`` (at the end) and ``low`` /
    ``high`` (setpoint range while on).
    """
    from ems_core.demand import compute_demand
    volt = 230.0
    base_at = base_kw if callable(base_kw) else (lambda _t: base_kw)
    states, setpoint, on = {}, {}, {}
    for spec in specs:
        name = spec["name"]
        on[name] = spec.get("on", True)
        setpoint[name] = 6.0
        states[name] = ApplianceState(
            is_on=on[name], last_change=T0 - timedelta(hours=1),
            last_fixed_amps=6.0 if spec["throttle"] and on[name] else None,
            last_fixed_amps_change=T0 - timedelta(hours=1))

    def draw(spec):
        if not on[spec["name"]]:
            return 0.0
        return max(setpoint[spec["name"]] - gap, 0.0) if spec["throttle"] else 8.0

    def amps(kw):
        return None if kw is None else kw * 1000 / volt

    out = []
    for q in range(quarters):
        energy_kws = 0.0
        stats = {s["name"]: dict(writes=0, switches=0, low=99.0, high=0.0) for s in specs}
        for sec in range(0, 900, 10):
            t = q * 900 + sec
            base = base_at(t)
            total = base + sum(draw(s) for s in specs) * volt / 1000
            d = compute_demand(
                current_so_far=energy_kws / 900, power_consumed=total,
                month_max_src=high_kw + 0.3, minimal=0.0, high_safety=0.3,
                crit_safety=0.2, seconds_done=sec, minute_in_quarter=sec // 60,
                high_on=False, critical_on=False, shed_safety=0.2,
                aim_safety=0.1, sheddable_on=True,
            )
            apps = [
                _app(name=s["name"], priority=s["priority"], mode=MODE_FORCED,
                     min_amps=6 if s["throttle"] else 8,
                     max_amps=16 if s["throttle"] else 8,
                     has_fixed_amps=s["throttle"],
                     fixed_amps_value=setpoint[s["name"]] if s["throttle"] else None,
                     fixed_amps_hold_seconds=0, hysteresis_seconds=0,
                     measured_amps=draw(s), entity_on=on[s["name"]],
                     has_power_sensor=True, fixed_amps_step=0.1)
                for s in specs
            ]
            excess = -base * 1000 / volt
            record_excess(apps, states, excess)
            r = optimize(apps, states, excess_amps=excess, peak_amps=amps(high_kw),
                         energy=_energy(), now=T0 + timedelta(seconds=t),
                         proj_amps=amps(d.projected_ceiling),
                         aim_amps=amps(d.aim_ceiling),
                         high_proj_amps=amps(d.high_ceiling))
            for cmd in r.fixed_amps_commands:
                setpoint[cmd.uid] = cmd.value
                stats[cmd.uid]["writes"] += 1
            for s in specs:
                name = s["name"]
                now_on = name in r.active
                stats[name]["switches"] += now_on != on[name]
                on[name] = now_on
                if now_on and s["throttle"]:
                    stats[name]["low"] = min(stats[name]["low"], setpoint[name])
                    stats[name]["high"] = max(stats[name]["high"], setpoint[name])
            energy_kws += (base + sum(draw(s) for s in specs) * volt / 1000) * 10
        for name in stats:
            stats[name]["on"] = on[name]
        out.append({"end": energy_kws / 900, **stats})
    return out


def _car(name, priority, **kw):
    return dict(name=name, priority=priority, throttle=True, **kw)


def _plug8(name, priority, **kw):
    return dict(name=name, priority=priority, throttle=False, **kw)


def test_two_chargers_share_when_the_first_cannot_have_it_all():
    # 5.0 kW High, 0.7 kW house: 18.7 A of room. The first charger alone
    # would take 16 and leave 2.7 — under the second's minimum. It leaves
    # the second its minimum instead and both charge, at the aim limit.
    quarters = _shared_quarters(5.0, [_car("a", 1), _car("b", 2)])
    for q in quarters:
        assert q["a"]["switches"] == q["b"]["switches"] == 0
        assert q["a"]["on"] and q["b"]["on"]
        assert abs(q["end"] - 4.9) < 0.06
    last = quarters[-1]
    assert last["a"]["low"] > last["b"]["high"]     # the first has the rest
    assert last["a"]["writes"] + last["b"]["writes"] <= 3


def test_second_charger_takes_what_the_first_leaves_at_its_maximum():
    quarters = _shared_quarters(6.5, [_car("a", 1), _car("b", 2)])
    last = quarters[-1]
    assert last["a"]["low"] == 16.0
    assert abs(last["end"] - 6.4) < 0.06


def test_first_charger_makes_room_for_a_second_that_plugs_in():
    quarters = _shared_quarters(5.0, [_car("a", 1), _car("b", 2, on=False)])
    assert quarters[0]["b"]["switches"] == 1 and quarters[0]["b"]["on"]
    assert quarters[0]["a"]["switches"] == 0
    for q in quarters[1:]:
        assert q["a"]["switches"] == q["b"]["switches"] == 0
        assert abs(q["end"] - 4.9) < 0.06


def test_lower_priority_charger_goes_first_when_two_minimums_do_not_fit():
    # 3.2 kW High: 10.9 A of room, two minimums need 12.
    quarters = _shared_quarters(3.2, [_car("a", 1), _car("b", 2)], gap=0.0)
    assert not quarters[0]["b"]["on"]
    for q in quarters:
        assert q["a"]["on"] and q["a"]["switches"] == 0
        assert q["end"] < 3.2
    assert sum(q["b"]["switches"] for q in quarters) == 1   # shed, not restarted


def test_plug_ahead_of_a_charger_is_not_shed_for_it():
    # The charger steers to the limit the plug is judged on. Steering to the
    # aim limit above it had the plug shed every quarter while the charger,
    # after it in priority, kept running.
    quarters = _shared_quarters(5.0, [_plug8("p", 1), _car("a", 2)])
    for q in quarters:
        assert q["p"]["on"] and q["p"]["switches"] == 0
        assert q["a"]["on"] and q["a"]["switches"] == 0
        assert 4.7 < q["end"] < 4.85            # the shed limit is 4.8


def test_charger_ahead_of_a_plug_leaves_it_its_draw():
    quarters = _shared_quarters(5.0, [_car("a", 1), _plug8("p", 2)])
    for q in quarters:
        assert q["p"]["on"] and q["p"]["switches"] == 0
        assert q["a"]["on"] and q["a"]["switches"] == 0
        assert 4.7 < q["end"] < 4.85


def test_charger_after_a_plug_is_shed_before_the_plug():
    # A load that stays (2.2 kW from minute 5): room for the plug and under
    # the charger's minimum. The charger goes, the plug stays.
    quarters = _shared_quarters(
        5.0, [_plug8("p", 1), _car("a", 2)], quarters=2,
        base_kw=lambda t: 0.7 if t < 300 else 2.2)
    assert quarters[0]["p"]["on"] and quarters[0]["p"]["switches"] == 0
    assert not quarters[0]["a"]["on"]
    assert quarters[0]["end"] < 5.0
    assert quarters[1]["p"]["on"] and quarters[1]["p"]["switches"] == 0


def test_two_chargers_ride_out_a_kettle_together():
    quarters = _shared_quarters(
        5.0, [_car("a", 1), _car("b", 2)], quarters=2,
        base_kw=lambda t: 0.7 + (2.0 if 300 <= t < 360 else 0.0))
    for q in quarters:
        assert q["a"]["switches"] == q["b"]["switches"] == 0
        assert q["end"] < 4.95


def test_second_charger_is_not_restarted_into_a_quarter_without_room():
    # A load that stays leaves room for one charger and a bit: the second is
    # shed, and it is not started again in the first minute of the next
    # quarter on the High limit alone (that ended quarters at 4.99 kW).
    quarters = _shared_quarters(
        5.0, [_car("a", 1), _car("b", 2)], quarters=3, gap=0.0,
        base_kw=lambda t: 0.7 if t < 300 else 2.2)
    assert sum(q["b"]["switches"] for q in quarters) == 1
    assert not quarters[-1]["b"]["on"]
    for q in quarters:
        assert q["a"]["on"] and q["a"]["switches"] == 0
        assert q["end"] < 4.96


# ---- two appliances sharing the surplus ---------------------------------------

def _solar_hour(surplus, modes=(MODE_FULL_SOLAR, MODE_FULL_SOLAR), on=(False, False),
                minutes=60):
    """Closed loop, 10 s cycles: two chargers (6-16 A) on a solar surplus.

    ``surplus`` is the surplus before the two draw anything, in amps (may be
    a function of the seconds since the start). No peak limit. Returns
    ``{"import": Ah, "export": Ah, "a": {...}, "b": {...}}`` with per
    appliance ``switches``, ``writes``, ``on`` (at the end) and ``amps`` (the
    last setpoint).
    """
    names = ["a", "b"]
    states = {
        n: ApplianceState(is_on=o, last_change=T0 - timedelta(hours=1),
                          last_fixed_amps=6.0 if o else None,
                          last_fixed_amps_change=T0 - timedelta(hours=1))
        for n, o in zip(names, on)
    }
    setpoint = {n: 6.0 for n in names}
    is_on = dict(zip(names, on))
    stats = {n: dict(switches=0, writes=0) for n in names}
    imported = exported = 0.0
    for sec in range(0, minutes * 60, 10):
        sun = surplus(sec) if callable(surplus) else surplus
        apps = [
            _app(name=n, priority=i + 1, mode=m, min_amps=6, max_amps=16,
                 has_fixed_amps=True, fixed_amps_value=setpoint[n],
                 measured_amps=setpoint[n] if is_on[n] else 0.0,
                 entity_on=is_on[n], has_power_sensor=True, fixed_amps_step=0.1)
            for i, (n, m) in enumerate(zip(names, modes))
        ]
        record_excess(apps, states, sun)
        r = optimize(apps, states, excess_amps=sun, peak_amps=None,
                     energy=_energy(solar_w=3000.0), now=T0 + timedelta(seconds=sec))
        for cmd in r.fixed_amps_commands:
            setpoint[cmd.uid] = cmd.value
            stats[cmd.uid]["writes"] += 1
        for n in names:
            now_on = n in r.active
            stats[n]["switches"] += now_on != is_on[n]
            is_on[n] = now_on
        net = sun - sum(setpoint[n] for n in names if is_on[n])
        imported += max(-net, 0.0) * 10 / 3600
        exported += max(net, 0.0) * 10 / 3600
    for n in names:
        stats[n].update(on=is_on[n], amps=setpoint[n])
    return {"import": imported, "export": exported, **stats}


def test_two_solar_chargers_share_the_surplus_minimum_first():
    # 14 A of sun: the first took it all and the second stayed off. Now the
    # first leaves the second its minimum; nothing is imported or exported.
    hour = _solar_hour(14.0)
    assert hour["a"]["on"] and hour["b"]["on"]
    assert hour["a"]["switches"] == hour["b"]["switches"] == 1
    assert hour["a"]["amps"] + hour["b"]["amps"] == pytest.approx(14.0, abs=0.11)
    assert hour["b"]["amps"] == pytest.approx(6.5, abs=0.11)
    assert hour["import"] < 0.01 and hour["export"] < 0.1


def test_second_solar_charger_uses_what_the_first_cannot():
    # 18 A: more than the first's 16 A, less than 16 + a minimum. 2 A went
    # to the grid; now both run.
    hour = _solar_hour(18.0)
    assert hour["a"]["on"] and hour["b"]["on"]
    assert hour["import"] < 0.01 and hour["export"] < 0.1


def test_full_solar_does_not_import_for_a_second_charger():
    # Both on, the sun covers one minimum and a bit. The second stayed on at
    # its minimum on imported power (its run condition looked at the surplus
    # of the whole house); it is the one that stops.
    hour = _solar_hour(10.0, on=(True, True))
    assert hour["a"]["on"] and hour["a"]["switches"] == 0
    assert not hour["b"]["on"] and hour["b"]["switches"] == 1
    # One hysteresis window (120 s) at 2 A short, nothing after.
    assert hour["import"] < 0.1


def test_second_solar_charger_does_not_start_into_the_first_ones_ramp():
    # The sun steps from 8 to 15 A. The first's setpoint follows after its
    # hold window; meanwhile the second saw 7 A free, started, and then ran
    # on imported power for the rest of the hour.
    hour = _solar_hour(lambda t: 8.0 if t < 600 else 15.0)
    assert hour["a"]["on"] and hour["b"]["on"]
    assert hour["import"] < 0.05


def test_partial_solar_shares_and_judges_the_second_on_its_own_share():
    both = (MODE_PARTIAL_SOLAR, MODE_PARTIAL_SOLAR)
    hour = _solar_hour(14.0, modes=both)
    assert hour["a"]["on"] and hour["b"]["on"]
    assert hour["import"] < 0.01
    # 9 A: one minimum, and 3 A beside it — under the second's 4 A threshold.
    hour = _solar_hour(9.0, modes=both)
    assert hour["a"]["on"] and not hour["b"]["on"]
    assert hour["import"] < 0.01


# ---- the quarter boundary, the meter's quarter, late cuts ----------------------

def test_ceilings_from_the_previous_quarter_are_not_acted_on():
    # Four seconds into a quarter the demand side's last word is still the
    # one from just before the boundary: 449 A "for the rest of the quarter".
    # Recorded at Hogeheide on every boundary: +2 A, cut back 20 s later.
    app = _charger(fixed_amps_value=12.8, measured_amps=11.4, entity_on=True,
                   has_power_sensor=True, fixed_amps_step=0.1)
    states = _running(last=12.8)
    res = optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                   energy=_energy(), now=T0 + timedelta(seconds=4),
                   proj_amps=449.0, aim_amps=514.0, high_proj_amps=580.0)
    assert res.active == ["a"]
    assert all(cmd.value <= 12.8 for cmd in res.fixed_amps_commands)


def test_late_lowering_that_changes_nothing_is_not_written():
    # Five seconds before the end the aim ceiling asks for 4 A less: that is
    # 0.02 A of quarter average. A minute earlier the same step is written.
    def run(seconds_before_end):
        app = _charger(fixed_amps_value=13.4, measured_amps=12.0, entity_on=True,
                       has_power_sensor=True, fixed_amps_step=0.1)
        states = _running(last=13.4)
        now = T0 + timedelta(seconds=900 - seconds_before_end)
        return optimize([app], states, excess_amps=BASE_A, peak_amps=PEAK_A,
                        energy=_energy(), now=now, proj_amps=8.0, aim_amps=11.5,
                        high_proj_amps=14.0).fixed_amps_commands
    assert run(5) == []
    late = run(120)
    assert late and late[0].value < 13.0


def test_one_reading_at_a_start_does_not_cut_to_the_minimum():
    # The car has just begun to draw: the grid meter shows it, its own power
    # sensor not yet, so for one cycle the house seems to draw 15 A. Three
    # minutes of history say 3 A.
    app = _charger(fixed_amps_value=12.5, measured_amps=0.0, entity_on=True,
                   has_power_sensor=True, fixed_amps_step=0.1)
    states = _running(last=12.5)
    for _ in range(18):
        record_excess([app], states, BASE_A)
    record_excess([app], states, -15.0)
    res = optimize([app], states, excess_amps=-15.0, peak_amps=PEAK_A,
                   energy=_energy(), now=T0 + timedelta(seconds=354),
                   proj_amps=22.4, aim_amps=23.1, high_proj_amps=23.8)
    assert res.active == ["a"]
    assert all(cmd.value >= 12.5 for cmd in res.fixed_amps_commands)


def test_shed_lockout_follows_the_meters_quarter():
    # Shed in a quarter; the meter runs 15 s behind the clock. Five seconds
    # past the clock's boundary it is still the same quarter on the meter.
    plug = _app(mode=MODE_FORCED, min_amps=8, max_amps=16)
    locked = lambda: {"a": ApplianceState(
        is_on=False, peak_shed_quarter=quarter_id(T0),
        last_change=T0 - timedelta(hours=1))}
    run = lambda seconds: optimize(
        [plug], locked(), excess_amps=0.0, peak_amps=19.6, energy=_energy(),
        now=T0 + timedelta(seconds=seconds), quarter_offset=15.0)
    assert run(905).active == []
    assert run(905).decisions[0].reason == "peak_lockout"
    assert run(920).active == ["a"]


# ---- _Ceilings: the quarter-hour limits as grid room -----------------------

def _ceilings(peak=16.0, proj=20.0, aim=18.0, high=22.0, hold_ramp=False, seconds_left=600):
    from ems_core.optimizer import _Ceilings
    return _Ceilings(peak, proj, aim, high, hold_ramp, seconds_left)


def test_ceilings_effective_one_is_the_lower():
    assert _ceilings(peak=16.0, proj=20.0).ceiling() == 16.0
    assert _ceilings(peak=16.0, proj=9.0).ceiling() == 9.0
    assert _ceilings(peak=16.0, proj=None, aim=None, high=None).ceiling() == 16.0


def test_ceilings_keep_only_where_the_projection_loosens():
    assert _ceilings(peak=16.0, proj=20.0).keep_ceiling() == 20.0
    assert _ceilings(peak=16.0, proj=9.0).keep_ceiling() is None
    assert _ceilings(peak=16.0, proj=20.0, hold_ramp=True).keep_ceiling() is None


def test_ceilings_select_the_projection_per_appliance():
    c = _ceilings(proj=20.0, high=22.0)
    c.select(throttlable=True, is_on=True)      # running, with a setpoint: High
    assert c.proj == 22.0
    c.select(throttlable=True, is_on=False)     # a start: the shed limit
    assert c.proj == 20.0
    c.select(throttlable=False, is_on=True)     # on/off: the shed limit
    assert c.proj == 20.0
    first_minute = _ceilings(proj=None, high=None, aim=18.0)
    first_minute.select(throttlable=False, is_on=False)
    assert first_minute.proj == 18.0            # the aim limit stands in for a start


def test_ceilings_draw_comes_off_all_of_them():
    c = _ceilings(peak=16.0, proj=20.0, aim=18.0, high=22.0)
    c.draw(6.0)
    assert (c.peak, c.shed, c.aim, c.high) == (10.0, 14.0, 12.0, 16.0)
    off = _ceilings(peak=None, proj=None, aim=None, high=None)
    off.draw(6.0)
    assert off.peak is None


def test_ceilings_shed_can_wait_while_the_house_alone_fits():
    # 600 s left, a 120 s guard: 9 A for the guard is 1.8 A over the rest.
    from ems_core.const import PEAK_SHED_GUARD_SECONDS
    c = _ceilings(peak=16.0, proj=4.0, seconds_left=600)
    run_on = 9.0 * PEAK_SHED_GUARD_SECONDS / 600
    assert c.shed_can_wait(9.0, base=run_on - 4.0 + 0.1) is True
    assert c.shed_can_wait(9.0, base=run_on - 4.0 - 0.1) is False
    assert _ceilings(proj=4.0, hold_ramp=True).shed_can_wait(9.0, base=10.0) is False


# ---- peak protection of a setpoint that follows the surplus -----------------

def _sun_follower(mode, **optimize_kw):
    """A charger at 16 A on the sun when a cloud comes over.

    The averaged surplus still covers it (10 A), this cycle's is -2 A: the
    house imports 2 A and the car's 16 A on top. Its last write was 30 s
    ago, so its own write window (120 s) is closed. Five minutes into the
    quarter.
    """
    app = _app(mode=mode, has_fixed_amps=True, fixed_amps_value=16.0, max_amps=16,
               partial_min_excess_amps=0.0, entity_on=True, measured_amps=16.0,
               has_power_sensor=True)
    now = T0 + timedelta(seconds=300)
    states = {"a": ApplianceState(
        is_on=True, last_change=T0 - timedelta(hours=1),
        last_fixed_amps=16.0, last_fixed_amps_change=now - timedelta(seconds=30),
    )}
    states["a"].excess_history.extend([10.0] * 18)
    res = optimize([app], states, excess_amps=-2.0,
                   energy=_energy(solar_w=3000.0, off_peak=(mode == MODE_OFF_PEAK)),
                   now=now, **optimize_kw)
    return res, states["a"]


@pytest.mark.parametrize("mode", [MODE_PARTIAL_SOLAR, MODE_FULL_SOLAR, MODE_OFF_PEAK])
def test_surplus_following_setpoint_is_cut_at_once_for_the_ceiling(mode):
    # The quarter has room for 8.5 A of import from here on; the car takes
    # 18 A with the house. The cut to what the ceiling allows (-2 + 8.5) is
    # written now, not when the write window opens 90 s later, and it is
    # told as a peak action.
    res, state = _sun_follower(mode, peak_amps=16.0, proj_amps=8.5,
                               aim_amps=8.5, high_proj_amps=8.5)
    assert res.active == ["a"]
    assert res.fixed_amps_commands == [SetFixedAmps("a", 6.5)]
    assert res.peak_limited == ["a"]
    assert res.decisions[0].reason == "peak_limited"
    assert state.peak_cut_at is not None        # no ramp-up for the hold


@pytest.mark.parametrize("mode", [MODE_PARTIAL_SOLAR, MODE_FULL_SOLAR, MODE_OFF_PEAK])
def test_surplus_following_setpoint_waits_while_the_quarter_has_room(mode):
    # The same cloud in a quarter with room (15 A from here on): the
    # appliance can still make up for it, so the setpoint keeps its window.
    res, state = _sun_follower(mode, peak_amps=16.0, proj_amps=14.0,
                               aim_amps=15.0, high_proj_amps=15.5)
    assert res.active == ["a"]
    assert res.fixed_amps_commands == []
    assert res.peak_limited == []
    assert state.peak_cut_at is None


def test_surplus_following_setpoint_keeps_its_window_without_demand_sensors():
    res, _ = _sun_follower(MODE_PARTIAL_SOLAR, peak_amps=None)
    assert res.fixed_amps_commands == []


# ---- which car is plugged in -------------------------------------------------

def _learnt_state():
    return ApplianceState(last_soc=63.0, setpoint_gap=1.2, not_consuming_since=T0)


def test_track_car_first_reading_is_not_a_swap():
    from ems_core.optimizer import track_car
    state = _learnt_state()
    assert track_car(state, "Megane", connected=True) == ("Megane", False)
    assert state.last_car == "Megane"
    assert (state.last_soc, state.setpoint_gap, state.not_consuming_since) == (63.0, 1.2, T0)


def test_track_car_another_car_is_a_swap_and_drops_what_was_learnt():
    # Megane out, X1 in, and the charger never reported "not connected":
    # the Megane's 63 % must not stand in for the X1, nor its setpoint gap.
    from ems_core.optimizer import track_car
    state = _learnt_state()
    track_car(state, "Megane", connected=True)
    assert track_car(state, "X1", connected=True) == ("X1", True)
    assert state.last_car == "X1"
    assert (state.last_soc, state.setpoint_gap, state.not_consuming_since) == (None, 0.0, None)
    # The same car again is no swap.
    assert track_car(state, "X1", connected=True) == ("X1", False)


def test_track_car_holds_the_car_over_a_sensor_dropout():
    from ems_core.optimizer import track_car
    state = _learnt_state()
    track_car(state, "Megane", connected=True)
    assert track_car(state, None, connected=True) == ("Megane", False)
    assert track_car(state, "Megane", connected=True) == ("Megane", False)
    assert state.last_soc == 63.0


def test_track_car_nothing_plugged_in_is_no_car():
    # Unplugged: no car, whatever the sensor still says. The next car to be
    # plugged in is a first reading, not a swap.
    from ems_core.optimizer import track_car
    state = _learnt_state()
    track_car(state, "Megane", connected=True)
    assert track_car(state, "Megane", connected=False) == (None, False)
    assert state.last_car is None
    assert track_car(state, "X1", connected=True) == ("X1", False)


def test_a_grid_top_up_is_counted_once_against_the_next_appliance():
    """The sun leaves 4 A, two chargers draw 6 A each, the High limit is
    16 A: the second has 4 + 16 - 6 = 14 A, whatever mode the first is in.
    Behind a solar mode that tops up 2 A from the grid it was given 12."""
    old = T0 - timedelta(hours=1)
    seen = {}
    for mode in (MODE_FORCED, MODE_PARTIAL_SOLAR):
        kw = dict(
            has_fixed_amps=True, fixed_amps_value=6, entity_on=True,
            measured_amps=6.0, has_power_sensor=True,
        )
        apps = [
            _app(name="first", priority=1, mode=mode, **kw),
            _app(name="second", priority=2, mode=MODE_FORCED, max_amps=32, **kw),
        ]
        states = {
            a.uid: ApplianceState(
                is_on=True, last_change=old, last_fixed_amps=6.0, last_fixed_amps_change=old,
            )
            for a in apps
        }
        for _ in range(30):
            record_excess(apps, states, 4.0)
        res = optimize(apps, states, excess_amps=4.0, peak_amps=16.0,
                       energy=_energy(), now=T0 + timedelta(minutes=5))
        seen[mode] = {d.uid: d.available for d in res.decisions}["second"]
    assert seen[MODE_FORCED] == pytest.approx(14.0)
    assert seen[MODE_PARTIAL_SOLAR] == pytest.approx(14.0)


def test_a_top_up_into_a_house_that_imports_is_counted_once_too():
    """The house imports 3 A, a solar-mode charger held on draws 6 A from
    the grid: the forced one after it has 16 - 3 - 6 = 7 A, not 1."""
    old = T0 - timedelta(hours=1)
    kw = dict(
        has_fixed_amps=True, fixed_amps_value=6, entity_on=True,
        measured_amps=6.0, has_power_sensor=True,
    )
    apps = [
        _app(name="first", priority=1, mode=MODE_PARTIAL_SOLAR, hysteresis_seconds=7200, **kw),
        _app(name="second", priority=2, mode=MODE_FORCED, max_amps=32, **kw),
    ]
    states = {
        a.uid: ApplianceState(
            is_on=True, last_change=old, last_fixed_amps=6.0, last_fixed_amps_change=old,
        )
        for a in apps
    }
    for _ in range(30):
        record_excess(apps, states, 4.5)
    res = optimize(apps, states, excess_amps=-3.0, peak_amps=16.0,
                   energy=_energy(), now=T0 + timedelta(minutes=5))
    by = {d.uid: d for d in res.decisions}
    assert by["first"].on
    assert by["second"].available == pytest.approx(7.0)


def _taper(draws, *, seconds=10):
    """A forced charger on grid power, one cycle per draw; returns the
    setpoint after each cycle."""
    start = T0 + timedelta(seconds=120)
    old = T0 - timedelta(hours=1)
    state = ApplianceState(
        is_on=True, last_change=old, last_fixed_amps=13.0, last_fixed_amps_change=old,
    )
    states = {"a": state}
    out = []
    for n, draw in enumerate(draws):
        now = start + timedelta(seconds=seconds * n)
        app = _app(
            mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=state.last_fixed_amps,
            max_amps=32, entity_on=True, measured_amps=draw, has_power_sensor=True,
            fixed_amps_hold_seconds=15,
        )
        left = DEMAND_QUARTER_SECONDS - (now - T0).total_seconds()
        # The house draws 2.5 A; the less the car has taken, the more room
        # the rest of the quarter has.
        excess = -2.5
        aim = 14.0 + (11.5 - draw) * (now - start).total_seconds() / left
        record_excess([app], states, excess)
        optimize([app], states, excess_amps=excess, peak_amps=14.5, energy=_energy(),
                 now=now, proj_amps=aim + 0.5, aim_amps=aim, high_proj_amps=aim + 0.5)
        out.append(state.last_fixed_amps)
    return out


def test_a_car_that_takes_less_is_not_offered_more():
    """Tapering off near full, the car left the quarter under-used, the room
    for the rest of it grew and the setpoint was raised after it: 13 A to
    25 A in ten minutes while the car went from 9 A to nothing."""
    draws = [11.5] * 6 + [9.0] * 6 + [7.0] * 12 + [5.0] * 24
    setpoints = _taper(draws)
    held = setpoints[11 + SETPOINT_HOLD_BACK_SECONDS // 10]
    assert max(setpoints[11 + SETPOINT_HOLD_BACK_SECONDS // 10:]) == held
    assert held < 16.0


def test_a_car_that_takes_what_it_is_offered_is_still_raised():
    # The same quarter with a car that follows its setpoint 1 A under it.
    start = T0 + timedelta(seconds=120)
    old = T0 - timedelta(hours=1)
    state = ApplianceState(
        is_on=True, last_change=old, last_fixed_amps=8.0, last_fixed_amps_change=old,
    )
    states = {"a": state}
    for n in range(40):
        now = start + timedelta(seconds=10 * n)
        app = _app(
            mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=state.last_fixed_amps,
            max_amps=32, entity_on=True, measured_amps=state.last_fixed_amps - 1.0,
            has_power_sensor=True, fixed_amps_hold_seconds=15,
        )
        record_excess([app], states, -2.5)
        optimize([app], states, excess_amps=-2.5, peak_amps=14.5, energy=_energy(),
                 now=now, proj_amps=14.5, aim_amps=14.0, high_proj_amps=14.5)
    assert state.last_fixed_amps > 11.0
    assert state.holding_back_since is None


def test_holding_back_still_lets_the_setpoint_come_down():
    setpoints = _taper([5.0] * 12)
    state_after = setpoints[-1]
    assert state_after <= 13.0


def test_a_full_car_is_not_reported_as_held_down_by_the_peak_limit():
    """Switched on in the cheap period, full, drawing nothing: its budget is
    under its maximum early in a quarter and over it later, and the reason
    went from `peak_limited` to `off_peak_tariff` and back twice a quarter."""
    old = T0 - timedelta(hours=1)

    def reason(draw, aim):
        app = _app(
            mode=MODE_OFF_PEAK, has_fixed_amps=True, fixed_amps_value=10.9, max_amps=32,
            entity_on=True, measured_amps=draw, has_power_sensor=True,
        )
        states = {"a": ApplianceState(
            is_on=True, last_change=old, last_fixed_amps=10.9, last_fixed_amps_change=old,
        )}
        res = optimize([app], states, excess_amps=-2.5, peak_amps=14.5,
                       energy=_energy(off_peak=True), now=T0 + timedelta(minutes=5),
                       proj_amps=aim + 0.5, aim_amps=aim, high_proj_amps=aim + 0.5)
        return res.decisions[0].reason

    # Early in the quarter (little room) and late (more than its maximum).
    assert reason(0.0, 14.0) == reason(0.0, 60.0) == "off_peak_tariff"
    # A car that charges is held down by the limit, as before.
    assert reason(10.0, 14.0) == "peak_limited"


# ---- off_peak by day: up to the peak limit (a setting) ----------------------

def _off_peak_charger(**kw):
    return _app(mode=MODE_OFF_PEAK, has_fixed_amps=True, fixed_amps_value=6.0, **kw)


def test_off_peak_by_day_scales_up_when_set():
    app = _off_peak_charger(off_peak_full_by_day=True)
    res = optimize([app], {}, excess_amps=2.0, peak_amps=10.0,
                   energy=_energy(off_peak=True, solar_w=1450.0), now=T0)
    # The sun comes on top of the grid room: 2 + 10, a step down (0.5 A).
    assert res.fixed_amps_commands[0].value == 11.5


def test_off_peak_by_day_changes_nothing_in_the_dear_hours_or_without_a_limit():
    dear = _energy(off_peak=False, solar_w=1450.0)
    app = _off_peak_charger(off_peak_full_by_day=True)
    assert optimize([app], {}, excess_amps=0.0, peak_amps=20.0,
                    energy=dear, now=T0).active == []
    res = optimize([app], {}, excess_amps=0.0, peak_amps=None,
                   energy=_energy(off_peak=True, solar_w=1450.0), now=T0)
    assert res.fixed_amps_commands[0].value == 6.0


# ---- the connection's own limit ---------------------------------------------

def _charging(amps, **kw):
    state = ApplianceState(is_on=True, last_change=T0 - timedelta(hours=1),
                           last_fixed_amps=amps,
                           last_fixed_amps_change=T0 - timedelta(hours=1))
    app = _app(**{**dict(mode=MODE_FORCED, max_amps=32, has_fixed_amps=True,
                         fixed_amps_value=amps, entity_on=True, measured_amps=amps,
                         has_power_sensor=True, fixed_amps_step=0.1), **kw})
    return app, {"a": state}


def _run_charger(house, seconds, limit, peak=16.0, room=60.0, start=16.0, **kw):
    """A charger that draws its setpoint, beside a house of ``house(t)`` amps,
    in a quarter with ``room`` amps left. Yields ``(t, import, on)``."""
    app, states = _charging(start, **kw)
    projections = {} if peak is None else dict(
        proj_amps=room, aim_amps=room, high_proj_amps=room)
    begin = T0 + timedelta(seconds=300)
    for t in range(0, seconds, 10):
        yield t, house(t) + (app.measured_amps or 0.0), states["a"].is_on
        record_excess([app], states, -house(t))
        res = optimize([app], states, excess_amps=-house(t), peak_amps=peak,
                       energy=_energy(), now=begin + timedelta(seconds=t),
                       limit_amps=limit, **projections)
        on = res.active == ["a"]
        app.entity_on = on
        app.fixed_amps_value = states["a"].last_fixed_amps
        app.measured_amps = (app.fixed_amps_value or app.min_amps) if on else 0.0


def test_a_quiet_quarter_does_not_take_the_house_over_the_connection_limit():
    free = [a for _, a, _ in _run_charger(lambda t: 2.0, 400, None)]
    held = [a for _, a, _ in _run_charger(lambda t: 2.0, 400, 25.0)]
    assert max(free) > 30.0
    assert 24.0 < max(held) <= 25.0


def test_a_load_over_the_connection_limit_is_answered_at_once():
    # A 10 A load comes on: the quarter has room to wait, the fuse has not.
    seen = list(_run_charger(lambda t: 2.0 if t < 300 else 12.0, 500, 25.0))
    assert max(a for t, a, _ in seen if t < 300) <= 25.0
    assert max(a for t, a, _ in seen if t >= 320) <= 25.0
    assert all(on for *_, on in seen)


def test_an_appliance_that_does_not_fit_the_connection_is_shed():
    seen = list(_run_charger(lambda t: 2.0 if t < 100 else 22.0, 300, 25.0))
    assert seen[-1][2] is False
    assert all(a <= 25.0 for t, a, _ in seen if t >= 160)


def test_a_plug_is_not_kept_or_started_over_the_connection_limit():
    seen = list(_run_charger(lambda t: 18.0, 100, 25.0, start=9.0, min_amps=9, max_amps=9,
                             has_fixed_amps=False))
    assert seen[0][2] and not seen[-1][2]
    plug = _app(mode=MODE_FORCED, min_amps=9, max_amps=9)
    for limit, active in ((25.0, []), (30.0, ["a"])):
        assert optimize([plug], {}, excess_amps=-18.0, peak_amps=40.0,
                        energy=_energy(), now=T0, limit_amps=limit).active == active


def test_the_connection_limit_works_without_the_demand_sensors():
    app = _app(mode=MODE_FORCED, has_fixed_amps=True, fixed_amps_value=6.0)
    res = optimize([app], {}, excess_amps=0.0, peak_amps=None,
                   energy=_energy(), now=T0, limit_amps=25.0)
    # It opens no grid budget: still the minimum.
    assert res.fixed_amps_commands[0].value == 6.0
    assert optimize([app], {}, excess_amps=-20.0, peak_amps=None,
                    energy=_energy(), now=T0, limit_amps=25.0).active == []
    seen = list(_run_charger(lambda t: 20.0, 100, 25.0, peak=None, start=6.0))
    assert seen[-1][2] is False


def test_two_chargers_share_the_connection_limit():
    a, states = _charging(16.0)
    b, other = _charging(16.0, name="b", priority=200)
    states["b"] = other["a"]
    seen = []
    for t in range(0, 500, 10):
        seen.append(2.0 + a.measured_amps + b.measured_amps)
        record_excess([a, b], states, -2.0)
        optimize([a, b], states, excess_amps=-2.0, peak_amps=40.0, energy=_energy(),
                 now=T0 + timedelta(seconds=300 + t), proj_amps=60.0, aim_amps=60.0,
                 high_proj_amps=60.0, limit_amps=25.0)
        for app in (a, b):
            app.fixed_amps_value = app.measured_amps = states[app.uid].last_fixed_amps
    assert seen[0] == 34.0
    # A raise of the first counts from the cycle after it, when the second
    # makes way: never more than one step over, and not for long.
    assert max(seen[1:]) <= 25.0 + FIXED_AMPS_MAX_STEP_UP
    assert max(seen[6:]) <= 25.0
    assert min(seen[6:]) > 24.0


# ---- an appliance that draws nothing when the quarter has no room -----------

def _peak_cycles(apps, states, n, start=600, **kw):
    """``n`` cycles of a quarter that is lost: 20 A of house, no room left."""
    kw = {**dict(excess_amps=-20.0, peak_amps=10.0, proj_amps=5.0, aim_amps=5.0,
                 high_proj_amps=5.0), **kw}
    out = []
    for i in range(n):
        out.append(optimize(apps, states, energy=_energy(),
                            now=T0 + timedelta(seconds=start + 10 * i), **kw))
        for app in apps:
            app.entity_on = app.uid in out[-1].active
            if app.has_fixed_amps and states[app.uid].last_fixed_amps is not None:
                app.fixed_amps_value = states[app.uid].last_fixed_amps
    return out


@pytest.mark.parametrize("setpoint", [6.0, 16.0, None])
def test_an_idle_appliance_at_a_peak_goes_off_or_stays_on_as_set(setpoint):
    for off_at_peak in (True, False):
        app, states = _charging(
            setpoint, measured_amps=0.0, idle_off_at_peak=off_at_peak,
            has_fixed_amps=setpoint is not None,
        )
        last = _peak_cycles([app], states, 12)[-1]
        assert (last.active == []) is off_at_peak
        if not off_at_peak:
            assert last.peak_limited == []
            assert setpoint is None or states["a"].last_fixed_amps == 6.0


def test_an_idle_appliance_left_on_is_shed_once_it_draws():
    app, states = _charging(6.0, measured_amps=0.0, idle_off_at_peak=False)
    assert _peak_cycles([app], states, 12)[-1].active == ["a"]
    app.measured_amps = 6.0
    assert _peak_cycles([app], states, 4, start=720)[-1].active == []


def test_the_idle_setting_does_nothing_while_the_quarter_has_room():
    for off_at_peak in (True, False):
        app, states = _charging(6.0, measured_amps=0.0, idle_off_at_peak=off_at_peak)
        out = _peak_cycles([app], states, 12, proj_amps=60.0, aim_amps=60.0, high_proj_amps=60.0)
        assert [r.active for r in out] == [["a"]] * 12


def test_staying_on_idle_needs_a_live_reading():
    for kw in (dict(measured_live=False), dict(has_power_sensor=False)):
        app, states = _charging(6.0, **{**dict(measured_amps=0.0, idle_off_at_peak=False), **kw})
        assert _peak_cycles([app], states, 12)[-1].active == []


def test_a_load_does_not_wait_for_an_idle_appliance_after_it_to_give_way():
    # The idle one stays on, so "the lower priority gives way first" would
    # keep the first one drawing through the whole peak.
    app, states = _charging(6.0)
    idle, other = _charging(6.0, name="b", priority=200, measured_amps=0.0,
                            idle_off_at_peak=False)
    states["b"] = other["a"]
    assert _peak_cycles([app, idle], states, 12)[-1].active == ["b"]


def test_critical_leaves_an_idle_appliance_on_when_set():
    for off_at_peak in (True, False):
        app, states = _charging(6.0, measured_amps=0.0, idle_off_at_peak=off_at_peak)
        shed = critical_shed([app], states, T0)
        assert shed.kept == ([] if off_at_peak else ["a"])
        assert shed.kept_amps == 0.0
        assert states["a"].is_on is not off_at_peak
    assert shed.decisions[0].reason == "idle_kept"
    app.measured_amps = 6.0
    assert critical_shed([app], states, T0).kept == []
