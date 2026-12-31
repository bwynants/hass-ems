"""Home battery: the Home Assistant side.

Reads the battery's entities into a ``BatteryInput`` and writes the decided
power to the device. The decision itself is ``ems_core.battery``.

A battery is driven through up to three entities:

* a **power** number: the setpoint in watts;
* a **direction** select (optional): whether that power charges or
  discharges. Without one the power number is taken to be signed, negative
  discharging;
* a **control mode** select (optional): the device's operating mode, with the
  option in which it obeys the setpoint, and optionally the option the
  device is given back in when EMS lets go of it.

``BatteryDriver`` is the one place that knows how those are read and
written. It keeps what it has to remember between cycles: the direction it
last chose, and the setpoint entity's bounds from when it could last be read.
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
    CONF_BATTERY_RESERVE_SOC, CONF_BATTERY_CRITICAL_SOC, MODE_UNMANAGED,
    CONF_BATTERY_EFFICIENCY, CONF_BATTERY_CYCLE_COST, CONF_BATTERY_MIN_DISCHARGE_W,
    CONF_BATTERY_BOOST_SOC, CONF_BATTERY_RELEASE_OPTION, CONF_BATTERY_SETPOINT_SCALE,
    CONF_BATTERY_INVERT_SETPOINT, CONF_BATTERY_INVERT_SENSOR,
    CONF_BATTERY_READBACK_SENSOR, CONF_BATTERY_INVERT_READBACK,
    CONF_BATTERY_CHARGE_ENERGY_SENSOR, CONF_BATTERY_DISCHARGE_ENERGY_SENSOR,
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


def _positive(value) -> float | None:
    """``value`` as a number above 0, or None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _available(hass, entity_id: str | None) -> bool:
    if not entity_id:
        return True
    state = hass.states.get(entity_id)
    return state is not None and state.state not in UNAVAILABLE_STATES


_KWH_PER_UNIT = {"wh": 0.001, "kwh": 1.0, "mwh": 1000.0}


def _read_kwh(hass, entity_id: str | None) -> float | None:
    """An energy sensor's reading in kWh; one without a unit is taken as kWh."""
    if not entity_id:
        return None
    value = read_sensor_optional(hass, entity_id)
    state = hass.states.get(entity_id)
    if value is None or state is None or value < 0:
        return None
    unit = str(state.attributes.get("unit_of_measurement") or "kWh").lower().strip()
    factor = _KWH_PER_UNIT.get(unit)
    return None if factor is None else value * factor


def signed_setpoint(raw: dict) -> bool:
    """True when one signed number carries both directions."""
    return not raw.get(CONF_BATTERY_DIRECTION_ENTITY)


def source_entities(raw: dict) -> list:
    """The battery's entities that must report before control starts.

    Not the setpoint of a battery with an operating-mode select: on some
    devices it only exists while the device is in the mode that obeys it,
    which is the mode EMS has yet to switch it to.
    """
    ids = [
        raw.get(CONF_BATTERY_SOC_SENSOR), raw.get(CONF_BATTERY_CHARGE_POWER_SENSOR),
        raw.get(CONF_BATTERY_DISCHARGE_POWER_SENSOR),
    ]
    if raw.get(CONF_BATTERY_CONTROL_ENTITY) and raw.get(CONF_BATTERY_CONTROL_OPTION):
        ids.append(raw.get(CONF_BATTERY_CONTROL_ENTITY))
    else:
        ids.append(raw.get(CONF_BATTERY_POWER_ENTITY))
    return ids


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


