"""Appliance optimizer for the EMS core — pure decision logic.

``optimize()`` and ``critical_shed()`` take a snapshot (appliance inputs, runtime
state, budgets, energy context, and ``now``) and return the decisions
(active list, decided amps, fixed_amps commands). They mutate the passed
``states`` dict (hysteresis timers, setpoint tracking) but touch no Home
Assistant APIs.

How ``optimize()`` is built:

* ``_Cycle`` is one call: it takes the appliances in priority order and hands
  out the budget. Each step for an appliance is a method (``_budgets``,
  ``_locked_out``, ``_peak_gate``, ``_target``, ``_command``, ``_account``),
  and what the steps pass on about the appliance is a ``_Plan``.
* ``_Ceilings`` holds the quarter-hour limits as amps of grid room, and the
  questions asked of them (may it stay on, may a cut or a shed wait).
* ``_grid_reserves`` and ``_solar_reserves`` work out, before anything is
  handed out, what the appliances set aside for each other.
* ``_should_run`` and ``_basic_condition`` are the run conditions of the modes.
"""
from __future__ import annotations

import dataclasses
from datetime import timedelta
import logging
import statistics

from .const import (
    MODE_FORCED, MODE_PARTIAL_SOLAR, MODE_FULL_SOLAR, MODE_OFF_PEAK, MODE_UNMANAGED,
    CONTROLLER_UPDATE_INTERVAL, DEMAND_QUARTER_SECONDS,
    SUNDOWN_SOLAR_W, ON_OFF_HYSTERESIS_AMPS,
    PEAK_GATE_SHED_CYCLES, FIXED_AMPS_MAX_STEP_UP, PEAK_CUT_HOLD_SECONDS,
    PEAK_SHED_GUARD_SECONDS, DEMAND_PROJECTION_SKIP_SECONDS,
    PEAK_CUT_SETTLE_SECONDS,
    FIXED_AMPS_RAMP_UP_SECONDS,
    SETPOINT_UP_AVERAGING_SECONDS,
    PEAK_BUDGET_MIN_HORIZON_SECONDS,
    SETPOINT_GAP_MAX_AMPS, SETPOINT_GAP_SETTLE_SECONDS, SETPOINT_GAP_SMOOTHING,
    SETPOINT_HOLD_BACK_SHARE, SETPOINT_HOLD_BACK_SECONDS,
    PLAN_BASE_SECONDS, PLAN_RAISE_MIN_AMPS, PLAN_LOWER_MIN_AMPS,
    PLAN_RAISE_WORTH_AMPS,
    PLAN_NO_SPRINT_SECONDS, PLAN_LOWER_WORTH_AMPS,
    NOT_CONSUMING_AMPS, NOT_CONSUMING_GRACE_SECONDS, SOC_FULL_PERCENT,
    REASON_UNMANAGED, REASON_NOT_CONNECTED, REASON_FORCED, REASON_SOC_FORCED,
    REASON_CHARGE_ONCE,
    REASON_OFF_PEAK_TARIFF, REASON_SOLAR, REASON_PARTIAL_SOLAR, REASON_BREAKEVEN,
    REASON_NO_SURPLUS, REASON_SOLAR_SPIKE, REASON_BELOW_BREAKEVEN,
    REASON_START_DELAYED, REASON_STOP_DELAYED,
    REASON_PEAK_LIMITED, REASON_PEAK_KEEP, REASON_PEAK_THROTTLE,
    REASON_PEAK_SHED_DEFERRED, REASON_PEAK_SHED_PENDING,
    REASON_PEAK_BLOCKED, REASON_PEAK_SHED, REASON_PEAK_LOCKOUT,
    REASON_CRITICAL_THROTTLE, REASON_CRITICAL_OFF, REASON_IDLE_KEPT, REASON_MEASUREMENT_LOST,
    RESERVE_MARGIN_AMPS,
)
from .models import (
    ApplianceInput, ApplianceState, EnergyInput,
    SetFixedAmps, OptimizeResult, ShedResult, ApplianceDecision,
)
from .energy import scaled_amps, breakeven
from . import fixed_amps

_LOGGER = logging.getLogger(__name__)

_PEAK_CUT_HOLD = timedelta(seconds=PEAK_CUT_HOLD_SECONDS)


