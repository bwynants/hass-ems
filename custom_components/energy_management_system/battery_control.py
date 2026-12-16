"""Home battery: the Home Assistant side.

Reads the battery's entities into a ``BatteryInput`` and writes the decided
power to the device. The decision itself is ``ems_core.battery``.

A battery is driven through up to three entities:

* a **power** number: the setpoint in watts;
* a **direction** select (optional): whether that power charges or
  discharges. Without one the power number is taken to be signed, negative
  discharging;
* a **control mode** select (optional): the device's operating mode, with the
  option in which it obeys the setpoint.
"""
from __future__ import annotations

import logging

from homeassistant.core import split_entity_id

from .const import (
    CONF_NAME, CONF_PRIORITY, DEFAULT_PRIORITY, CONF_RUNTIME_MODE,
    CONF_BATTERY_SOC_SENSOR, CONF_BATTERY_CHARGE_POWER_SENSOR,
    CONF_BATTERY_DISCHARGE_POWER_SENSOR, CONF_BATTERY_POWER_ENTITY,
    CONF_BATTERY_DIRECTION_ENTITY, CONF_BATTERY_DIRECTION_CHARGE,
    CONF_BATTERY_DIRECTION_DISCHARGE, CONF_BATTERY_CONTROL_ENTITY,
    CONF_BATTERY_CONTROL_OPTION, CONF_BATTERY_MAX_CHARGE_W,
    CONF_BATTERY_MAX_DISCHARGE_W, CONF_BATTERY_FLOOR_SOC, CONF_BATTERY_FULL_SOC,
    CONF_BATTERY_RESERVE_SOC, MODE_UNMANAGED,
    CONF_BATTERY_EFFICIENCY, CONF_BATTERY_CYCLE_COST, CONF_BATTERY_MIN_DISCHARGE_W,
    CONF_BATTERY_BOOST_SOC,
)
from .helpers import (
    read_number_bounds, read_number_step, read_sensor_optional, read_text,
    UNAVAILABLE_STATES,
)
from .ems_core import battery
from .ems_core.battery import BatteryInput

_LOGGER = logging.getLogger(__name__)

# Used when the power entity publishes no maximum and none is configured.
FALLBACK_MAX_W = 800.0


def _number(raw: dict, key: str, default: float) -> float:
    try:
        return float(raw.get(key, default))
    except (TypeError, ValueError):
        return float(default)


def _available(hass, entity_id: str | None) -> bool:
    if not entity_id:
        return True
    state = hass.states.get(entity_id)
    return state is not None and state.state not in UNAVAILABLE_STATES


def signed_setpoint(raw: dict) -> bool:
    """True when one signed number carries both directions."""
    return not raw.get(CONF_BATTERY_DIRECTION_ENTITY)


def power_limits(hass, raw: dict) -> tuple[float, float, float, float]:
    """``(min, max charge, max discharge, step)`` in watts.

    From the power entity's own bounds, lowered by the configured maxima
    where they are set. A signed entity's minimum is its discharge limit.
    """
    bounds = read_number_bounds(hass, raw.get(CONF_BATTERY_POWER_ENTITY))
    step = read_number_step(hass, raw.get(CONF_BATTERY_POWER_ENTITY)) or 1.0
    if bounds is None:
        low, high = 0.0, None
    else:
        low, high = bounds
    if signed_setpoint(raw):
        min_w = 0.0
        entity_charge = high
        entity_discharge = -low if low < 0 else high
    else:
        min_w = max(0.0, low)
        entity_charge = entity_discharge = high

    def limit(key: str, entity_max: float | None) -> float:
        configured = raw.get(key)
        try:
            configured = float(configured) if configured else None
        except (TypeError, ValueError):
            configured = None
        if configured is None:
            return entity_max if entity_max is not None else FALLBACK_MAX_W
        return configured if entity_max is None else min(configured, entity_max)

    return (
        min_w,
        max(0.0, limit(CONF_BATTERY_MAX_CHARGE_W, entity_charge)),
        max(0.0, limit(CONF_BATTERY_MAX_DISCHARGE_W, entity_discharge)),
        step,
    )


def read_powers(hass, raw: dict) -> tuple[float | None, float | None]:
    """Measured ``(charge, discharge)`` in watts; None where unavailable.

    With only a charge sensor configured it is taken to be signed: positive
    charging, negative discharging.
    """
    charge = read_sensor_optional(hass, raw.get(CONF_BATTERY_CHARGE_POWER_SENSOR))
    discharge_id = raw.get(CONF_BATTERY_DISCHARGE_POWER_SENSOR)
    if not discharge_id:
        if charge is None:
            return None, None
        return max(0.0, charge), max(0.0, -charge)
    discharge = read_sensor_optional(hass, discharge_id)
    if charge is None or discharge is None:
        return None, None
    # Some devices report the discharge as a negative number.
    return max(0.0, charge), abs(discharge)


