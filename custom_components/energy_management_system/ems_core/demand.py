"""Quarter-hour (capacity-tariff) demand math for the EMS core — pure."""
from __future__ import annotations

from dataclasses import replace

from .const import (
    DEMAND_QUARTER_SECONDS,
    DEMAND_MAX_POWER_CAP_KW,
    DEMAND_HYSTERESIS_KW,
    DEMAND_HIGH_GATE_MINUTES,
    DEMAND_CRITICAL_GATE_MINUTES,
    DEMAND_PROJECTION_SKIP_SECONDS,
    CRITICAL_HOLD_BACK_SECONDS,
    QUARTER_OFFSET_MAX_SECONDS,
)
from .models import DemandResult


def rest_of_quarter_kw(so_far_kw: float, seconds_remaining: int, limit_kw: float) -> float:
    """Average power the house may draw from now to the quarter's end so the
    quarter ends at ``limit_kw``; never negative."""
    remaining = max(seconds_remaining, 1)
    return max((limit_kw - so_far_kw) * DEMAND_QUARTER_SECONDS / remaining, 0.0)


def reduce_by_kw(power_kw: float, peak_ceiling_kw: float | None) -> float | None:
    """How much (kW) the draw has to come down to end the quarter at the month peak.

    0 while the draw as it is now fits under the month peak (nothing has to
    be switched off: a High then asks for nothing, see
    ``demand_alerts.step_alerts``'s ``fits``). None without a ceiling (the
    first seconds of a quarter).
    """
    if peak_ceiling_kw is None:
        return None
    return max(power_kw - peak_ceiling_kw, 0.0)


def seconds_to_act(
    power_kw: float, peak_ceiling_kw: float | None, seconds_left: float
) -> int | None:
    """How long (s) the house can go on drawing this much before the room is used up.

    ``reduce_by_kw`` says how much has to go, this says how soon: the energy
    still free under the month peak, at the draw as it is now. After that
    even a house that draws nothing ends the quarter over it. 0 once there
    is no room left. None while nothing has to be switched off, and without
    a ceiling (the first seconds of a quarter).
    """
    if peak_ceiling_kw is None or power_kw <= peak_ceiling_kw:
        return None
    return int(max(seconds_left, 0) * max(peak_ceiling_kw, 0.0) / power_kw)


def quarter_room(
    *,
    current_so_far: float,
    power_consumed: float,
    month_max_src: float,
    minimal: float,
    high_safety: float,
    crit_safety: float,
    seconds_done: int,
    shed_safety: float = 0.0,
    aim_safety: float | None = None,
) -> DemandResult:
    """The limits, the estimate and the ceilings of a quarter: what is measured.

    Nothing here depends on what the controller does, so it can be worked
    out before the controller decides, on the same reading. The flags are
    left off: see :func:`quarter_flags`. The arguments are those of
    :func:`compute_demand`.
    """
    seconds_remaining = max(DEMAND_QUARTER_SECONDS - seconds_done, 1)

    month_max = max(month_max_src, minimal)
    high_limit = max(month_max - high_safety, 0.0)
    critical_limit = max(month_max - crit_safety, 0.0)
    shed_limit = max(high_limit - shed_safety, 0.0)
    aim_limit = shed_limit if aim_safety is None else max(high_limit - aim_safety, 0.0)

    estimate = current_so_far + power_consumed * seconds_remaining / DEMAND_QUARTER_SECONDS

    power_to_consume = rest_of_quarter_kw(current_so_far, seconds_remaining, high_limit)
    max_power_to_peak = min(power_to_consume, DEMAND_MAX_POWER_CAP_KW)

    # The ceiling the optimizer scales against for the rest of the quarter
    # (see optimizer.optimize). None in the first DEMAND_PROJECTION_SKIP_SECONDS
    # of a quarter: the current-average source lags the boundary by a few
    # seconds, and the finished quarter's value with ~900 s remaining projects
    # a ceiling that is nonsense in either direction.
    boundary = seconds_done < DEMAND_PROJECTION_SKIP_SECONDS
    projected_ceiling = (
        None if boundary
        else rest_of_quarter_kw(current_so_far, seconds_remaining, shed_limit)
    )
    high_ceiling = (
        None if boundary
        else rest_of_quarter_kw(current_so_far, seconds_remaining, high_limit)
    )
    peak_ceiling = (
        None if boundary
        else rest_of_quarter_kw(current_so_far, seconds_remaining, month_max)
    )
    # At the boundary the aim is the flat rate: a quarter held at the aim
    # limit from its first second ends there, whatever the average says.
    aim_ceiling = (
        aim_limit if boundary
        else rest_of_quarter_kw(current_so_far, seconds_remaining, aim_limit)
    )

    return DemandResult(
        estimate=estimate,
        month_max=month_max,
        high_limit=high_limit,
        critical_limit=critical_limit,
        max_power_to_peak=max_power_to_peak,
        high=False,
        critical=False,
        critical_held=False,
        shed_limit=shed_limit,
        projected_ceiling=projected_ceiling,
        aim_limit=aim_limit,
        aim_ceiling=aim_ceiling,
        high_ceiling=high_ceiling,
        peak_ceiling=peak_ceiling,
    )