def quarter_id(now) -> int:
    """The quarter hour ``now`` falls in (``timestamp // 900``), the key of
    the per-quarter shed lockout; the same id the demand side uses."""
    return int(now.timestamp() // DEMAND_QUARTER_SECONDS)


def record_excess(
    appliances: list[ApplianceInput],
    states: dict[str, ApplianceState],
    excess_amps: float,
) -> None:
    """Append the current excess to each appliance's averaging history.

    Called once per cycle before :func:`optimize` (and also on disabled cycles),
    so the rolling average is continuous regardless of whether the optimizer ran.
    """
    for app in appliances:
        state = states.setdefault(app.uid, ApplianceState())
        state.excess_history.append(excess_amps)


def _averaged_excess(app: ApplianceInput, state: ApplianceState, fallback: float) -> float:
    if not state.excess_history:
        return fallback
    window = app.averaging_window_seconds
    samples = max(1, int(window / CONTROLLER_UPDATE_INTERVAL))
    recent = list(state.excess_history)[-samples:]
    return sum(recent) / len(recent) if recent else fallback


def _recent_excess(state: ApplianceState, fallback: float) -> float:
    """Average excess over the last SETPOINT_UP_AVERAGING_SECONDS (the current
    cycle included — ``record_excess`` runs first), for the ramp-up damping."""
    if not state.excess_history:
        return fallback
    samples = max(1, int(SETPOINT_UP_AVERAGING_SECONDS / CONTROLLER_UPDATE_INTERVAL))
    recent = list(state.excess_history)[-samples:]
    return sum(recent) / len(recent)


def _plan_excess(state: ApplianceState, fallback: float) -> float:
    """The excess a running appliance's setpoint is planned on: the MEDIAN
    of the last PLAN_BASE_SECONDS (the current cycle included).

    The median, not the mean: a burst shorter than half the window does not
    move it at all, and a load that stays moves it once, by its full size,
    when it has lasted half the window. A mean trickles after both, a write
    every other cycle on the way down and again on the way back.
    """
    if not state.excess_history:
        return fallback
    samples = max(1, int(PLAN_BASE_SECONDS / CONTROLLER_UPDATE_INTERVAL))
    return statistics.median(list(state.excess_history)[-samples:])


def _learn_setpoint_gap(app: ApplianceInput, state: ApplianceState, now) -> float:
    """Update and return how far the appliance draws under its setpoint.

    A sample counts only when it says something about the appliance: it is
    on, its power reading is live, it is drawing, and the setpoint has been
    standing long enough for the reading to have followed it. Each sample is
    clamped to ``[0, SETPOINT_GAP_MAX_AMPS]`` before it is smoothed in, so a
    car holding back on its own moves the gap to the cap and no further, and
    a reading above the setpoint (a three-phase power sensor against a
    per-phase current) leaves it at zero. Mutates ``state.setpoint_gap``.
    """
    if (
        not app.has_fixed_amps or not app.has_power_sensor
        or not app.entity_on or not app.measured_live
        or app.measured_amps is None or app.measured_amps < NOT_CONSUMING_AMPS
        or state.last_fixed_amps is None or state.last_fixed_amps_change is None
        or (now - state.last_fixed_amps_change).total_seconds() < SETPOINT_GAP_SETTLE_SECONDS
    ):
        return state.setpoint_gap
    sample = min(max(state.last_fixed_amps - app.measured_amps, 0.0), SETPOINT_GAP_MAX_AMPS)
    state.setpoint_gap += SETPOINT_GAP_SMOOTHING * (sample - state.setpoint_gap)
    return state.setpoint_gap


def _idle(app: ApplianceInput) -> bool:
    """A charger that is switched on and offered current, but draws nothing.

    Switched on with a live power reading under NOT_CONSUMING_AMPS: a car
    that is full, not authorised at the charger (no charge card), or waiting
    on its own schedule. Its setpoint then says nothing about what it draws:
    the budget it is scaled to stays unused, so without this the setpoint
    climbs through every quarter and is cut at the boundary, eight to ten
    writes a quarter for a car that draws nothing. The moment it draws again
    it is steered as usual.
    """
    return (
        app.has_fixed_amps and app.has_power_sensor and app.entity_on
        and app.measured_live and app.measured_amps is not None
        and app.measured_amps < NOT_CONSUMING_AMPS
    )


def _holds_back(app: ApplianceInput, state: ApplianceState, now) -> bool:
    """A charger that has drawn well under its setpoint for a while.

    A car tapering off near full, or at its own limit: what it leaves
    unused is not room it will take, so its setpoint is not raised after
    it (see SETPOINT_HOLD_BACK_SECONDS). Timed on a live reading only; a
    power-sensor dropout says nothing either way and leaves the timer as it
    is. Mutates ``state.holding_back_since``.
    """
    last = state.last_fixed_amps
    if (
        not app.has_fixed_amps or not app.has_power_sensor or not app.entity_on
        or last is None
    ):
        state.holding_back_since = None
        return False
    if not app.measured_live or app.measured_amps is None:
        return False
    margin = max(SETPOINT_GAP_MAX_AMPS, SETPOINT_HOLD_BACK_SHARE * last)
    if last - app.measured_amps <= margin:
        state.holding_back_since = None
        return False
    if state.holding_back_since is None:
        state.holding_back_since = now
    return (now - state.holding_back_since).total_seconds() >= SETPOINT_HOLD_BACK_SECONDS


def draws_nothing(app: ApplianceInput) -> bool:
    """Switched on, with a live power reading under NOT_CONSUMING_AMPS.

    Throttling or shedding such an appliance takes nothing off the grid. It
    may still be shed, so it cannot start into a quarter without room, but
    that is not acting for the peak: counted as such it would hold the High
    announcement while the house goes over the limit on its own.
    """
    return (
        app.has_power_sensor and app.entity_on and app.measured_live
        and app.measured_amps is not None
        and app.measured_amps < NOT_CONSUMING_AMPS
    )


def kept_idle(app: ApplianceInput) -> bool:
    """Draws nothing, and is set to stay on then, whatever the peak.

    Switching it off takes nothing off the grid. It gives nothing way
    either, so no other appliance may wait for it to. Once it draws it is
    throttled and shed like any other.
    """
    return not app.idle_off_at_peak and draws_nothing(app)


def force_charge_active(app: ApplianceInput) -> bool:
    """EV rule: the car is plugged in AND its SoC is below the appliance's threshold.

    Fail-safe: no threshold (no SoC sensor configured) or no SoC reading (sensor
    unavailable/unknown, e.g. no car plugged in) ⇒ False. Unmanaged appliances
    are never overridden — that mode means EMS keeps its hands off entirely.
    No hysteresis on purpose: SoC only rises while the car is plugged in, so the
    release at ``soc >= threshold`` is clean.
    """
    if app.mode == MODE_UNMANAGED or not app.connected:
        return False
    if app.soc is None or app.force_charge_below_soc is None:
        return False
    return app.soc < app.force_charge_below_soc


def track_car(state: ApplianceState, car: str | None, connected: bool) -> tuple[str | None, bool]:
    """Follow which car is plugged in; returns ``(car, swapped)``.

    ``car`` is what the car sensor reads this cycle, None when it is unset
    or unavailable. While something is plugged in the last known car is held
    over such a dropout (car sensors come from the cloud and go ``unknown``
    now and then); with nothing plugged in there is no car.

    A different car than the one held is a swap, also when the charger never
    reported "not connected" in between (two cars at one charger, the cable
    moved within one poll). What was learnt about the other car goes: the
    held state of charge, the setpoint gap and the not-consuming timer.
    Mutates ``state``.
    """
    if not connected:
        state.last_car = None
        return None, False
    if car is None:
        return state.last_car, False
    swapped = state.last_car is not None and car != state.last_car
    if swapped:
        state.last_soc = None
        state.setpoint_gap = 0.0
        state.not_consuming_since = None
        state.holding_back_since = None
    state.last_car = car
    return car, swapped


def charge_once_active(app: ApplianceInput) -> bool:
    """True while a one-off charge drives the appliance as ``forced``.

    The shell decides when one is running (see ``ems_core.charge_once``) and
    sets ``charge_once`` on the input. As with the car-SoC rule, an unmanaged
    appliance is never overridden.
    """
    return app.charge_once and app.mode != MODE_UNMANAGED


def effective_mode(app: ApplianceInput) -> str:
    """The mode the optimizer drives this appliance with THIS cycle.

    A plugged-in car below its force-charge threshold is driven as ``forced``
    (charge from the grid now, additive solar+grid budget) regardless of the
    mode the user selected; it reverts once the threshold is reached. A
    one-off charge does the same for as long as it runs.
    """
    if force_charge_active(app) or charge_once_active(app):
        return MODE_FORCED
    return app.mode


def not_consuming(app: ApplianceInput, state: ApplianceState, active: bool, now) -> bool:
    """Track "EMS switched it on, but it isn't drawing anything".

    Only judged for appliances with a power sensor that are active this cycle;
    a start-up delay is covered by the grace period, a power-sensor dropout
    (``measured_amps`` None, or a reading the shell is holding from before the
    dropout — ``measured_live`` False) is never a fault, nor is a controlled
    entity that is unavailable (EMS cannot have switched it on), and a car at
    or above SOC_FULL_PERCENT tapering off is normal. Anything else resets the
    timer. Mutates ``state.not_consuming_since``.

    The held-reading and unavailable-entity cases are what a charger that
    drops off the network looks like: the shell keeps its last 0 A reading,
    off-peak starts and EMS "activates" it. Without these guards the flag
    would announce a charging failure for a link outage.
    """
    if (
        not active
        or not app.has_power_sensor
        or app.measured_amps is None
        or not app.measured_live
        or not app.entity_available
        or app.measured_amps >= NOT_CONSUMING_AMPS
        or (app.soc is not None and app.soc >= SOC_FULL_PERCENT)
    ):
        state.not_consuming_since = None
        return False
    if state.not_consuming_since is None:
        state.not_consuming_since = now
        return False
    return (now - state.not_consuming_since).total_seconds() >= NOT_CONSUMING_GRACE_SECONDS


def _basic_condition(
    app: ApplianceInput,
    state: ApplianceState,
    avg_excess: float,
    remaining: float,
    energy: EnergyInput,
    mode: str,
    trace: dict | None = None,
) -> bool:
    """Whether the appliance's mode wants it running on this budget.

    ``trace`` (optional) receives the reason for the verdict under
    ``"reason"`` — one of the REASON_* codes — for the decision record.
    """
    name = app.name

    def why(met: bool, reason: str) -> bool:
        if trace is not None:
            trace["reason"] = reason
        return met

    if mode == MODE_FORCED:
        return why(True, REASON_FORCED)

    is_off_peak = energy.off_peak
    # off_peak mode runs freely during the CHEAPEST tariff period. Normally that
    # is the configured off-peak window. But with dynamic tariffs the peak price
    # can fall BELOW the off-peak price — then the "peak" window is actually the
    # cheap one, so run freely there too instead of gating on the solar
    # breakeven (which is meaningless, and would even go negative, once peak is
    # the cheaper rate). Off-peak-hours free-run is unchanged.
    peak_cheaper = energy.cost_peak < energy.cost_offpeak
    if mode == MODE_OFF_PEAK and (is_off_peak or peak_cheaper):
        _LOGGER.debug(
            "%s mode=off_peak run-free (is_off_peak=%s, peak_cheaper=%s: peak=%.3f offpeak=%.3f)",
            name, is_off_peak, peak_cheaper, energy.cost_peak, energy.cost_offpeak,
        )
        return why(True, REASON_OFF_PEAK_TARIFF)

    # The amps the appliance must be able to draw. Starting carries a fixed
    # ON_OFF_HYSTERESIS_AMPS margin on top of min_amps; staying on needs only
    # min_amps itself. That 0.5 A gap is the on/off deadband — it is NOT the
    # setpoint step (which follows the "ampere to use" entity), so a finely
    # stepped charger still can't be flipped on and off by sub-amp noise.
    required_a = app.min_amps if state.is_on else app.min_amps + ON_OFF_HYSTERESIS_AMPS

    if mode == MODE_FULL_SOLAR:
        # Solar-only: never imports from the grid, and no partial/off-peak
        # fallback. Start and stop are ASYMMETRIC:
        #   * to START (currently off) require BOTH the current budget AND the
        #     sustained average to cover the appliance, so a single-cycle spike
        #     can't commit it to a run it can't hold;
        #   * to STAY ON (currently on) require only the sustained average to
        #     still cover it, so a momentary dip — with the rolling average
        #     still healthy — doesn't drop a long-running appliance the very
        #     next cycle. (The instantaneous budget alone is too twitchy once
        #     the on/off hysteresis window, timed from the last change, has
        #     expired.)
        # (Checked before the generic instantaneous early-return below so the
        # averaged requirement is not bypassed.)
        if state.is_on:
            covered = avg_excess >= required_a
        else:
            covered = remaining >= required_a and avg_excess >= required_a
        # "Transient spike": current budget covers but the sustained average
        # doesn't. Logged at INFO once on entering the condition (it's the
        # non-obvious reason the run condition fails), then at DEBUG on
        # repeats. The wording claims only the run condition — the on/off
        # hysteresis in _should_run may still hold a running appliance on.
        spike = not covered and remaining >= required_a
        level = logging.INFO if spike and not state.full_solar_spike else logging.DEBUG
        state.full_solar_spike = spike
        _LOGGER.log(
            level,
            "%s mode=full_solar %s (remaining=%.2f A, avg_excess=%.2f A, required=%.2f A)%s",
            name,
            "covered" if covered else "run condition not met",
            remaining, avg_excess, required_a,
            "; current covers but sustained avg too low (transient spike) — "
            "waiting for sustained solar" if spike else "",
        )
        if covered:
            return why(True, REASON_SOLAR)
        return why(False, REASON_SOLAR_SPIKE if spike else REASON_NO_SURPLUS)

    # off_peak mode chooses on price. While a kWh exported now earns more than
    # it costs in the off-peak period, waiting beats even a full solar run.
    # (Only peak hours get here in that mode.)
    waiting_pays = mode == MODE_OFF_PEAK and energy.gain_now > energy.cost_offpeak
    if remaining >= required_a and not waiting_pays:
        _LOGGER.debug("%s mode=%s, remaining=%s, required_a=%s", name, mode, remaining, required_a)
        return why(True, REASON_SOLAR)

    _LOGGER.debug(
        "%s mode=%s, avg_excess=%s, remaining=%s, off_peak=%s",
        name, mode, avg_excess, remaining, is_off_peak,
    )

    # Peak hours
    if mode == MODE_PARTIAL_SOLAR:
        partial_min_amps = app.partial_min_excess_amps
        # Same on/off deadband as the min-amps gate above: an OFF appliance
        # starts only once the averaged excess clears the threshold by
        # ON_OFF_HYSTERESIS_AMPS; once ON it holds down to the threshold
        # itself. Without it an average hovering at the threshold flips the
        # appliance every time the time hysteresis expires. A zero threshold
        # means "no threshold" (run on any non-negative average, grid top-up
        # bounded by the peak gate) and keeps its plain sign check.
        on_margin = ON_OFF_HYSTERESIS_AMPS if partial_min_amps > 0 else 0.0
        partial_required = partial_min_amps if state.is_on else partial_min_amps + on_margin
        _LOGGER.debug(
            "%s mode=%s, avg_excess=%s, min_excess=%s, required=%s",
            name, mode, avg_excess, partial_min_amps, partial_required,
        )
        if avg_excess >= partial_required:
            return why(True, REASON_PARTIAL_SOLAR)
        return why(False, REASON_NO_SURPLUS)
    elif mode == MODE_OFF_PEAK:
        be = breakeven(required_a, energy.cost_peak, energy.cost_offpeak, energy.gain_now)
        _LOGGER.debug(
            "%s mode=%s, avg_excess=%s, breakeven=%s (peak=%.3f offpeak=%.3f gain_now=%.3f)",
            name, mode, avg_excess, be, energy.cost_peak, energy.cost_offpeak, energy.gain_now,
        )
        if avg_excess >= be:
            return why(True, REASON_BREAKEVEN)
        return why(False, REASON_BELOW_BREAKEVEN)

    return why(False, REASON_NO_SURPLUS)


def _should_run(
    app: ApplianceInput,
    state: ApplianceState,
    remaining_amps: float,
    cycle_excess: float,
    energy: EnergyInput,
    now,
    mode: str,
    trace: dict | None = None,
    avg_offset: float = 0.0,
    no_start: bool = False,
) -> bool:
    """Run condition plus the on/off hysteresis; mutates ``state``.

    ``avg_offset`` comes off the averaged surplus: what the appliances
    ahead of this one need at their minimum (see the sharing in ``optimize``).

    ``no_start`` keeps an appliance that is off off, whatever its mode says.

    ``trace`` (optional) receives ``"reason"`` — why the appliance ends up on
    or off — and, while the hysteresis holds a wanted change back,
    ``"wait_seconds"``.
    """
    if trace is None:
        trace = {}
    if not app.connected:
        _LOGGER.debug("%s not connected, skipping", app.name)
        trace["reason"] = REASON_NOT_CONNECTED
        return False

    name = app.name
    avg_excess = _averaged_excess(app, state, cycle_excess) - avg_offset
    _LOGGER.debug(
        "evaluating %s: avg_excess=%s, remaining=%s, is_on=%s, last_change=%s",
        name, avg_excess, remaining_amps, state.is_on, state.last_change,
    )

    condition_met = _basic_condition(
        app, state, avg_excess, remaining_amps, energy, mode, trace
    )
    _LOGGER.debug("%s condition_met=%s", name, condition_met)

    # Already in the desired state: nothing to do, leave the timer untouched.
    if condition_met == state.is_on:
        return state.is_on

    if condition_met and no_start:
        _LOGGER.debug("%s would start, but there is no grid reading", name)
        trace["reason"] = REASON_MEASUREMENT_LOST
        return False

    # A transition is wanted. Hysteresis only damps changes away from an
    # already-settled state; the first decision (last_change is None) and a
    # change after the window has elapsed both transition immediately.
    hyst_sec = app.hysteresis_seconds
    last_change = state.last_change
    if last_change is not None:
        time_since_change = (now - last_change).total_seconds()
        if time_since_change < hyst_sec:
            _LOGGER.info(
                "%s within hysteresis (%ds); holding state=%s",
                name, int(time_since_change), state.is_on,
            )
            trace["reason"] = REASON_STOP_DELAYED if state.is_on else REASON_START_DELAYED
            trace["wait_seconds"] = int(hyst_sec - time_since_change)
            return state.is_on

    state.is_on = condition_met
    state.last_change = now
    _LOGGER.debug("%s transitioning to %s", name, "on" if condition_met else "off")
    return condition_met


def _off_peak_on_grid(app: ApplianceInput, energy: EnergyInput) -> bool:
    """Whether ``off_peak`` mode charges up to the peak limit this cycle: on
    the cheap tariff, after sundown or (a setting) by day as well."""
    return energy.off_peak and (
        app.off_peak_full_by_day or energy.solar_w <= SUNDOWN_SOLAR_W
    )


def _on_grid_power(app: ApplianceInput, energy: EnergyInput) -> bool:
    """Whether the appliance's mode runs it on grid power up to the peak
    limit this cycle: ``forced`` (the car-SoC override and a one-off charge
    included), or
    ``off_peak`` on the cheap tariff (see ``_off_peak_on_grid``)."""
    if app.mode == MODE_UNMANAGED:
        return False
    if effective_mode(app) == MODE_FORCED:
        return True
    return app.mode == MODE_OFF_PEAK and _off_peak_on_grid(app, energy)


def optimize(
    appliances: list[ApplianceInput],
    states: dict[str, ApplianceState],
    excess_amps: float,
    peak_amps: float | None,
    energy: EnergyInput,
    now,
    hold_ramp: bool = False,
    proj_amps: float | None = None,
    measurement_lost: bool = False,
    aim_amps: float | None = None,
    high_proj_amps: float | None = None,
    quarter_offset: float = 0.0,
    claim_priority: int | None = None,
    claim_amps: float = 0.0,
    limit_amps: float | None = None,
    no_start: bool = False,
) -> OptimizeResult:
    """Allocate the surplus across appliances in priority order.

    Mutates ``states`` (hysteresis timers, fixed_amps tracking).
    Call :func:`record_excess` first each cycle to roll the excess into the
    averaging history. Returns the active appliance uids, the draw decided this
    cycle, and the fixed_amps write commands for the shell to apply.

    ``peak_amps`` is the instantaneous grid ceiling (the High limit);
    ``proj_amps`` the projected one for the rest of the quarter (the demand
    side's ``projected_ceiling``, None at the quarter boundary). The lower of
    the two bounds the grid draw, so setpoints are lowered — and as a last
    resort the appliance shed — before the High limit itself is reached. With
    the demand feature on, an appliance shed for peak stays off for the rest
    of its quarter.

    The projected ceiling alone decides whether a RUNNING appliance may stay
    on (the keep ceiling, see ``_Ceilings.keep_ceiling``): a draw above the High limit
    is not a reason to shed while the quarter still ends under the shed limit.
    A running appliance on grid power may also ramp up against it, past the
    High limit, with what is left of the quarter spread over at least
    PEAK_BUDGET_MIN_HORIZON_SECONDS (``_Ceilings.ramp_ceiling``);
    STARTING stays bound by the lower of the two. ``hold_ramp`` (grid reading
    stale) switches both off.

    When even the projection has no room for a running appliance, its shed
    still waits as long as it can: until running it PEAK_SHED_GUARD_SECONDS
    more and switching it off then would no longer end the quarter under the
    shed limit (see ``_Ceilings.shed_can_wait``).

    An appliance WITH A SETPOINT is its own reserve (a peak elsewhere is
    answered by lowering it), so it is judged one step higher than an on/off
    one: its setpoint steers the quarter to the aim limit (``aim_amps``, the
    demand side's ``aim_ceiling``) and whether it may stay on is judged on
    the High limit (``high_proj_amps``, its ``high_ceiling``) instead of the
    shed limit. Without those two (no aim configured, or a recording made
    without them) it is treated like any other appliance, on ``proj_amps``.

    ``quarter_offset`` is how many seconds the meter's quarter runs behind
    the clock (its running average resets that long after :00, :15, ...):
    the position in the quarter and the quarter the shed lockout is keyed on
    follow the meter, which is what is billed.

    Ceilings from the PREVIOUS quarter are not acted on. The demand side
    gives no projection in the first minute of a quarter; one that arrives
    there all the same was worked out seconds before the boundary, where the
    rest-of-quarter rate runs to hundreds of amps. The projections are
    dropped for that cycle and no setpoint is raised: acted on, they raise
    the setpoint at the boundary only to cut it back seconds later.

    ``claim_priority`` and ``claim_amps`` stand for a consumer that is not
    an appliance but sits in the priority order all the same: the home
    battery (see ``ems_core.battery``). The appliances from that priority
    on find the budget that much lower, as if the house drew it; those
    ahead of it do not. A claim that comes before every appliance is simply
    taken off ``excess_amps`` by the caller.

    ``limit_amps`` is what the connection itself may carry (the main fuse),
    a ceiling on the draw of this moment and not on the quarter: whatever
    the quarter has room for, no appliance is started, ramped up or kept on
    past it. It holds without the demand feature too; it is then the only
    ceiling, and opens no grid budget that would not be there without it.

    ``no_start`` (no grid reading this cycle): nothing that is off is
    started. With a surplus of 0 standing in for the reading, a mode that
    runs on grid power would start on the full ceiling, as if the house drew
    nothing.

    ``measurement_lost`` (the grid sensor has been unavailable for a while)
    replaces all of that: the budget is not to be trusted, so nothing is
    decided on it. See ``_hold_at_min``.
    """
    if measurement_lost:
        return _hold_at_min(appliances, states, now)
    return _Cycle(
        appliances, states, excess_amps, peak_amps, energy, now, hold_ramp,
        proj_amps, aim_amps, high_proj_amps, quarter_offset,
        claim_priority, claim_amps, limit_amps, no_start,
    ).run()


@dataclasses.dataclass
class _Plan:
    """What one appliance is judged on this cycle; filled in step by step.

    ``_Cycle._budgets`` sets the mode and the budgets, the peak gate adds
    what it decided, and the setpoint and the decision record read both.
    """

    mode: str                           # the mode it is driven with this cycle
    gap: float = 0.0                    # what it draws under its setpoint
    soc_forced: bool = False            # the car-SoC rule made it `forced`
    charge_once: bool = False           # a one-off charge made it `forced`
    forced_additive: bool = False       # on grid power: solar plus grid room
    solar_avail: float = 0.0            # surplus on hand before its own draw
    forced_budget: float | None = None  # what its gate judges on (grid power)
    ramp_budget: float | None = None    # what its setpoint is scaled to
    reserve: float = 0.0                # minimums of the grid appliances after it
    solar_claimed: float = 0.0          # minimums of the solar appliances ahead
    yielded: float = 0.0                # room the appliances ahead give up for it
    peak_cut: bool = False              # a reduction the peak asks for
    gate_reason: str | None = None      # set when the peak gate keeps it on
    available: float = 0.0              # what it may use, for the decision record
    over_ceiling: bool = False          # a surplus-following setpoint cut for the grid ceiling


class _Cycle:
    """One call of :func:`optimize`: the budget as it is handed out.

    The appliances are taken in priority order (``run``). For each one
    ``_decide`` goes through the steps, every step a method:

    * ``_budgets``     the mode it is driven with and what it may use;
    * ``_locked_out``  shed for peak earlier this quarter;
    * ``_peak_gate``   may it run under the quarter-hour limits;
    * ``_target``      the setpoint it should have;
    * ``_command``     the setpoint write, through the write window;
    * ``_account``     its draw off the budget, and the decision record.

    The grid ceilings are kept in ``_Ceilings``; what the appliances set
    aside for each other is worked out up front (``_grid_reserves``,
    ``_solar_reserves``).
    """

    def __init__(
        self, appliances, states, excess_amps, peak_amps, energy, now, hold_ramp,
        proj_amps, aim_amps, high_proj_amps, quarter_offset,
        claim_priority=None, claim_amps=0.0, limit_amps=None, no_start=False,
    ) -> None:
        self.no_start = no_start
        # A consumer in the priority order that is not an appliance (the
        # home battery): taken off the budget when its place is reached.
        self.claim = (
            (claim_priority, claim_amps)
            if claim_priority is not None and claim_amps > 0 else None
        )
        self.appliances = appliances
        self.states = states
        self.excess_amps = excess_amps
        self.energy = energy
        self.now = now
        self.hold_ramp = hold_ramp
        self.sorted_apps = sorted(appliances, key=lambda a: a.priority)
        self.active: list[str] = []          # appliance uids
        self.active_names: list[str] = []    # display names, for the log lines only
        self.forced: list[str] = []          # uids overridden to `forced` by the car-SoC rule
        self.peak_limited: list[str] = []    # uids the peak logic acted on this cycle
        self.decisions: list[ApplianceDecision] = []   # what was decided per appliance, and why
        self.commands: list[SetFixedAmps] = []
        self.remaining = excess_amps
        self.decided_amps = 0.0

        # Position in the quarter (the meter's), for shedding as late as possible.
        quarter_ts = now.timestamp() - quarter_offset
        self.seconds_left = DEMAND_QUARTER_SECONDS - int(quarter_ts % DEMAND_QUARTER_SECONDS)
        self.stale_ceilings = (
            peak_amps is not None and proj_amps is not None
            and DEMAND_QUARTER_SECONDS - self.seconds_left < DEMAND_PROJECTION_SKIP_SECONDS
        )
        if self.stale_ceilings:
            proj_amps = aim_amps = high_proj_amps = None
        # Whether the demand feature gives a ceiling. Only then is there a
        # grid budget to scale a setpoint into; the connection limit alone
        # bounds, and offers nothing.
        self.quarter_limits = peak_amps is not None
        if peak_amps is not None and limit_amps is not None:
            peak_amps = min(peak_amps, limit_amps)
        self.ceilings = _Ceilings(
            peak_amps, proj_amps, aim_amps, high_proj_amps, hold_ramp, self.seconds_left,
            limit_amps,
        )
        # The quarter the shed lockout is keyed on; only meaningful with the
        # demand feature (an instantaneous ceiling) on.
        self.this_quarter = (
            int(quarter_ts // DEMAND_QUARTER_SECONDS) if peak_amps is not None else None
        )
        (
            self.reserve_below, self.lower_running, self.reserved, self.mixed,
        ) = _grid_reserves(
            self.sorted_apps, states, energy, excess_amps,
            peak_amps, proj_amps, aim_amps, self.this_quarter,
        )
        # What the appliances handled so far draw above their minimum on grid
        # power with a setpoint: room they give up when asked. A running
        # appliance whose minimum is set aside is judged with it — the question
        # for it is whether the minimums fit, not whether the appliance ahead
        # has already come down this cycle.
        self.give = 0.0
        self.solar_claimed_above, self.solar_reserve_below = _solar_reserves(
            self.sorted_apps, states, energy, excess_amps, peak_amps
        )

    def run(self) -> OptimizeResult:
        c = self.ceilings
        _LOGGER.debug(
            "optimize: %d appliance(s) in priority order | excess=%.2f A | peak headroom=%s",
            len(self.sorted_apps), self.remaining,
            "off" if c.peak is None else f"{c.peak:.2f} A",
        )
        for app in self.sorted_apps:
            if self.claim is not None and app.priority >= self.claim[0]:
                _LOGGER.debug(
                    "  - claim ahead of %s: %.2f A off the budget", app.name, self.claim[1]
                )
                self.remaining -= self.claim[1]
                self.excess_amps -= self.claim[1]
                self.claim = None
            self._decide(app)

        # One pass over ALL appliances (unmanaged and peak-gated ones included) so an
        # appliance that stops being active always resets its not-consuming timer.
        active_set = set(self.active)
        flagged = [
            app.uid for app in self.appliances
            if not_consuming(app, self.states.setdefault(app.uid, ApplianceState()),
                             app.uid in active_set, self.now)
        ]
        if flagged:
            _LOGGER.debug("switched on but not consuming: %s", flagged)

        _LOGGER.debug(
            "optimize done: active=%s | leftover excess=%.2f A | leftover peak=%s",
            self.active_names, self.remaining,
            "off" if c.peak is None else f"{c.peak:.2f} A",
        )
        # Acting on an appliance that draws nothing lowers no load: it is no
        # peak action, and must not hold the High announcement (see `draws_nothing`).
        by_uid = {a.uid: a for a in self.appliances}
        self.peak_limited = [
            u for u in self.peak_limited if u not in by_uid or not draws_nothing(by_uid[u])
        ]
        return OptimizeResult(
            active=self.active, decided_amps=self.decided_amps, fixed_amps_commands=self.commands,
            forced=self.forced, not_consuming=flagged, peak_limited=self.peak_limited,
            decisions=self.decisions,
        )

    def _decide(self, app: ApplianceInput) -> None:
        """Everything for one appliance: its decision, command and draw."""
        name = app.name
        if app.mode == MODE_UNMANAGED:
            _LOGGER.debug("  - %s: unmanaged, left alone", name)
            self.decisions.append(ApplianceDecision(
                app.uid, app.entity_on, REASON_UNMANAGED, mode=app.mode,
            ))
            return
        state = self.states.setdefault(app.uid, ApplianceState())
        p = self._budgets(app, state)
        if self._locked_out(app, state, p):
            return
        if not self._peak_gate(app, state, p):
            return
        trace: dict = {}
        if _should_run(
            app, state, self.remaining, self.excess_amps, self.energy, self.now, p.mode, trace,
            avg_offset=p.solar_claimed, no_start=self.no_start,
        ):
            self.active.append(app.uid)
            self.active_names.append(name)
            scaled = self._target(app, state, p)
            commanded = self._command(app, state, p, scaled)
            self._account(app, p, trace, scaled, commanded)
        else:
            _LOGGER.debug("  - %s (mode=%s): OFF, run condition not met", name, p.mode)
            self.decisions.append(ApplianceDecision(
                app.uid, False, trace.get("reason", REASON_NO_SURPLUS), mode=p.mode,
                available=p.available, wait_seconds=trace.get("wait_seconds"),
            ))
            state.forget_setpoint()

    def _budgets(self, app: ApplianceInput, state: ApplianceState) -> _Plan:
        """The mode the appliance is driven with and the budgets it may use."""
        c = self.ceilings
        name = app.name
        p = _Plan(mode=app.mode)
        # The projection this appliance is judged on: the High limit for one
        # with a setpoint (it can be lowered, so it is its own reserve), the
        # shed limit for an on/off one — and for all of them while an on/off
        # one runs on grid power (`mixed`).
        c.select(app.has_fixed_amps and not self.mixed, state.is_on)
        p.gap = _learn_setpoint_gap(app, state, self.now)

        # Car-SoC override: resolved ONCE here and threaded down into the run
        # condition, so the budget path and _should_run agree — a forced
        # car must draw the additive solar+grid budget, not solar only. Recorded
        # before the hard peak gate on purpose: "forced" then reads as "EMS wants
        # to force-charge", even when the quarter-hour cap keeps the charger off.
        p.soc_forced = force_charge_active(app)
        if p.soc_forced:
            p.mode = MODE_FORCED
            self.forced.append(app.uid)
        elif charge_once_active(app):
            # A one-off charge: driven as `forced` the same way, but not
            # reported as the car-SoC rule.
            p.charge_once = True
            p.mode = MODE_FORCED
        if p.soc_forced != state.force_charging:
            state.force_charging = p.soc_forced
            if p.soc_forced:
                _LOGGER.info(
                    "%s: car SoC %s%% < %s%% while plugged in — forcing grid charge",
                    name, app.soc, app.force_charge_below_soc,
                )
            else:
                _LOGGER.info(
                    "%s: car SoC %s%% >= %s%% — force charge released, back to mode=%s",
                    name, app.soc, app.force_charge_below_soc, app.mode,
                )
        # In `forced` mode, solar surplus and the grid peak-headroom are ADDITIVE
        # — solar is used on top of grid power (the grid part still bounded by the
        # peak/High limit). Other modes use solar only, capped by the headroom.
        # An `off_peak` appliance behaves like forced too, but only during
        # off-peak hours at sundown (no solar to follow): cheap night grid should
        # charge it at full rate up to the peak limit, not dribble at min_amps.
        # With `off_peak_full_by_day` it does so by day as well.
        off_peak_grid = p.mode == MODE_OFF_PEAK and _off_peak_on_grid(app, self.energy)
        p.forced_additive = (p.mode == MODE_FORCED or off_peak_grid) and self.quarter_limits
        p.solar_avail = max(self.remaining, 0.0)
        if p.forced_additive:
            # Solar is used freely; the grid portion is bounded by the
            # tighter ceiling (see `ceiling`) — the projected one keeps the
            # quarter under the High limit by the shed margin.
            grid_headroom = max(c.ceiling(), 0.0)
            p.forced_budget = self.remaining + grid_headroom
            # What a RUNNING appliance's setpoint is scaled against: the
            # quarter's budget beyond the High limit where the projection
            # allows it (see `ramp_ceiling`). The peak gate keeps judging on
            # `forced_budget`, so a start is never granted the extra and a
            # draw over the High limit stays visible as peak-limited.
            # Less what the appliances after it have set aside (their
            # minimum), so it does not ramp into their room.
            # Not for a first setpoint (none written yet, as after a
            # restart): that one is written in one go, not in steps, so it
            # stays at what the High limit allows and climbs from there.
            p.reserve = self.reserve_below.get(app.uid, 0.0)
            ramp = c.ramp_ceiling()
            if app.has_fixed_amps and state.last_fixed_amps is None and c.peak is not None:
                ramp = min(ramp, c.peak)
            p.ramp_budget = (
                self.remaining + max(ramp, 0.0) if state.is_on else p.forced_budget
            ) - p.reserve
        else:
            p.forced_budget = None
            p.ramp_budget = None
            p.reserve = 0.0
        # What the solar appliances ahead of it need at their minimum: off
        # the averaged surplus its run condition is judged on.
        p.solar_claimed = 0.0 if p.forced_additive else self.solar_claimed_above.get(app.uid, 0.0)
        return p

    def _locked_out(self, app: ApplianceInput, state: ApplianceState, p: _Plan) -> bool:
        """True when the appliance stays off: shed for peak earlier this quarter."""
        name = app.name
        # Shed for peak earlier this quarter: stay off until the next one. A
        # restart would meet the same tight projection and be shed again a
        # few cycles later — that is the on/off sawing this exists to stop.
        if self.this_quarter is not None and state.peak_shed_quarter is not None:
            if state.peak_shed_quarter != self.this_quarter:
                state.peak_shed_quarter = None
            elif not state.is_on:
                _LOGGER.debug(
                    "  - %s: OFF, shed for peak this quarter; locked out until the next quarter",
                    name,
                )
                # Nothing plugged in: say so. The peak is not what keeps it off.
                self.decisions.append(ApplianceDecision(
                    app.uid, False,
                    REASON_PEAK_LOCKOUT if app.connected else REASON_NOT_CONNECTED,
                    mode=p.mode, wait_seconds=self.seconds_left if app.connected else None,
                ))
                return True
        return False

    def _peak_gate(self, app: ApplianceInput, state: ApplianceState, p: _Plan) -> bool:
        """Whether the appliance may run under the quarter-hour limits.

        False when it is kept off or shed: the decision is recorded here.
        True otherwise; ``p.gate_reason`` and ``p.peak_cut`` say what the
        gate asks of a running appliance (keep, throttle, a shed that waits).
        """
        c = self.ceilings
        name = app.name
        min_a = app.min_amps
        # Hard peak cap: if the appliance can't reach its minimum from the budget
        # it may use, it can't run. An OFF appliance is blocked at once. A
        # RUNNING one is shed only after PEAK_GATE_SHED_CYCLES consecutive short
        # cycles (debounce): its own draw comes back into the budget from a
        # power sensor that lags the grid meter, so the first cycle after a
        # start sees the full import but only part of the add-back and the
        # budget reads short for one cycle. Falling through in the grace cycles
        # throttles it to min_amps (the budget is below min, so `scaled_amps`
        # floors there) — a real overload is curbed immediately, only the
        # switch-off waits. When the shed does happen the state machine is kept
        # consistent: the transition is recorded so re-activation is damped by
        # the on/off hysteresis (no 10s relay flapping when headroom hovers
        # around min), and the setpoint tracking is cleared so it comes back
        # with a fresh write instead of the stale value.
        #
        # The budget a solar mode may use is the SIGNED surplus plus the grid
        # headroom, not the headroom alone: the demand ceiling is a grid-import
        # allowance (the same reasoning the deduction in `_account` applies), so
        # surplus-funded draw must not be gated on it. Without the solar term a
        # sunny appliance would be switched off whenever the quarter-hour
        # headroom falls under min_amps, despite importing nothing. The headroom still
        # matters here because a solar mode DOES import when the surplus is
        # below min_amps — `scaled_amps` floors the setpoint at min_a — and that
        # top-up is what this gate bounds.
        #
        # SIGNED, not clamped at 0: a negative `remaining` is what the house is
        # already importing (the add-back has restored the appliance's own
        # draw, so it is base load only). The ceiling is the High limit as a
        # fixed grid ceiling — see the coordinator's `_get_peak_amps` — and
        # that is only a ceiling if the current import counts against it.
        # Clamped at 0, a charger could start into a base load that is already
        # over the High limit: the gate would read the full ceiling. The
        # forced path nets the import out the same way
        # (`forced_budget = remaining + headroom`).
        #
        # What the budget must cover is min_amps — except for a RUNNING on/off
        # appliance (no setpoint to throttle), which draws what it draws: there
        # the measured draw is the need when it is above min_amps. Judged on
        # min_amps alone, a plug drawing 9 A on an 8.2 A minimum would pass
        # the gate with 0.2 kW it does not have, and the quarter could end
        # over the shed limit while the gate reads "fits". Never below
        # min_amps: a power sensor lagging after a start must not loosen the
        # gate.
        #
        # A RUNNING appliance with a setpoint is throttled to min_amps before
        # it is shed: while its setpoint is still above the minimum the short
        # budget is answered with that write (at once — see `peak_cut` in `_command`),
        # the debounce does not count, and whether the shed can wait is
        # judged on min_amps, the draw it is being brought down to, not on
        # the current it still draws this cycle. Only a setpoint already at
        # the minimum leaves the shed as the last resort.
        p.yielded = 0.0       # room the appliances ahead give up for this one
        p.peak_cut = False    # a reduction the peak asks for: skips the write window
        p.gate_reason = None  # set when the peak gate keeps a running appliance on
        p.available = self.remaining   # what it may use, for the decision record
        if c.peak is not None:
            reachable = p.forced_budget if p.forced_additive else self.remaining + c.ceiling()
            p.yielded = self.give if state.is_on and app.uid in self.reserved else 0.0
            reachable += p.yielded
            p.available = reachable
            need = min_a
            setpoint = (
                state.last_fixed_amps if state.last_fixed_amps is not None
                else app.fixed_amps_value
            )
            # "Above the minimum" means the cut to min will really be written:
            # the setpoint quantiser holds a value within half a step of the
            # target (its deadband), so a setpoint that close to min_amps is
            # AT the minimum for this purpose. Judged on `> min_a` alone, a
            # 9.1 A setpoint on a 9 A minimum would stay "being throttled"
            # for ever and never be shed.
            above_min = (
                app.has_fixed_amps and state.is_on
                and setpoint is not None
                and setpoint - min_a > app.fixed_amps_step / 2
            )
            if (
                not app.has_fixed_amps and state.is_on and app.entity_on
                and app.measured_amps is not None
            ):
                need = max(min_a, app.measured_amps)
            # The same budget against the keep ceiling: what a running
            # appliance may be held on with (never used to start or ramp up).
            keep = c.keep_ceiling()
            if keep is None:
                keep_reachable = None
            elif p.forced_additive:
                keep_reachable = self.remaining + max(keep, 0.0) + p.yielded
            else:
                keep_reachable = self.remaining + keep + p.yielded
            if reachable >= need:
                state.peak_gate_low_cycles = 0
            elif above_min and not self.hold_ramp and c.cut_can_wait(
                app.measured_amps
                if app.measured_amps is not None and app.entity_on else setpoint,
                min_a, self.remaining - p.reserve + p.yielded,
            ):
                # Before the keep branch below on purpose: that one cuts the
                # setpoint to what this cycle allows, and one reading is not
                # worth that. The car's own draw shows on the grid meter a
                # cycle before its power sensor reports it, so at a start the
                # house seems to draw that much more for one cycle.
                # No room for it this cycle, but it can still make up for
                # that later in the quarter (see `cut_can_wait`): no
                # throttle to min for what may be a kettle. Falls through to
                # the planned setpoint (`_target`), which a short burst does not
                # move.
                state.peak_gate_low_cycles = 0
            elif (
                state.is_on and draws_nothing(app)
                and (
                    (keep_reachable is not None and keep_reachable >= need)
                    # No projection (the first minute of a quarter): judged
                    # as the shed-deferral below judges it, the High limit
                    # standing in. What would follow here is exactly that
                    # "shed deferred", which for a plug that draws nothing
                    # is no shed at all: it appeared for one cycle at every
                    # quarter boundary and was gone once the projection
                    # came back.
                    or (c.proj is None and c.shed_can_wait(need, self.remaining + p.yielded))
                )
            ):
                # An appliance that is switched on and draws nothing (no
                # car at the plug, or a full one). Its minimum would not
                # fit under the High limit this moment, but the quarter has
                # room for it, so it stays on — and nothing is over any
                # limit, nothing is cut and nothing is to be reported. Told
                # as "over the High limit, the quarter still has room" it
                # would trade places with its mode's reason in the decision
                # log at every swing of the house load around the limit
                # (Hogeheide, 26/12: a full car at the Peblar beside a
                # cycling hob, every 10 to 30 s for an hour).
                #
                # A charger with a setpoint as much as an on/off plug: it
                # is not throttled here, but `_target` still bounds its
                # setpoint by what fits under the ceiling now (at least
                # min) and `_idle` keeps it from rising, so a car that
                # starts drawing starts no higher than the budget allows.
                # That bound is the throttle for a setpoint above the
                # minimum too; a cut of a setpoint nothing follows takes
                # nothing off the grid, so it is not written at once.
                state.peak_gate_low_cycles = 0
            elif state.is_on and keep_reachable is not None and keep_reachable >= need:
                # Over the instantaneous ceiling, but the quarter still ends
                # under the shed limit with this appliance running: keep it.
                # It falls through: a setpoint is scaled to what the quarter
                # allows (`ramp_budget`, at least min) and an on/off plug simply
                # stays on. No shed debounce runs — that counts only cycles in
                # which even the quarter has no room.
                state.peak_gate_low_cycles = 0
                p.peak_cut = True
                p.gate_reason = REASON_PEAK_KEEP
                self.peak_limited.append(app.uid)
                _LOGGER.info(
                    "%s: over the instantaneous ceiling (%.1f A available < %.1f A needed) "
                    "but the quarter has room (%.1f A projected); kept on",
                    name, reachable, need, keep_reachable,
                )
            elif state.is_on and not above_min and kept_idle(app):
                # No room, not even in the quarter, but it draws nothing and
                # is set to stay on then. Nothing is cut, so nothing is
                # reported. A setpoint above the minimum is throttled first
                # (below), so a car that starts drawing starts at the minimum.
                state.peak_gate_low_cycles = 0
            elif state.is_on and self.lower_running.get(app.uid):
                # No room for it, but an appliance after it in priority is
                # still on: that one gives way first (its own gate sees an
                # even shorter budget and throttles, then sheds it). This one
                # goes to its minimum meanwhile and is not shed, and its
                # shed debounce does not count, until the other is off.
                state.peak_gate_low_cycles = 0
                p.peak_cut = True
                p.gate_reason = REASON_PEAK_THROTTLE if above_min else REASON_PEAK_SHED_DEFERRED
                self.peak_limited.append(app.uid)
                _LOGGER.info(
                    "%s: budget too low (%.1f A available < %.1f A needed); a "
                    "lower-priority appliance is still on and gives way first",
                    name, reachable, need,
                )
            elif above_min:
                # Throttle first: the setpoint goes to min this cycle (the
                # budget is below min, so `scaled_amps` floors there) and
                # the shed is not on the table until that has been tried.
                state.peak_gate_low_cycles = 0
                p.peak_cut = True
                p.gate_reason = REASON_PEAK_THROTTLE
                self.peak_limited.append(app.uid)
                _LOGGER.info(
                    "%s: budget too low (%.1f A available < %.1f A needed) at a "
                    "setpoint of %.1f A; throttling to min before any shed",
                    name, reachable, need, setpoint,
                )
            elif state.is_on and c.shed_can_wait(
                # What it really draws (the setpoint is at min here; the
                # charger may still be on its way down to it).
                max(need, app.measured_amps or 0.0) if app.entity_on else need,
                self.remaining + p.yielded,
            ):
                # No room for it to the end of the quarter, but the house
                # alone still leaves some: shed as late as possible. Falls
                # through like the keep branch (setpoint floored at min).
                state.peak_gate_low_cycles = 0
                p.peak_cut = True
                p.gate_reason = REASON_PEAK_SHED_DEFERRED
                self.peak_limited.append(app.uid)
                _LOGGER.info(
                    "%s: budget too low (%.1f A available < %.1f A needed), shed "
                    "deferred — %d s left and the house alone still fits the quarter",
                    name, reachable, need, self.seconds_left,
                )
            elif state.is_on and state.peak_gate_low_cycles + 1 < PEAK_GATE_SHED_CYCLES:
                state.peak_gate_low_cycles += 1
                p.peak_cut = True
                p.gate_reason = REASON_PEAK_SHED_PENDING
                self.peak_limited.append(app.uid)
                _LOGGER.info(
                    "%s: budget too low (%.1f A solar+grid available < %.1f A needed) "
                    "for %d/%d cycles; throttling to min, not shedding yet",
                    name, reachable, need, state.peak_gate_low_cycles, PEAK_GATE_SHED_CYCLES,
                )
            else:
                self._refuse(app, state, p, reachable, need)
                return False
        else:
            state.peak_gate_low_cycles = 0
        return True

    def _refuse(
        self, app: ApplianceInput, state: ApplianceState, p: _Plan,
        reachable: float, need: float,
    ) -> None:
        """No room under the peak limit: keep the appliance off, or shed it.

        Records the decision; a running appliance is switched off and locked
        out for the rest of the quarter.
        """
        name = app.name
        _LOGGER.debug(
            "  - %s (mode=%s): OFF, budget too low (%.1f A solar+grid available < %.1f A needed)",
            name, p.mode, reachable, need,
        )
        if state.is_on:
            reason = REASON_PEAK_SHED
        elif not app.connected:
            # Nothing plugged in: that, not the peak, is why it is off,
            # however high the house load is.
            reason = REASON_NOT_CONNECTED
        else:
            # The peak is the reason only when the mode would start
            # it. A charger its mode keeps off anyway keeps that
            # reason: otherwise the decision would flip between "below
            # breakeven" and "no room under the peak limit" with every
            # swing of the house load, a new log entry each time.
            blocked_trace: dict = {}
            wanted = _basic_condition(
                app, state,
                _averaged_excess(app, state, self.excess_amps) - p.solar_claimed,
                self.remaining, self.energy, p.mode, blocked_trace,
            )
            reason = (
                REASON_PEAK_BLOCKED if wanted
                else blocked_trace.get("reason", REASON_NO_SURPLUS)
            )
        self.decisions.append(ApplianceDecision(
            app.uid, False, reason, mode=p.mode,
            available=reachable if reason != REASON_NOT_CONNECTED else None,
        ))
        if state.is_on:
            state.is_on = False
            state.last_change = self.now
            self.peak_limited.append(app.uid)
            state.peak_shed_quarter = self.this_quarter
            _LOGGER.info(
                "%s: shed for the quarter-hour peak (%.1f A available < %.1f A needed)%s",
                name, reachable, need,
                "; locked out until the next quarter" if self.this_quarter is not None else "",
            )
        state.forget_setpoint()

    def _target(self, app: ApplianceInput, state: ApplianceState, p: _Plan) -> float:
        """The setpoint the appliance should have (amps), before the write window."""
        c = self.ceilings
        min_a = app.min_amps
        planned = False     # the setpoint follows the plan, not this cycle
        if p.forced_additive:
            budget = p.ramp_budget
            # Plan it on the median surplus while the appliance can
            # still make up for whatever this cycle shows (see
            # PLAN_BASE_SECONDS). Not when the peak gate has
            # already spoken, nor on a stale grid reading.
            if (
                app.has_fixed_amps and state.last_fixed_amps is not None
                and p.gate_reason is None and not self.hold_ramp
                and c.cut_can_wait(
                    app.measured_amps
                    if app.measured_amps is not None and app.entity_on
                    else state.last_fixed_amps,
                    min_a, self.remaining - p.reserve + p.yielded,
                )
            ):
                planned = True
                budget += _plan_excess(state, self.excess_amps) - self.excess_amps
            scaled = scaled_amps(min_a, app.max_amps, budget)
            # What it should DRAW; the setpoint that gets it there is
            # that plus what the appliance runs under its setpoint. Not
            # at the minimum: a throttle to min is a throttle to min.
            if scaled > min_a:
                scaled = min(scaled + p.gap, float(app.max_amps))
            # The band: a planned setpoint moves only when it is worth a
            # write, and does not sprint for the last of the budget.
            if planned:
                last = state.last_fixed_amps
                if scaled > last and self.seconds_left <= PLAN_NO_SPRINT_SECONDS:
                    # The rate the High limit allows, as a setpoint.
                    flat = budget - c.ramp_ceiling() + c.peak + p.gap
                    scaled = max(last, min(scaled, flat))
                if scaled >= app.max_amps:
                    pass    # the maximum is always worth reaching
                elif scaled > last:
                    worth = PLAN_RAISE_WORTH_AMPS * DEMAND_QUARTER_SECONDS / self.seconds_left
                    if scaled - last < max(PLAN_RAISE_MIN_AMPS, worth):
                        scaled = last
                elif last - scaled < PLAN_LOWER_MIN_AMPS:
                    scaled = last
            # A lowering late in the quarter that takes next to nothing
            # off it is not written (see PLAN_LOWER_WORTH_AMPS). What the
            # peak gate asks for is.
            last = state.last_fixed_amps
            if (
                last is not None and scaled < last
                and p.gate_reason is None and not self.hold_ramp
                and (last - scaled) * self.seconds_left / DEMAND_QUARTER_SECONDS
                < PLAN_LOWER_WORTH_AMPS
            ):
                scaled = last
            # Bound by the grid ceiling rather than by max_amps: a lower
            # setpoint here is the peak asking for it.
            if p.ramp_budget < app.max_amps:
                p.peak_cut = True
        else:
            # Less the minimum of the solar appliances after it.
            scaled = scaled_amps(
                min_a, app.max_amps,
                self.remaining - self.solar_reserve_below.get(app.uid, 0.0),
            )
            if c.peak is not None:
                # Same signed surplus-plus-grid bound as the peak gate — NOT
                # the grid headroom alone, which would throttle a setpoint
                # the sun is paying for (a 20 A surplus chopped to a 15 A
                # demand ceiling while the meter reads zero import).
                #
                # With today's `scaled_amps` this is an invariant rather than
                # an active throttle (`scaled` is already at most
                # `max(remaining, min_a)`, and the gate guarantees
                # `remaining + c.peak >= min_a` here), so it is kept
                # as a guard on the budget plumbing, not as the mechanism
                # that enforces the demand limit — the peak gate and
                # `critical_shed` do that.
                scaled = max(min(scaled, self.remaining + c.ceiling()), min_a)
                # Over the grid ceiling: what it draws beyond the surplus is
                # more than the quarter allows (a cloud over a charger that
                # was following the sun at 16 A). The setpoint is cut to
                # what the ceiling allows at once, as on grid power; from
                # there it follows the surplus on its usual write window.
                # Not while the appliance can still make up for it (see
                # `cut_can_wait`), and not when the peak gate has already
                # spoken.
                last = state.last_fixed_amps
                cap = max(self.remaining + max(c.ramp_ceiling(), 0.0), float(min_a))
                if (
                    app.has_fixed_amps and last is not None and last > cap
                    and p.gate_reason is None
                    and (self.hold_ramp or not c.cut_can_wait(
                        app.measured_amps
                        if app.measured_amps is not None and app.entity_on else last,
                        min_a, self.remaining,
                    ))
                ):
                    p.over_ceiling = True
                    p.peak_cut = True
                    change = state.last_fixed_amps_change
                    window_open = change is None or (
                        (self.now - change).total_seconds() >= app.fixed_amps_hold_seconds
                    )
                    if not window_open:
                        # Only what the peak asks for; the rest waits for
                        # the window like any move after the sun.
                        scaled = max(scaled, cap)

        if c.limit is not None and app.has_fixed_amps:
            # The connection limit is about this moment: it is not planned,
            # averaged over the quarter or weighed against a write.
            cap = max(self.remaining - p.reserve + c.limit, float(min_a))
            if cap > min_a:
                cap += p.gap
            if scaled > cap:
                scaled = cap
                p.peak_cut = True

        # Grid reading frozen (stale source): never let a running appliance's
        # setpoint climb. The surplus add-back would otherwise feed a runaway
        # (add-back = setpoint → higher budget → higher setpoint → …) when the
        # grid can't confirm the extra draw — the same loop the power-sensor
        # hold guards against. Ramp-DOWN is still allowed. The same clamp
        # serves the post-cut hold: after a grid-ceiling cut (see `_command`) the
        # load that caused it is usually still there, so the setpoint is
        # not chased back up for PEAK_CUT_HOLD_SECONDS.
        in_cut_hold = state.peak_cut_at is not None and self.now < state.peak_cut_at + _PEAK_CUT_HOLD
        # Beside an on/off appliance the first minute of a quarter has no
        # ceiling at its limit (the shed projection starts after it, and
        # the High limit that stands in is above it): the setpoint keeps
        # the rate it ended the last quarter on.
        no_shed_ceiling = self.mixed and p.forced_additive and c.shed is None
        if (
            self.hold_ramp or in_cut_hold or no_shed_ceiling or self.stale_ceilings
        ) and state.last_fixed_amps is not None:
            scaled = min(scaled, state.last_fixed_amps)

        # Up on the lower of now and the recent average, down on now:
        # room that has not lasted a few cycles does not move the
        # setpoint, a shortage does at once.
        if (
            not planned
            and state.last_fixed_amps is not None and scaled > state.last_fixed_amps
        ):
            dip = _recent_excess(state, self.excess_amps) - self.excess_amps
            if dip < 0:
                scaled = max(state.last_fixed_amps, scaled + dip)

        # A car that draws nothing: the setpoint does not go up (see
        # `_idle`). It may still come down, so a car that starts drawing
        # again starts no higher than the budget allowed. The charger
        # stays switched on, so the car can still take power (charging
        # once authorised, preconditioning, the 12 V battery), and a gap
        # learnt while tapering off is the car holding back, not the
        # charger: it is dropped.
        if state.last_fixed_amps is not None and _idle(app):
            scaled = min(scaled, state.last_fixed_amps)
            state.setpoint_gap = 0.0
        # A car that takes well under what it is offered: the same, before
        # it is down to nothing (see `_holds_back`).
        if _holds_back(app, state, self.now):
            scaled = min(scaled, state.last_fixed_amps)
        return scaled

    def _command(
        self, app: ApplianceInput, state: ApplianceState, p: _Plan, scaled: float
    ) -> float | None:
        """Write the setpoint when due; returns the setpoint in effect, or None."""
        c = self.ceilings
        name = app.name
        min_a = app.min_amps
        # Command the setpoint if a fixed_amps entity is configured.
        commanded = None
        if app.has_fixed_amps:
            decision = fixed_amps.decide(
                scaled, min_a, app.max_amps,
                state.last_fixed_amps, state.last_fixed_amps_change,
                self.now, app.fixed_amps_hold_seconds, app.fixed_amps_value,
                # The appliance's own step, with the deadband kept at half a
                # step: the same relationship the defaults have (0.25 of
                # 0.5), so a finer-grained appliance actually tracks finely
                # instead of sitting in a band wider than its own step.
                deadband=app.fixed_amps_step / 2,
                step=app.fixed_amps_step,
                # Setpoint anti-flap with the demand feature on: ramp up
                # in bounded steps (a one-cycle budget glitch then moves
                # the setpoint by at most this much).
                max_step_up=FIXED_AMPS_MAX_STEP_UP if c.peak is not None else None,
                # A reduction for the peak does not wait for the hold
                # window (two minutes at the old current is what the
                # quarter cannot afford), only for the short settle time.
                down_interval=PEAK_CUT_SETTLE_SECONDS if p.peak_cut else None,
                # A ramp on grid power is not a setpoint chasing the sun:
                # it steps up on the short ramp interval.
                up_interval=FIXED_AMPS_RAMP_UP_SECONDS if p.forced_additive else None,
            )
            # A grid-ceiling cut: the setpoint came from the grid budget
            # — neither floored at min_amps nor capped at max_amps — and
            # went down, so a base-load step or the quarter tightening
            # pushed it. That opens the post-cut hold in `_target`. A grace-cycle
            # throttle is floored at min and so never counts (the stale
            # add-back after a start must recover at once); a setpoint
            # that follows the surplus counts only when it was over the
            # ceiling (`over_ceiling`).
            # (judged on the gate's budget, so a setpoint the aim margin
            # floors at min while the gate still passes counts as a cut.)
            ceiling_bound = p.over_ceiling or (
                p.forced_additive and p.forced_budget > min_a
                and p.ramp_budget < app.max_amps
            )
            wrote_down = (
                decision.write_value is not None
                and state.last_fixed_amps is not None
                and decision.write_value < state.last_fixed_amps
            )
            if ceiling_bound and wrote_down:
                state.peak_cut_at = self.now
                self.peak_limited.append(app.uid)
                _LOGGER.info(
                    "%s: setpoint cut %.1f -> %.1f A for the grid ceiling; "
                    "no ramp-up for %ds",
                    name, state.last_fixed_amps, decision.write_value,
                    PEAK_CUT_HOLD_SECONDS,
                )
            if decision.write_value is not None:
                state.last_fixed_amps = decision.write_value
                state.last_fixed_amps_change = self.now
                self.commands.append(SetFixedAmps(app.uid, decision.write_value))
            commanded = decision.effective
        return commanded

    def _account(
        self, app: ApplianceInput, p: _Plan, trace: dict,
        scaled: float, commanded: float | None,
    ) -> None:
        """Take the appliance's draw off the budget and record the decision."""
        c = self.ceilings
        name = app.name
        min_a = app.min_amps
        # Deduct the draw from the budget: measured, else commanded, else
        # min. The measured value only counts while the appliance is
        # actually running — on the activation cycle an OFF appliance's
        # power sensor reads 0.0, which would deduct nothing and let the
        # same surplus be allocated twice.
        measured = app.measured_amps
        if measured is not None and app.entity_on:
            used = measured
        elif commanded is not None:
            used = commanded
        else:
            used = min_a
        _LOGGER.debug(
            "  - %s (mode=%s): ON, scaled=%.1f A, draw=%.2f A (%s) | budget before: excess=%.2f A peak=%s",
            name, p.mode, scaled, used,
            "measured" if measured is not None else ("setpoint" if commanded is not None else "min_amps"),
            self.remaining,
            "off" if c.peak is None else f"{c.peak:.2f} A",
        )
        self.decided_amps += used
        # Why it runs. What the peak gate did to it comes first; then a
        # setpoint the peak limit holds below what the appliance could
        # take; otherwise the run condition's own reason.
        reason = trace.get("reason", REASON_SOLAR)
        if p.soc_forced and reason == REASON_FORCED:
            reason = REASON_SOC_FORCED
        elif p.charge_once and reason == REASON_FORCED:
            reason = REASON_CHARGE_ONCE
        if p.gate_reason is not None:
            reason = p.gate_reason
        elif reason != REASON_STOP_DELAYED and app.has_fixed_amps and (
            p.over_ceiling
            or (p.forced_additive and p.ramp_budget < app.max_amps)
        ) and not draws_nothing(app):
            # Not for a charger that draws nothing (a full car): the peak
            # limit is not what holds it at 0 A, and the room of an unused
            # quarter grows past its maximum and starts small again at the
            # next, so the reason changed twice a quarter all night.
            reason = REASON_PEAK_LIMITED
        self.decisions.append(ApplianceDecision(
            app.uid, True, reason, mode=p.mode, setpoint=commanded, draw=used,
            available=p.available, wait_seconds=trace.get("wait_seconds"),
        ))
        # A forced appliance's draw is solar first, grid for the rest; a
        # solar mode's draw comes off the surplus in full (its min-floor
        # top-up is the grid part). Peak headroom is GRID-import allowance
        # (the demand math works on grid offtake): only the part of the
        # draw beyond the available solar consumes it. Charging
        # solar-covered draw against it would falsely starve downstream
        # (forced) appliances of grid headroom that is actually untouched.
        solar_used = min(used, p.solar_avail)
        grid_used = max(used - solar_used, 0.0)
        if p.forced_additive and app.has_fixed_amps:
            self.give += max(min(grid_used, used - min_a), 0.0)
        # Each amp comes off once. A solar mode's top-up takes ``remaining``
        # below zero, which is import the next appliance already counts
        # against the ceiling (as it does the house's); taken off the
        # ceiling as well, it was counted twice, and the appliance after a
        # topping-up one was held that much under the limit.
        if p.forced_additive:
            self.remaining -= solar_used
            c.draw(grid_used)
        else:
            self.remaining -= used


class _Ceilings:
    """The grid ceilings of the quarter, drawn down as the budget is handed out.

    ``peak`` is the instantaneous one (the High limit), ``shed``, ``high``
    and ``aim`` the projections to the shed, High and aim limit for the rest
    of the quarter. ``proj`` is the projection the appliance in hand is
    judged on (``select``). All are None when they do not apply.
    """

    def __init__(self, peak_amps, proj_amps, aim_amps, high_proj_amps, hold_ramp, seconds_left,
                 limit_amps=None):
        # Two ceilings, the effective one being the lower. The instantaneous one
        # is the High limit itself; the projected one aims the quarter at the
        # shed limit (High − the shed margin), which is the only safety: in a
        # steady quarter it binds from the first minute and keeps the estimate
        # under High, so no extra reserve is held back on the instantaneous
        # ceiling. The projection can
        # only tighten: late in a quarter that started quietly it allows far more
        # than the High limit, and the minimum keeps the instantaneous bound as
        # the cap — the average so far is below High then, so drawing at High for
        # the rest still ends below it. Both are drawn down by the grid draw
        # allocated. That minimum is what an appliance may START or RAMP UP
        # against; whether a running one may STAY on is judged on the projection
        # alone (`keep_ceiling`).
        # The connection's own limit bounds every one of them. Without the
        # demand feature it is the instantaneous ceiling, and the only one.
        self.limit = limit_amps
        self.peak = peak_amps if peak_amps is not None else limit_amps
        self.shed = proj_amps if peak_amps is not None else None
        # The same two for an appliance with a setpoint: the projection to the
        # High limit (what it is kept on against) and to the aim limit (what its
        # setpoint is scaled to). `proj` is rebound per appliance to the
        # projection that applies to it; all are drawn down together.
        self.proj = self.shed
        self.high = (
            high_proj_amps if self.shed is not None and not hold_ramp else None
        )
        self.aim = aim_amps if peak_amps is not None else None
        self.throttlable = False     # the appliance in hand has a setpoint
        self.hold_ramp = hold_ramp
        self.seconds_left = seconds_left
        self.guard_seconds = min(PEAK_SHED_GUARD_SECONDS, seconds_left)
        # Late in the quarter, what a projection allows beyond the High limit
        # is taken as if PEAK_BUDGET_MIN_HORIZON_SECONDS were left: this is
        # the share of that extra which remains.
        self.spread = seconds_left / max(seconds_left, PEAK_BUDGET_MIN_HORIZON_SECONDS)
        if self.shed is not None:
            _LOGGER.debug(
                "peak ceiling: instantaneous %.2f A, projected %.2f A for the rest of the quarter",
                self.peak, self.shed,
            )

    def select(self, throttlable: bool, is_on: bool) -> None:
        """Set the projection the appliance in hand is judged on.

        The High limit for a running appliance with a setpoint
        (``throttlable``), the shed limit otherwise.
        """
        self.throttlable = throttlable
        # Only while it runs: a start is judged on the shed limit like any
        # other. Started against the High limit, two chargers at their
        # minimum can end a quarter right at it.
        self.proj = (
            self.high
            if throttlable and is_on and self.high is not None
            else self.shed
        )
        # A start in the first minute of a quarter, where the shed
        # projection has not begun: the aim limit (flat there) stands in,
        # not the High limit alone.
        if not is_on and self.proj is None and self.aim is not None:
            self.proj = self.aim

    def draw(self, grid_used: float) -> None:
        """Take an appliance's grid draw off every ceiling."""
        if self.limit is not None:
            self.limit -= grid_used
        if self.peak is not None:
            self.peak -= grid_used
            if self.shed is not None:
                self.shed -= grid_used
            if self.high is not None:
                self.high -= grid_used
            if self.aim is not None:
                self.aim -= grid_used

    def ceiling(self) -> float:
        """Grid headroom still available: the tighter of the two ceilings."""
        if self.proj is None:
            return self.peak
        return min(self.peak, self.proj)

    def keep_ceiling(self) -> float | None:
        """The ceiling a RUNNING appliance is kept on against, or None.

        The projected ceiling by itself: it is the quarter estimate turned
        into amps (drawing exactly this for the rest of the quarter ends it at
        the shed limit), so late in a quarter that started quietly it sits
        well above the High limit. Shedding on the instantaneous bound then
        throws away room the quarter still has: a plug would be cut at an
        estimate well under the shed limit because the momentary draw passed
        the High limit. None when it does not loosen
        anything: no projection (first minute of a quarter), a frozen grid
        reading (``hold_ramp`` — the projection is only as good as the meter
        behind it), or a projection at or under the instantaneous ceiling.
        """
        if self.proj is None or self.hold_ramp:
            return None
        keep = self.proj if self.limit is None else min(self.proj, self.limit)
        return keep if keep > self.peak else None

    def ramp_ceiling(self) -> float:
        """Grid headroom a RUNNING appliance's setpoint is scaled against.

        The aim ceiling: the draw that ends the quarter at the aim limit, a
        little under the High limit (the shed decisions judge on the limit
        above it, which is what separates "throttle" from "shed"). It comes
        from the demand side ready-made, on the same clock as the other
        ceilings. Where it is the looser of the two ceilings (the quarter
        started quietly and has budget left that the High limit would leave
        unused) it takes the setpoint past the High limit, to what the
        quarter still has room for. Only that part is bounded in time: the
        leftover is spread over at least PEAK_BUDGET_MIN_HORIZON_SECONDS,
        so the last minutes do not turn a little energy into a lot of amps.
        Where the aim ceiling is the tighter one it stands as it is, to the
        second. With a stale grid reading the High limit stays the cap. In
        the first minute of a quarter the aim ceiling is the aim limit
        itself, so the setpoint carries over the boundary at the rate a
        whole quarter can hold.

        Without an aim ceiling (none configured, or an appliance judged on
        the shed limit) the projection in force stands in for it, and the
        High limit in the first minute. Never past the connection limit.
        """
        aim = self.aim if self.throttlable and self.aim is not None else self.proj
        if aim is None:
            return self.peak
        if self.hold_ramp or aim <= self.peak:
            return min(aim, self.peak)
        ramp = self.peak + (aim - self.peak) * self.spread
        return ramp if self.limit is None else min(ramp, self.limit)

    def _over_limit(self, draw: float, base: float) -> bool:
        """Whether ``draw`` on top of ``base`` is over the connection limit now."""
        return self.limit is not None and draw > base + self.limit

    def cut_can_wait(self, draw: float, floor: float, base: float) -> bool:
        """Whether a running appliance's setpoint may be planned, not chased.

        The same reasoning as ``shed_can_wait`` one step earlier. Suppose
        the appliance keeps drawing ``draw`` for a guard period and only then
        goes to ``floor`` (its minimum), the rest of the house drawing what
        it draws now. If the quarter still ends under the limit the appliance
        is kept on against, nothing has to happen this cycle and the setpoint
        can follow the usual surplus (its median) instead of this one reading.

        It can wait as well when the minimum would not save the quarter even
        if it were set this cycle (a kettle on top of a charger: the two do
        not fit, at any setpoint). Cutting to the minimum now then buys
        nothing a cut later does not, the burst is usually over first, and
        what remains as the answer if it is not is switching the appliance
        off: so that must still fit after the guard period.

        In the first minute the High limit stands in for the projection.
        Never while the connection limit is passed: that cannot be made up.
        """
        if self._over_limit(draw, base):
            return False
        ceiling = self.proj if self.proj is not None else self.peak
        room = base + ceiling
        run_on = draw * self.guard_seconds / self.seconds_left
        if run_on + floor * (self.seconds_left - self.guard_seconds) / self.seconds_left <= room:
            return True
        return floor > room and run_on <= room

    def shed_can_wait(self, draw: float, base: float) -> bool:
        """Whether a running appliance's shed can wait another guard period.

        The safety check: suppose it keeps drawing ``draw`` for
        PEAK_SHED_GUARD_SECONDS more and is switched off then, while the rest
        of the house keeps drawing what it draws now. Averaged over the rest
        of the quarter that is ``draw`` times the share of the remaining time
        it still runs, and it must fit what the quarter has left: ``base``
        (the signed surplus — negative while the house imports) plus the
        projected ceiling. As long as it fits, switching off now gains
        nothing that switching off a guard period from now does not, and the
        peak may well have passed by then: a 30 s burst early in a quarter
        would otherwise cost a plug the rest of a quarter that ends far
        under the shed limit. The room shrinks
        every cycle the house stays high, so the shed comes exactly when the
        house alone is about to fill the quarter; near the end of the quarter
        the guard covers all that is left and this is the plain budget check.

        In the first minute there is no projection; the High limit stands in
        for it (the quarter has barely started, so the two are within the shed
        margin of each other and the error is that margin over one minute).
        Off while the grid reading is stale, like the keep ceiling, and
        while the connection limit is passed.
        """
        if self.hold_ramp or self._over_limit(draw, base):
            return False
        ceiling = self.proj if self.proj is not None else self.peak
        return draw * self.guard_seconds / self.seconds_left <= base + ceiling


def _grid_reserves(
    sorted_apps, states, energy, excess_amps, peak_amps, proj_amps, aim_amps, this_quarter,
):
    """What the appliances on grid power set aside for each other.

    Returns ``(reserve_below, lower_running, reserved, mixed)``.
    """
    # Sharing the grid room between appliances. The cycle hands it out
    # in priority order, and left to itself the first appliance with a
    # setpoint takes all of it: a second charger is pushed out and then
    # blocked while part of the quarter stays unused. So before anything is
    # handed out, every appliance that
    # runs on grid power gets its MINIMUM set aside, in priority order:
    #   * one that is running, always — whether it can stay is its own
    #     gate's call, on the real budget;
    #   * one that is off, when its minimum (plus the start margin) still
    #     fits beside the minimums of those ahead of it. The appliances
    #     ahead lower their setpoint first; it starts once the room is
    #     really there.
    # `reserve_below[uid]` is what the appliances after `uid` have set aside:
    # it comes off the budget its setpoint is scaled to, never off what its
    # own gate judges on (the higher priority keeps the first claim on its
    # minimum). `lower_running[uid]`: an appliance after it is on — that one
    # gives way first (see the gate).
    reserve_below: dict[str, float] = {}
    lower_running: dict[str, bool] = {}
    reserved: set[str] = set()      # uids whose minimum is set aside
    # An on/off appliance on grid power is running or about to: it is
    # judged on the shed limit and cannot be throttled, so the appliances
    # with a setpoint steer to that limit too and are judged on it. Steering
    # to the aim limit above it would take the plug's room away and have it
    # shed every quarter, whatever its priority.
    mixed = False
    if peak_amps is not None:
        start_proj = proj_amps if proj_amps is not None else aim_amps
        fit_room = excess_amps + max(
            peak_amps if start_proj is None else min(peak_amps, start_proj), 0.0
        )
        claimed = 0.0
        set_aside: list[tuple[str, float, bool]] = []
        for app in sorted_apps:
            if app.mode == MODE_UNMANAGED or not app.connected:
                continue
            st = states.get(app.uid)
            # One that is on, draws nothing and stays on regardless counts as
            # one that is off: it sets its minimum aside only where that
            # fits, and nothing ahead of it waits for it to give way.
            is_on = st is not None and st.is_on and not kept_idle(app)
            amount = 0.0
            if _on_grid_power(app, energy):
                floor = float(app.min_amps)
                if (
                    not app.has_fixed_amps and is_on and app.entity_on
                    and app.measured_amps is not None
                ):
                    floor = max(floor, app.measured_amps)
                locked = (
                    st is not None and not is_on
                    and st.peak_shed_quarter == this_quarter
                )
                fits = claimed + floor + ON_OFF_HYSTERESIS_AMPS + RESERVE_MARGIN_AMPS <= fit_room
                if is_on or (fits and not locked):
                    amount = floor + RESERVE_MARGIN_AMPS
                    claimed += floor
                    reserved.add(app.uid)
                    if not app.has_fixed_amps:
                        mixed = True
            set_aside.append((app.uid, amount, is_on))
        below, running_below = 0.0, False
        for uid, amount, is_on in reversed(set_aside):
            reserve_below[uid] = below
            lower_running[uid] = running_below
            below += amount
            running_below = running_below or is_on
    return reserve_below, lower_running, reserved, mixed


def _solar_reserves(sorted_apps, states, energy, excess_amps, peak_amps):
    """What the appliances on the surplus set aside for each other.

    Returns ``(solar_claimed_above, solar_reserve_below)``.
    """
    # The same for the appliances that run on the surplus (the solar modes,
    # and `off_peak` by day), with the surplus as the room. Without it the
    # first one takes the whole surplus and the next either stays off beside
    # power going to the grid, or — once on, its run condition looking at
    # the surplus of the whole house — stays on at its minimum on imported
    # power: two `full_solar` chargers on a steady 10 A surplus would import
    # 6 A for as long as it lasts.
    #   * `solar_claimed_above[uid]`: the minimums of the solar appliances
    #     ahead of it. It comes off the AVERAGED surplus its run condition
    #     is judged on, so the last in priority is the one that stops when
    #     the minimums no longer fit.
    #   * `solar_reserve_below[uid]`: what those after it have set aside; it
    #     comes off the surplus its setpoint is scaled to. A running one
    #     always sets its minimum aside; one that is off, when its own run
    #     condition holds on what the minimums ahead of it leave (averaged,
    #     so a cloud gap does not move the others' setpoints). Outside
    #     `full_solar` never more than that average: an appliance that tops
    #     up from the grid does not take surplus the sun is not supplying.
    solar_claimed_above: dict[str, float] = {}
    solar_reserve_below: dict[str, float] = {}
    solar_claimed = 0.0
    solar_held: list[tuple[str, float]] = []
    for app in sorted_apps:
        if app.mode == MODE_UNMANAGED or not app.connected:
            continue
        if peak_amps is not None and _on_grid_power(app, energy):
            continue
        st = states.get(app.uid) or ApplianceState()
        solar_claimed_above[app.uid] = solar_claimed
        avg = _averaged_excess(app, st, excess_amps) - solar_claimed
        amount = float(app.min_amps) + RESERVE_MARGIN_AMPS
        if st.is_on:
            wanted = True
        else:
            # A start needs the on/off margin on top.
            amount += ON_OFF_HYSTERESIS_AMPS
            wanted = _basic_condition(
                # A copy: the probe must not touch the spike bookkeeping.
                app, dataclasses.replace(st, full_solar_spike=True),
                avg - RESERVE_MARGIN_AMPS,
                excess_amps - solar_claimed - RESERVE_MARGIN_AMPS,
                energy, effective_mode(app),
            )
        if wanted:
            if app.mode != MODE_FULL_SOLAR:
                amount = min(amount, max(avg, 0.0))
            solar_claimed += float(app.min_amps)
            solar_held.append((app.uid, amount))
    below = 0.0
    for uid, amount in reversed(solar_held):
        solar_reserve_below[uid] = below
        below += amount
    return solar_claimed_above, solar_reserve_below


def _hold_at_min(
    appliances: list[ApplianceInput],
    states: dict[str, ApplianceState],
    now,
) -> OptimizeResult:
    """The cycle while the grid measurement is lost: hold, at the minimum.

    A running appliance stays on with its setpoint at ``min_amps`` (written
    at once); an on/off appliance is simply left on. Nothing is started and
    nothing is switched off for the budget — a meter that is silent does not
    show an overload, and the Critical backstop still stands behind this.
    Only an appliance whose connected sensor went off is released.

    The cut counts as a grid-driven one (``peak_cut_at``), so when the
    reading is back the setpoint climbs by the usual bounded steps after the
    post-cut hold instead of jumping to the old current.
    """
    active: list[str] = []
    forced: list[str] = []
    decisions: list[ApplianceDecision] = []
    commands: list[SetFixedAmps] = []
    decided_amps = 0.0
    for app in sorted(appliances, key=lambda a: a.priority):
        if app.mode == MODE_UNMANAGED:
            decisions.append(ApplianceDecision(
                app.uid, app.entity_on, REASON_UNMANAGED, mode=app.mode,
            ))
            continue
        state = states.setdefault(app.uid, ApplianceState())
        state.peak_gate_low_cycles = 0
        mode = effective_mode(app)
        if force_charge_active(app):
            forced.append(app.uid)
        if not state.is_on or not app.connected:
            reason = REASON_MEASUREMENT_LOST if app.connected else REASON_NOT_CONNECTED
            if state.is_on:
                state.is_on = False
                state.last_change = now
            state.forget_setpoint()
            decisions.append(ApplianceDecision(app.uid, False, reason, mode=mode))
            continue
        min_a = float(app.min_amps)
        setpoint = None
        if app.has_fixed_amps:
            setpoint = min_a
            current = (
                state.last_fixed_amps if state.last_fixed_amps is not None
                else app.fixed_amps_value
            )
            entity_differs = (
                app.fixed_amps_value is not None and app.fixed_amps_value != min_a
            )
            if current is None or current != min_a or entity_differs:
                if current is None or current > min_a:
                    state.peak_cut_at = now
                    _LOGGER.info(
                        "%s: grid measurement lost; setpoint %s -> min %.1f A until it is back",
                        app.name, "?" if current is None else f"{current:.1f} A", min_a,
                    )
                state.last_fixed_amps = min_a
                state.last_fixed_amps_change = now
                commands.append(SetFixedAmps(app.uid, min_a))
        used = app.measured_amps if app.measured_amps is not None and app.entity_on else min_a
        active.append(app.uid)
        decided_amps += used
        decisions.append(ApplianceDecision(
            app.uid, True, REASON_MEASUREMENT_LOST, mode=mode,
            setpoint=setpoint, draw=used,
        ))
    active_set = set(active)
    flagged = [
        app.uid for app in appliances
        if not_consuming(app, states.setdefault(app.uid, ApplianceState()),
                         app.uid in active_set, now)
    ]
    return OptimizeResult(
        active=active, decided_amps=decided_amps, fixed_amps_commands=commands,
        forced=forced, not_consuming=flagged, decisions=decisions,
    )


def critical_shed(
    appliances: list[ApplianceInput],
    states: dict[str, ApplianceState],
    now,
    quarter_offset: float = 0.0,
) -> ShedResult:
    """Shed load on critical demand, gracefully.

    Each running appliance above its minimum (with an adjustable fixed_amps
    setpoint) is throttled to ``min_amps`` and kept on; appliances already at the
    minimum, or without an adjustable setpoint, are switched off, except one that
    draws nothing and is set to stay on then (``kept_idle``). Returns the
    kept appliance uids/amps and the fixed_amps commands (throttle-to-min writes).

    An appliance switched off is locked out of restarting for the rest of
    the current quarter (see ``ApplianceState.peak_shed_quarter``); a
    throttled one gets the post-cut ramp-up hold.
    """
    this_quarter = int((now.timestamp() - quarter_offset) // DEMAND_QUARTER_SECONDS)
    kept: list[str] = []
    kept_amps = 0.0
    commands: list[SetFixedAmps] = []
    decisions: list[ApplianceDecision] = []
    for app in appliances:
        name = app.name
        state = states.setdefault(app.uid, ApplianceState())
        if app.mode == MODE_UNMANAGED:
            decisions.append(ApplianceDecision(
                app.uid, app.entity_on, REASON_UNMANAGED, mode=app.mode,
            ))
            continue
        if not app.entity_on:
            decisions.append(ApplianceDecision(
                app.uid, False, REASON_CRITICAL_OFF, mode=app.mode,
            ))
            continue
        min_a = app.min_amps
        current = app.fixed_amps_value if app.has_fixed_amps else None
        if current is not None and current > min_a:
            # Step down to min and keep it on this cycle.
            state.is_on = True
            state.last_change = now
            state.last_fixed_amps = float(min_a)
            state.last_fixed_amps_change = now
            state.peak_cut_at = now
            commands.append(SetFixedAmps(app.uid, float(min_a)))
            kept.append(app.uid)
            kept_amps += min_a
            decisions.append(ApplianceDecision(
                app.uid, True, REASON_CRITICAL_THROTTLE, mode=app.mode,
                setpoint=float(min_a), draw=float(min_a),
            ))
            _LOGGER.warning(
                "demand CRITICAL: %s throttled %.1f A -> min %d A (will shed if still critical)",
                name, current, min_a,
            )
        elif kept_idle(app):
            # Draws nothing and is set to stay on then: nothing to gain.
            state.is_on = True
            kept.append(app.uid)
            decisions.append(ApplianceDecision(
                app.uid, True, REASON_IDLE_KEPT, mode=app.mode, setpoint=current, draw=0.0,
            ))
        else:
            # Already at min, or no adjustable setpoint: switch off.
            state.is_on = False
            state.last_change = now
            state.forget_setpoint()
            state.peak_shed_quarter = this_quarter
            decisions.append(ApplianceDecision(
                app.uid, False, REASON_CRITICAL_OFF, mode=app.mode,
            ))
            _LOGGER.warning(
                "demand CRITICAL: %s shed (off)%s",
                name, "" if app.has_fixed_amps else " (no adjustable setpoint)",
            )
    return ShedResult(
        kept=kept, kept_amps=kept_amps, fixed_amps_commands=commands,
        decisions=decisions,
    )