class BatteryDriver:
    """Reads and writes one battery through its entities."""

    def __init__(self, hass) -> None:
        self.hass = hass
        # The direction option this driver last selected. None: not yet, in
        # this run. Some integrations drop a setpoint written before the
        # direction was chosen in the same session, so it is always chosen
        # once, also for 0 W.
        self._direction: str | None = None
        # (low, high, step) of the setpoint entity, in its own unit, from
        # when it could last be read.
        self._bounds: tuple[float, float | None, float] | None = None
        # The setpoint's maximum per direction (W), where it differs
        # between them (see ``_direction_maxima``).
        self._direction_max: dict[str, float] = {}

    # ---- reading -------------------------------------------------------------

    def scale(self, raw: dict) -> float:
        """Watts per unit of the setpoint entity.

        Configured, or from the entity's own unit (kW). An entity in another
        unit (amps, percent) needs the configured figure.
        """
        try:
            configured = float(raw.get(CONF_BATTERY_SETPOINT_SCALE) or 0.0)
        except (TypeError, ValueError):
            configured = 0.0
        if configured > 0:
            return configured
        state = self.hass.states.get(raw.get(CONF_BATTERY_POWER_ENTITY) or "")
        unit = str(state.attributes.get("unit_of_measurement") or "") if state else ""
        return 1000.0 if unit.strip().lower() == "kw" else 1.0

    def engaged(self, raw: dict) -> bool:
        """Whether the device is in the mode that obeys the setpoint."""
        control_id = raw.get(CONF_BATTERY_CONTROL_ENTITY)
        option = raw.get(CONF_BATTERY_CONTROL_OPTION)
        if not control_id or not option:
            return True
        return read_text(self.hass, control_id) == option

    def _direction_maxima(
        self, raw: dict, high: float | None, scale: float
    ) -> tuple[float | None, float | None]:
        """The setpoint's maximum (W) for charging and for discharging, for
        a setpoint with a direction select. ``high`` is its maximum now (W).

        Some integrations give the setpoint the maximum of the direction
        selected now (the Anker SOLIX one: what the device allows charging
        while set to charge, discharging while set to discharge). Read as
        one maximum it would cap the other direction too. So, per
        direction: a ``max_charge_power`` / ``max_discharge_power``
        attribute where the entity has one; otherwise the maximum it showed
        the last time that direction was selected; otherwise its maximum
        now.
        """
        state = self.hass.states.get(raw.get(CONF_BATTERY_POWER_ENTITY) or "")
        if high is not None and state is not None and state.state not in UNAVAILABLE_STATES:
            selected = read_text(self.hass, raw.get(CONF_BATTERY_DIRECTION_ENTITY))
            for key, conf in (("charge", CONF_BATTERY_DIRECTION_CHARGE),
                              ("discharge", CONF_BATTERY_DIRECTION_DISCHARGE)):
                if selected is not None and selected == raw.get(conf):
                    self._direction_max[key] = high
                attr = _positive(state.attributes.get(f"max_{key}_power"))
                if attr is not None:
                    self._direction_max[f"attr_{key}"] = attr * scale

        def pick(key: str) -> float | None:
            for name in (f"attr_{key}", key):
                if name in self._direction_max:
                    return self._direction_max[name]
            return high

        return pick("charge"), pick("discharge")

    def limits(self, raw: dict) -> tuple[float, float, float, float]:
        """``(min, max charge, max discharge, step)`` in watts.

        From the setpoint entity's own bounds, lowered by the configured
        maxima where they are set. A signed entity's minimum is its
        discharge limit. While the entity cannot be read, the bounds it had
        when it last could.
        """
        power_id = raw.get(CONF_BATTERY_POWER_ENTITY)
        bounds = read_number_bounds(self.hass, power_id)
        if bounds is not None:
            self._bounds = (*bounds, read_number_step(self.hass, power_id) or 1.0)
        low, high, step = self._bounds if self._bounds is not None else (0.0, None, 1.0)
        scale = self.scale(raw)
        low, step = low * scale, step * scale
        high = None if high is None else high * scale
        if signed_setpoint(raw):
            if raw.get(CONF_BATTERY_INVERT_SETPOINT) and high is not None:
                low, high = -high, -low
            min_w = 0.0
            entity_charge = high
            entity_discharge = -low if low < 0 else high
        else:
            min_w = max(0.0, low)
            entity_charge, entity_discharge = self._direction_maxima(raw, high, scale)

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

    def read_powers(self, raw: dict) -> tuple[float | None, float | None]:
        """Measured ``(charge, discharge)`` in watts; None where unavailable.

        With only a charge sensor configured it is taken to be signed:
        positive charging, negative discharging, or the other way round
        when the sensor is marked as inverted.
        """
        charge = read_sensor_optional(self.hass, raw.get(CONF_BATTERY_CHARGE_POWER_SENSOR))
        discharge_id = raw.get(CONF_BATTERY_DISCHARGE_POWER_SENSOR)
        if not discharge_id:
            if charge is None:
                return None, None
            if raw.get(CONF_BATTERY_INVERT_SENSOR):
                charge = -charge
            return max(0.0, charge), max(0.0, -charge)
        discharge = read_sensor_optional(self.hass, discharge_id)
        if charge is None or discharge is None:
            return None, None
        # Some devices report either as a negative number.
        return abs(charge), abs(discharge)

    def read_energies(self, raw: dict) -> tuple[float | None, float | None]:
        """The device's lifetime ``(charged, discharged)`` in kWh; None where
        not configured or not readable."""
        return (
            _read_kwh(self.hass, raw.get(CONF_BATTERY_CHARGE_ENERGY_SENSOR)),
            _read_kwh(self.hass, raw.get(CONF_BATTERY_DISCHARGE_ENERGY_SENSOR)),
        )

    def build_input(self, raw: dict, coordinator) -> BatteryInput:
        """Resolve the battery's sensors, config and settings for this cycle."""
        hass = self.hass
        uid = raw["subentry_id"]
        min_w, max_charge, max_discharge, step = self.limits(raw)
        charge_w, discharge_w = self.read_powers(raw)
        mode = battery.effective_mode(
            raw.get(CONF_RUNTIME_MODE, MODE_UNMANAGED), coordinator.dual_tariff, min_w
        )
        floor = _number(raw, CONF_BATTERY_FLOOR_SOC, battery.DEFAULT_FLOOR_SOC)
        reserve = max(floor, _number(raw, CONF_BATTERY_RESERVE_SOC, battery.DEFAULT_RESERVE_SOC))
        # What has to answer for a write to go out: the operating-mode
        # select always; the setpoint and the direction once the device is
        # in the mode that has them.
        available = bool(raw.get(CONF_BATTERY_POWER_ENTITY)) and _available(
            hass, raw.get(CONF_BATTERY_CONTROL_ENTITY)
        )
        if available and self.engaged(raw):
            available = _available(hass, raw.get(CONF_BATTERY_POWER_ENTITY)) and _available(
                hass, raw.get(CONF_BATTERY_DIRECTION_ENTITY)
            )
        # What the device itself holds, where a sensor reads it back.
        setpoint_w = read_sensor_optional(hass, raw.get(CONF_BATTERY_READBACK_SENSOR))
        if setpoint_w is not None and raw.get(CONF_BATTERY_INVERT_READBACK):
            setpoint_w = -setpoint_w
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
            available=available,
            reserve_soc=reserve,
            floor_soc=floor,
            critical_reserve_soc=_number(raw, CONF_BATTERY_CRITICAL_SOC, 0.0),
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
            setpoint_w=setpoint_w,
        )

    # ---- writing -------------------------------------------------------------

    async def async_engage(self, raw: dict) -> bool:
        """Put the device in the mode that obeys the setpoint.

        The setpoint itself follows in the next cycle: on some devices its
        entity only comes to life once the device is in that mode. Whatever
        setpoint the device still holds from an earlier time stands until
        then, at most a cycle.
        """
        name = raw.get(CONF_NAME, "battery")
        control_id = raw.get(CONF_BATTERY_CONTROL_ENTITY)
        option = raw.get(CONF_BATTERY_CONTROL_OPTION)
        try:
            _LOGGER.info("%s: switching %s to %s", name, control_id, option)
            await _select(self.hass, control_id, option)
            self._direction = None
            return True
        except Exception as err:  # noqa: BLE001 - another integration's entities
            _LOGGER.warning("%s: could not switch %s to %s: %s", name, control_id, option, err)
            return False

    def direction_moved(self, raw: dict) -> bool:
        """True when the direction select no longer shows what was last chosen.

        It may move without us: turned by hand, or reset by its integration.
        The Anker SOLIX one keeps the direction only in memory and is back on
        "charge" after a reload; the setpoint in force, written as a
        discharge, then charges. The last choice is forgotten, so the next
        write chooses the direction again.
        """
        direction_id = raw.get(CONF_BATTERY_DIRECTION_ENTITY)
        if not direction_id or self._direction is None:
            return False
        shown = read_text(self.hass, direction_id)
        if shown is None or shown == self._direction:
            return False
        _LOGGER.warning(
            "%s: %s reads %s, not %s as last chosen; choosing it again",
            raw.get(CONF_NAME, "battery"), direction_id, shown, self._direction,
        )
        self._direction = None
        return True

    async def async_write(self, raw: dict, power_w: float) -> bool:
        """Make the battery charge (``power_w`` > 0) or discharge (< 0) at that power.

        False when a service call failed. On a device with a separate
        direction the power goes to zero before the direction turns, so the
        old power is never applied the wrong way round; and the direction is
        chosen before the first setpoint of a run, also for 0 W.
        """
        name = raw.get(CONF_NAME, "battery")
        power_id = raw.get(CONF_BATTERY_POWER_ENTITY)
        if not power_id:
            return False
        scale = self.scale(raw)
        try:
            direction_id = raw.get(CONF_BATTERY_DIRECTION_ENTITY)
            if not direction_id:
                value = -power_w if raw.get(CONF_BATTERY_INVERT_SETPOINT) else power_w
                await _set_value(self.hass, power_id, value / scale)
            else:
                charge = raw.get(CONF_BATTERY_DIRECTION_CHARGE)
                discharge = raw.get(CONF_BATTERY_DIRECTION_DISCHARGE)
                self.direction_moved(raw)
                if power_w > 0:
                    wanted = charge
                elif power_w < 0:
                    wanted = discharge
                else:
                    wanted = self._direction or charge
                if wanted and self._direction != wanted:
                    await _set_value(self.hass, power_id, 0.0)
                    await _select(self.hass, direction_id, wanted)
                    self._direction = wanted
                await _set_value(self.hass, power_id, abs(power_w) / scale)
            _LOGGER.debug("%s: battery power set to %.0f W", name, power_w)
            return True
        except Exception as err:  # noqa: BLE001 - another integration's entities
            _LOGGER.warning(
                "%s: could not set the battery power to %.0f W: %s", name, power_w, err
            )
            return False

    async def async_release(self, raw: dict) -> bool:
        """Let go of the battery: 0 W, then back in its own mode.

        The own mode is the configured release option of the operating-mode
        select; without one the device stays where it is, at 0 W.
        """
        name = raw.get(CONF_NAME, "battery")
        ok = True
        if self.engaged(raw) and _available(self.hass, raw.get(CONF_BATTERY_POWER_ENTITY)):
            ok = await self.async_write(raw, 0.0)
        control_id = raw.get(CONF_BATTERY_CONTROL_ENTITY)
        option = raw.get(CONF_BATTERY_RELEASE_OPTION)
        if control_id and option and _available(self.hass, control_id):
            try:
                _LOGGER.info("%s: giving the battery back: %s to %s", name, control_id, option)
                await _select(self.hass, control_id, option)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("%s: could not switch %s to %s: %s", name, control_id, option, err)
                ok = False
        self._direction = None
        return ok