def quarter_flags(
    room: DemandResult,
    *,
    current_so_far: float,
    power_consumed: float,
    seconds_done: int,
    minute_in_quarter: int,
    high_on: bool,
    critical_on: bool,
    sheddable_on: bool = False,
    held_seconds: float = 0.0,
    sheddable_kw: float = 0.0,
) -> DemandResult:
    """``room`` with High and Critical judged: what depends on the controller.

    ``room`` comes from :func:`quarter_room` on the same reading; the other
    arguments are those of :func:`compute_demand`, where the rules are
    described.
    """
    seconds_remaining = max(DEMAND_QUARTER_SECONDS - seconds_done, 1)
    estimate, high_limit, critical_limit = room.estimate, room.high_limit, room.critical_limit

    # High / Critical binary states with a measurement-window gate and a kW
    # deadband to avoid flapping.
    if minute_in_quarter < DEMAND_HIGH_GATE_MINUTES:
        high = False
    elif high_on:
        high = estimate >= (high_limit - DEMAND_HYSTERESIS_KW)
    else:
        high = estimate >= high_limit

    # Critical never stands without High (the limits and gate minutes are
    # config and constants; this keeps the order whatever they are).
    if minute_in_quarter < DEMAND_CRITICAL_GATE_MINUTES or not high:
        critical = False
    elif critical_on:
        critical = estimate >= (critical_limit - DEMAND_HYSTERESIS_KW)
    else:
        critical = estimate >= critical_limit

    # The appliance gate: while the controller still has load to shed, both
    # flags are held back — unless Critical has been pending behind the gate
    # for too long, which means the controller is not shedding.
    shed_now_estimate = current_so_far + (
        max(power_consumed - max(sheddable_kw, 0.0), 0.0)
        * seconds_remaining / DEMAND_QUARTER_SECONDS
    )
    critical_held = sheddable_on and critical and shed_now_estimate >= high_limit
    if sheddable_on and not (critical_held and held_seconds >= CRITICAL_HOLD_BACK_SECONDS):
        high = False
        critical = False

    return replace(room, high=high, critical=critical, critical_held=critical_held)


