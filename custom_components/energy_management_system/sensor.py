"""Sensor platform for Energy Management System."""
from __future__ import annotations

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import UnitOfPower, UnitOfElectricCurrent, UnitOfEnergy
from .const import DOMAIN, CONF_NAME, CONF_EV_SOC_SENSOR, DECISION_REASONS, get_appliances
from .entity import EMSEntity, EMSApplianceEntity
from .coordinator import SolarApplianceCoordinator
from .demand_coordinator import QuarterlyDemandCoordinator

# (data key, unique-id suffix, translation key, icon, device class, unit) for
# the value sensors read from the main coordinator: managed consumption and
# spare budget, each in amps and in kW.
_MAIN_SENSORS: list[tuple[str, str, str, str, SensorDeviceClass, str]] = [
    ("managed_amps", "managed_consumption_amps", "managed_consumption_amps", "mdi:power-plug",
     SensorDeviceClass.CURRENT, UnitOfElectricCurrent.AMPERE),
    ("excess_amps", "spare_amps", "spare_amps", "mdi:flash",
     SensorDeviceClass.CURRENT, UnitOfElectricCurrent.AMPERE),
    ("managed_power", "managed_consumption_power", "managed_consumption_power", "mdi:power-plug",
     SensorDeviceClass.POWER, UnitOfPower.KILO_WATT),
    ("excess_kw", "spare_kw", "spare_kw", "mdi:flash",
     SensorDeviceClass.POWER, UnitOfPower.KILO_WATT),
]

# (data key, translation key, extra attributes {attr_name: data_key}) for the
# quarterly-demand power sensors.
_DEMAND_SENSORS: list[tuple[str, str, dict[str, str] | None]] = [
    ("estimate", "quarterly_demand_estimate", None),
    ("month_max", "quarterly_demand_month_max", {"previous_month_max": "previous_month_max"}),
    ("high_limit", "quarterly_demand_high_limit", None),
    ("critical_limit", "quarterly_demand_critical_limit", None),
    ("max_power_to_peak", "max_power_to_peak_limit", None),
    # Proactive peak control (0.7): the limit the projection aims for and the
    # projected grid ceiling for the rest of the quarter (unknown during the
    # first minute of a quarter, when the projection is skipped).
    ("shed_limit", "quarterly_demand_shed_limit", None),
    ("projected_ceiling", "projected_ceiling", None),
    # For a person, once High or Critical is on: what the house may still
    # draw on average to the quarter's end without a new month peak.
    ("peak_ceiling", "peak_ceiling",
     {"power": "power", "reduce_by": "reduce_by", "month_max": "month_max"}),
]


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator: SolarApplianceCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [SolarApplianceStatusSensor(coordinator, entry.entry_id)]
    entities.extend(
        MainValueSensor(coordinator, entry.entry_id, key, uid_suffix, translation_key, icon, device_class, unit)
        for key, uid_suffix, translation_key, icon, device_class, unit in _MAIN_SENSORS
    )
    demand: QuarterlyDemandCoordinator = coordinator.demand_coordinator
    entities.extend(
        QuarterlyDemandSensor(demand, entry.entry_id, key, translation_key, extra_attrs)
        for key, translation_key, extra_attrs in _DEMAND_SENSORS
    )
    async_add_entities(entities)
    # One status sensor per appliance, on the appliance's own device (one call
    # each: config_subentry_id is per-call).
    for app in get_appliances(entry):
        per_appliance: list[SensorEntity] = [ApplianceStatusSensor(coordinator, app)]
        # EV chargers: what tomorrow's sun is expected to put in the car.
        if app.get(CONF_EV_SOC_SENSOR):
            per_appliance.append(ExpectedSunSensor(coordinator, app))
        async_add_entities(per_appliance, config_subentry_id=app["subentry_id"])


class SolarApplianceStatusSensor(EMSEntity, SensorEntity):
    """Main status sensor."""

    _attr_translation_key = "status"
    _attr_native_unit_of_measurement = None
    _attr_icon = "mdi:solar-power"

    def __init__(self, coordinator: SolarApplianceCoordinator, entry_id: str):
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_status"

    @property
    def native_value(self):
        active = self.coordinator.data.get("active_appliances", [])
        return f"{len(active)} active"

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        demand = getattr(self.coordinator.demand_coordinator, "data", None) or {}

        return {
            "excess_amps": data.get("excess_amps"),
            "active_appliances": data.get("active_appliances", []),
            # Appliances currently force-charged by the car-SoC rule.
            "forced_appliances": data.get("forced_appliances", []),
            # Switched on by EMS but not drawing anything (see binary sensors).
            "not_consuming_appliances": data.get("not_consuming_appliances", []),
            # Throttled, cut or shed for the quarter-hour peak this cycle.
            "peak_limited_appliances": data.get("peak_limited_appliances", []),
            "auto_switching": data.get("auto_switching"),
            "demand_high": demand.get("high"),
            "demand_critical": demand.get("critical"),
            # Startup warm-up: control held until the sources report. Exposed so
            # the reason for a quiet controller is visible without the log.
            # Grid sensor unreadable: appliances held at min, nothing started.
            "measurement_lost": bool(data.get("measurement_lost")),
            "warming_up": bool(data.get("warming_up")),
            "warming_up_waiting_on": data.get("warming_up_waiting_on", []),
        }


