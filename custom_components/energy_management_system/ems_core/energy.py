"""Energy/amps calculations for the EMS core — pure functions."""
from __future__ import annotations

from .const import CONNECTION_FACTORS, DEFAULT_MIN_AMPS, MODE_UNMANAGED
from .models import ApplianceInput

# Multipliers to normalise a power reading to watts.
_POWER_UNIT_MULTIPLIERS: dict[str, float] = {
    "w": 1.0,
    "kw": 1000.0,
    "mw": 1_000_000.0,
}


def normalise_power(value: float, unit: str | None) -> float:
    """Convert a power reading to watts based on its unit_of_measurement."""
    if unit is None:
        return value
    return value * _POWER_UNIT_MULTIPLIERS.get(unit.lower().strip(), 1.0)


def calculate_excess_amps(grid_w: float | None, voltage: float) -> float:
    """Excess surplus in amps (signed), from the measured net grid power.

    Import positive, export negative, returned SIGNED: export → positive
    surplus, import → negative. It must stay signed so the managed-consumption
    add-back reconstructs the true gross surplus (solar − house).

    Without a grid reading (the meter dropped out for a cycle) the surplus is
    0: with the add-back the appliances are then offered exactly what they
    draw now, so nothing starts and nothing is cut on a figure that is not
    there. Returns 0 when voltage is unusable.
    """
    if voltage <= 0 or grid_w is None:
        return 0
    return -grid_w / voltage


def kw_to_amps(kw: float | None, voltage: float) -> float | None:
    """A power in kW as amps at ``voltage``; None when either is unusable."""
    if kw is None or voltage <= 0:
        return None
    return kw * 1000.0 / voltage


def connection_amps(fuse_amps: float | None, connection_type: str | None) -> float | None:
    """What a connection carries in all, in amps of one 230 V phase.

    None without a fuse. An unknown type counts as a single phase, the least.
    """
    if fuse_amps is None or fuse_amps <= 0:
        return None
    return fuse_amps * CONNECTION_FACTORS.get(connection_type, 1.0)


def scaled_amps(min_a: float, max_a: float, remaining_amps: float) -> float:
    """Scale amperage to the available excess, clamped between min and max."""
    if remaining_amps >= max_a:
        return float(max_a)
    if remaining_amps <= min_a:
        return float(min_a)
    return float(remaining_amps)


def breakeven(min_amps, cost_peak, cost_offpeak, gain_export):
    """Averaged excess (amps) above which running at peak beats waiting for off-peak.

    ``gain_export`` is the export compensation that applies NOW (the solar the
    appliance would self-consume is otherwise exported at that price), i.e.
    ``EnergyInput.gain_now`` — the peak-period rate, since this gate only
    runs during peak hours.

    Infinite while exporting earns more than the off-peak price: selling the
    sun now and buying back later is then cheaper, however much sun there is.

    Fails CLOSED on a degenerate or negative denominator (export gain at or
    above the peak cost): running at peak can then never beat waiting, so the
    threshold saturates to infinity instead of 0 ("always run").
    """
    if gain_export > cost_offpeak:
        return float("inf")
    denom = cost_peak - gain_export
    if denom > 0.001:
        return min_amps * (cost_peak - cost_offpeak) / denom
    return float("inf")


def actual_amps(app: ApplianceInput) -> float:
    """The appliance's effective draw in amps (never None), for the surplus add-back.

    Prefers the measured power sensor. If a power sensor is configured but
    currently unavailable, falls back to ``min_amps`` — deliberately NOT the
    fixed_amps setpoint: the setpoint is the optimizer's own command, so adding
    it back into the surplus would create a positive-feedback runaway (a stale
    measurement makes add-back = setpoint → higher budget → higher setpoint →
    …, ramping to max). Only when there is NO power sensor does it use the
    setpoint (there the grid reading is the sole feedback, and a healthy grid
    keeps the add-back honest). Falls back to ``min_amps`` last.
    """
    if app.measured_amps is not None:
        return app.measured_amps
    if app.has_power_sensor:
        return app.min_amps if app.min_amps is not None else DEFAULT_MIN_AMPS
    if app.has_fixed_amps and app.fixed_amps_value is not None:
        return app.fixed_amps_value
    return app.min_amps if app.min_amps is not None else DEFAULT_MIN_AMPS


def draw_ahead_amps(appliances: list[ApplianceInput]) -> dict[str, float]:
    """Per appliance: the amps the managed appliances served before it draw.

    That part of the gross surplus is not on offer to it. Appliances are
    served in priority order (lower number first, the given order on a tie).
    """
    ahead: dict[str, float] = {}
    taken = 0.0
    for app in sorted(appliances, key=lambda a: a.priority):
        ahead[app.uid] = taken
        if app.mode != MODE_UNMANAGED and app.entity_on:
            taken += actual_amps(app)
    return ahead


def is_held(app: ApplianceInput) -> bool:
    """Whether the appliance's draw is a held reading, not a live one: its
    power sensor is unavailable, and ``actual_amps`` counts what it last drew
    (or its minimum) so it does not vanish from the appliances' budget."""
    return app.has_power_sensor and not app.measured_live


def held_consumption_amps(appliances: list[ApplianceInput]) -> float:
    """The part of ``managed_consumption_amps`` that is held, not measured.

    Right for the appliances, wrong for the home battery: taken for surplus,
    a draw nobody measures would be charged from the grid as if it were sun.
    """
    return sum(
        actual_amps(app) for app in appliances
        if app.mode != MODE_UNMANAGED and app.entity_on and is_held(app)
    )


def managed_consumption_amps(appliances: list[ApplianceInput]) -> float:
    """Sum the amps managed, switched-on appliances are currently drawing.

    Added back to the net grid-export budget so allocation works from the gross
    surplus. Unmanaged appliances are base load and excluded.
    """
    total = 0.0
    for app in appliances:
        if app.mode == MODE_UNMANAGED:
            continue
        if app.entity_on:
            total += actual_amps(app)
    return total