def build_battery_input(hass, raw: dict, coordinator) -> BatteryInput:
    """Resolve the battery's sensors, config and settings for this cycle."""
    uid = raw["subentry_id"]
    min_w, max_charge, max_discharge, step = power_limits(hass, raw)
    charge_w, discharge_w = read_powers(hass, raw)
    mode = battery.effective_mode(
        raw.get(CONF_RUNTIME_MODE, MODE_UNMANAGED), coordinator.dual_tariff, min_w
    )
    floor = _number(raw, CONF_BATTERY_FLOOR_SOC, battery.DEFAULT_FLOOR_SOC)
    reserve = max(floor, _number(raw, CONF_BATTERY_RESERVE_SOC, battery.DEFAULT_RESERVE_SOC))
    return BatteryInput(
        uid=uid,
        name=raw.get(CONF_NAME, "Battery"),
        mode=mode,
        priority=raw.get(CONF_PRIORITY, DEFAULT_PRIORITY),
        soc=read_sensor_optional(hass, raw.get(CONF_BATTERY_SOC_SENSOR)),
        charge_w=charge_w,
        discharge_w=discharge_w,
        max_charge_w=max_charge,
        max_discharge_w=max_discharge,
        min_w=min_w,
        step_w=step,
        available=all(
            _available(hass, raw.get(key)) for key in (
                CONF_BATTERY_POWER_ENTITY, CONF_BATTERY_DIRECTION_ENTITY,
                CONF_BATTERY_CONTROL_ENTITY,
            )
        ) and bool(raw.get(CONF_BATTERY_POWER_ENTITY)),
        reserve_soc=reserve,
        floor_soc=floor,
        full_soc=_number(raw, CONF_BATTERY_FULL_SOC, battery.DEFAULT_FULL_SOC),
        efficiency=min(1.0, max(0.5, _number(
            raw, CONF_BATTERY_EFFICIENCY, battery.DEFAULT_EFFICIENCY * 100.0
        ) / 100.0)),
        cycle_cost=max(0.0, _number(raw, CONF_BATTERY_CYCLE_COST, battery.DEFAULT_CYCLE_COST)),
        min_discharge_w=max(0.0, _number(
            raw, CONF_BATTERY_MIN_DISCHARGE_W, battery.DEFAULT_MIN_DISCHARGE_W
        )),
        # A boost never takes the battery under its reserve.
        boost_floor_soc=max(reserve, _number(raw, CONF_BATTERY_BOOST_SOC, reserve)),
    )


async def _select(hass, entity_id: str, option: str) -> None:
    await hass.services.async_call(
        split_entity_id(entity_id)[0], "select_option",
        {"entity_id": entity_id, "option": option}, blocking=True,
    )


async def _set_value(hass, entity_id: str, value: float) -> None:
    await hass.services.async_call(
        split_entity_id(entity_id)[0], "set_value",
        {"entity_id": entity_id, "value": value}, blocking=True,
    )


async def async_write_power(hass, raw: dict, power_w: float) -> bool:
    """Make the battery charge (``power_w`` > 0) or discharge (< 0) at that power.

    False when a service call failed. The order matters on a device with a
    separate direction: the power goes to zero before the direction turns,
    so the old power is never applied the wrong way round. A device that was
    in another operating mode is switched to the one that obeys the setpoint
    first; it may still hold a setpoint from an earlier time, which the
    write that follows replaces.
    """
    name = raw.get(CONF_NAME, "battery")
    power_id = raw.get(CONF_BATTERY_POWER_ENTITY)
    if not power_id:
        return False
    try:
        control_id = raw.get(CONF_BATTERY_CONTROL_ENTITY)
        control_option = raw.get(CONF_BATTERY_CONTROL_OPTION)
        if control_id and control_option and read_text(hass, control_id) != control_option:
            _LOGGER.info("%s: switching %s to %s", name, control_id, control_option)
            await _set_value(hass, power_id, 0.0)
            await _select(hass, control_id, control_option)
        direction_id = raw.get(CONF_BATTERY_DIRECTION_ENTITY)
        if not direction_id:
            await _set_value(hass, power_id, power_w)
        else:
            if power_w != 0:
                wanted = raw.get(
                    CONF_BATTERY_DIRECTION_CHARGE if power_w > 0
                    else CONF_BATTERY_DIRECTION_DISCHARGE
                )
                if wanted and read_text(hass, direction_id) != wanted:
                    await _set_value(hass, power_id, 0.0)
                    await _select(hass, direction_id, wanted)
            await _set_value(hass, power_id, abs(power_w))
        _LOGGER.debug("%s: battery power set to %.0f W", name, power_w)
        return True
    except Exception as err:  # noqa: BLE001 - another integration's entities
        _LOGGER.warning("%s: could not set the battery power to %.0f W: %s", name, power_w, err)
        return False