class ApplianceStatusSensor(EMSApplianceEntity, SensorEntity):
    """Why this appliance is on or off right now.

    The state is the reason code of the core's decision for the appliance
    (``ems_core.const.DECISION_REASONS``), translated for display; the
    attributes carry the numbers the decision was taken on. The history of
    changes is in the diagnostics download (the decision log).
    """

    _attr_translation_key = "appliance_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(DECISION_REASONS)
    _attr_icon = "mdi:comment-question-outline"
    # These move every cycle; keeping them out of the recorder leaves one
    # recorded row per change of the reason instead of one per 10 s.
    _unrecorded_attributes = frozenset(
        {"setpoint_amps", "draw_amps", "available_amps", "wait_seconds"}
    )

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance) -> None:
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_status"

    @property
    def _decision(self) -> dict | None:
        data = self.coordinator.data or {}
        return (data.get("decisions") or {}).get(self._appliance_id)

    @property
    def available(self) -> bool:
        return bool(super().available and self._decision)

    @property
    def native_value(self):
        decision = self._decision
        return decision["reason"] if decision else None

    @property
    def extra_state_attributes(self):
        decision = self._decision
        if not decision:
            return None
        return {
            "on": decision["on"],
            "mode": decision["mode"],
            # When the on/off state or the reason last changed.
            "since": decision["since"],
            "setpoint_amps": decision["setpoint"],
            "draw_amps": decision["draw"],
            "available_amps": decision["available"],
            "wait_seconds": decision["wait_seconds"],
            # The car plugged in (chargers with a connected-car sensor).
            "car": decision.get("car"),
        }


class ExpectedSunSensor(EMSApplianceEntity, SensorEntity):
    """Sun hold-back: the solar energy the car is expected to take (kWh).

    Until the end of the solar day or the needed-by time. Unknown while the
    hold-back is off or has no plan; ``status`` says why. ``grid_charge_until``
    is the state of charge the night charges to from the grid (applied only
    when the hold-back is ``on``), and ``review`` lists the last days: what
    was planned to be left for the sun against what the sun really offered.
    """

    _attr_translation_key = "expected_sun"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:solar-power-variant"
    _unrecorded_attributes = frozenset({"hours", "review"})

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance) -> None:
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_expected_sun"

    @property
    def _plan(self) -> dict | None:
        sun = self.coordinator.sun
        return sun.plans.get(self._appliance_id) if sun is not None else None

    @property
    def native_value(self):
        plan = self._plan
        return plan["expected_kwh"] if plan else None

    @property
    def extra_state_attributes(self):
        plan = self._plan
        if not plan:
            return None
        return {
            "status": plan["status"],
            "mode": plan["mode"],
            # True when the limit below is really applied (mode on, a plan).
            "active": plan["active"],
            "grid_charge_until": plan["grid_soc_limit"],
            "target": plan["target_soc"],
            "need_kwh": plan["need_kwh"],
            "capacity_kwh": plan["capacity_kwh"],
            "needed_by": plan["needed_by"],
            # The share of the solar forecast counted on, and the days of
            # forecast against production it was learned from.
            "forecast_share": plan["forecast_share"],
            "forecast_share_learned": plan["forecast_share_learned"],
            "forecast_days": plan["forecast_days"],
            # The share really in use and where it comes from (`default`,
            # `forecast` or `tuned`), and what the self-tuning uses or would
            # use for the connected car on a day like the coming one.
            "share": plan["share"],
            "share_source": plan["share_source"],
            "tuning": plan["tuning"],
            "tuned_share": plan["tuned_share"],
            "tuned_level": plan["tuned_level"],
            "tuned_nights": plan["tuned_nights"],
            "habit": plan["habit"],
            # Whose habit that is: the connected car's name, or empty for
            # the charger's (any car plugged in).
            "habit_of": plan["habit_of"],
            # The coming days as the workday sensor has them (empty without one).
            "workdays": plan["workdays"],
            "hours": plan["hours"],
            "review": plan["review"],
        }


class MainValueSensor(EMSEntity, SensorEntity):
    """A single value read from the main coordinator's data.

    Covers "Managed Consumption" (draw of the managed appliances) and
    "Spare Amps"/"Spare Power" (gross surplus budget the optimizer allocates
    from), each exposed in amps and in kW.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: SolarApplianceCoordinator,
        entry_id: str,
        key: str,
        uid_suffix: str,
        translation_key: str,
        icon: str,
        device_class: SensorDeviceClass,
        unit: str,
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_translation_key = translation_key
        self._attr_icon = icon
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_{uid_suffix}"

    @property
    def native_value(self):
        if not self.coordinator.data:
            return None
        value = self.coordinator.data.get(self._key)
        # The spare/available budget is a surplus — never show it negative. When
        # importing, the internal excess is negative (a deficit); the optimizer
        # keeps that signed value, but the user-facing sensor reads 0 (no spare).
        if value is not None and self._key in ("excess_amps", "excess_kw"):
            return max(0.0, value)
        return value


class QuarterlyDemandSensor(EMSEntity, SensorEntity):
    """A single quarter-hour demand power value (kW)."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: QuarterlyDemandCoordinator,
        entry_id: str,
        key: str,
        translation_key: str,
        extra_attrs: dict[str, str] | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._extra_attrs = extra_attrs or {}
        self._attr_translation_key = translation_key
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_{key}"

    @property
    def available(self) -> bool:
        return bool(
            super().available
            and self.coordinator.data
            and self.coordinator.data.get("configured")
        )

    @property
    def native_value(self):
        if not self.coordinator.data:
            return None
        return self.coordinator.data.get(self._key)

    @property
    def extra_state_attributes(self):
        if not self._extra_attrs or not self.coordinator.data:
            return None
        return {
            attr: self.coordinator.data.get(data_key)
            for attr, data_key in self._extra_attrs.items()
        }