def compute_demand(
    *,
    current_so_far: float,
    power_consumed: float,
    month_max_src: float,
    minimal: float,
    high_safety: float,
    crit_safety: float,
    seconds_done: int,
    minute_in_quarter: int,
    high_on: bool,
    critical_on: bool,
    shed_safety: float = 0.0,
    sheddable_on: bool = False,
    held_seconds: float = 0.0,
    sheddable_kw: float = 0.0,
    aim_safety: float | None = None,
) -> DemandResult:
    """Project quarter-hour demand and derive High/Critical state.

    All power values are kW. ``current_so_far`` is the running average over the
    quarter so far (the shell zeroes it when ``seconds_done`` is 0);
    ``power_consumed`` is the current draw used to project to the quarter's end.
    ``high_on``/``critical_on`` are the previous latched flags (for hysteresis);
    the returned ``high``/``critical`` are the new latch state. ``shed_safety``
    (kW under the High limit) sets the shed limit the projected ceiling aims
    for. ``aim_safety`` (kW under the High limit) sets the aim limit, where
    an appliance with a setpoint steers the quarter; None leaves it at the
    shed limit.

    All three ceilings (shed, aim, High) come from this one call, so they
    share one clock. Derived one from another at different moments they
    drift apart: each term grows with 1/seconds_left, and seconds before the
    end of a quarter the difference of two of them is amps.

    ``sheddable_on`` is True while the controller still has a managed
    appliance drawing power, or has the home battery charging. High then never latches (and a latched High is
    released): High means "a peak risk EMS cannot remove itself", and as long
    as there is load to cut or shed the controller does that instead. Once
    nothing sheddable is left the flag latches on the next cycle if the
    estimate is still at the limit. Critical is held back with it: it never
    stands without High, so it cannot latch either while an appliance is
    still running. The optimizer's own peak gate (projected ceiling, throttle
    to min, shed) is then what removes the load; the Critical backstop only
    comes into play once the controller has nothing active left.

    That hold-back is bounded. ``held_seconds`` is how long the estimate has
    been over the Critical limit with an appliance still running (the shell
    times the returned ``critical_held``). Past CRITICAL_HOLD_BACK_SECONDS
    the optimizer evidently is not shedding — its grid reading disagrees with
    the demand side — so the gate lapses: High and Critical latch together
    and the backstop sheds.

    ``sheddable_kw`` is what those running appliances draw, with what the
    battery charges. The optimizer
    sheds as late as possible: it keeps an appliance on over an estimate far
    above the limits for as long as the house alone still ends the quarter
    under the shed limit. That is not "failing to shed", so the hold-back
    clock only runs once the quarter would end at or over the High limit even
    with that load switched off now — a point a working optimizer never
    reaches, since it sheds at the shed limit below it. With the default of 0
    the clock runs whenever the estimate is over the Critical limit.

    Two steps, which can also be taken apart: :func:`quarter_room` for what
    is measured, :func:`quarter_flags` for what is judged.
    """
    room = quarter_room(
        current_so_far=current_so_far, power_consumed=power_consumed,
        month_max_src=month_max_src, minimal=minimal, high_safety=high_safety,
        crit_safety=crit_safety, seconds_done=seconds_done,
        shed_safety=shed_safety, aim_safety=aim_safety,
    )
    return quarter_flags(
        room, current_so_far=current_so_far, power_consumed=power_consumed,
        seconds_done=seconds_done, minute_in_quarter=minute_in_quarter,
        high_on=high_on, critical_on=critical_on, sheddable_on=sheddable_on,
        held_seconds=held_seconds, sheddable_kw=sheddable_kw,
    )


def quarter_reset_offset(
    previous_kw: float | None,
    current_kw: float,
    updated_ts: float,
    power_kw: float,
) -> float | None:
    """How far the meter's quarter runs behind the clock, from one reset.

    ``previous_kw`` and ``current_kw`` are two successive readings of the
    meter's running quarter average, ``updated_ts`` the epoch time of the
    later one and ``power_kw`` the power drawn now. When the average has
    dropped back (a new quarter began on the meter), the moment it did is the
    time of the reading less what the new average already holds
    (``current / power`` of a quarter), and its distance to the clock's
    quarter boundary is the offset: positive when the meter is late, negative
    when it is early. None when there was no reset, or when it lies further
    than QUARTER_OFFSET_MAX_SECONDS from a boundary (a sensor restart, not a
    quarter).
    """
    if previous_kw is None or previous_kw <= 0 or current_kw < 0:
        return None
    if current_kw >= previous_kw * 0.5:
        return None
    elapsed = 0.0
    if power_kw > 0.05:
        elapsed = min(current_kw * DEMAND_QUARTER_SECONDS / power_kw, 30.0)
    offset = (updated_ts - elapsed) % DEMAND_QUARTER_SECONDS
    if offset > DEMAND_QUARTER_SECONDS / 2:
        offset -= DEMAND_QUARTER_SECONDS
    if abs(offset) > QUARTER_OFFSET_MAX_SECONDS:
        return None
    return offset
