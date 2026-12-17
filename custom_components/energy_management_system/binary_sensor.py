"""Binary sensor platform: quarterly-demand and problem flags, per-appliance force-charge state.

The problem flags mirror the repairs issues that need attention right away,
so an ``alert`` (or any automation) can watch them: a repairs issue is not an
entity.
"""
from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorDeviceClass,
)
from .const import (
    DOMAIN, CONF_NAME, CONF_EV_SOC_SENSOR, CONF_POWER_SENSOR, get_appliances, get_battery,
)
from .entity import EMSEntity, EMSApplianceEntity
from .coordinator import SolarApplianceCoordinator
from .demand_coordinator import QuarterlyDemandCoordinator

# (data key, translation key) for the quarterly-demand warning binary sensors.
_DEMAND_BINARY_SENSORS: list[tuple[str, str]] = [
    ("high", "quarterly_demand_high"),
    ("critical", "quarterly_demand_critical"),
]


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator: SolarApplianceCoordinator = hass.data[DOMAIN][entry.entry_id]
    demand: QuarterlyDemandCoordinator = coordinator.demand_coordinator
    async_add_entities(
        QuarterlyDemandBinarySensor(demand, entry.entry_id, key, translation_key)
        for key, translation_key in _DEMAND_BINARY_SENSORS
    )
    async_add_entities([GridStaleBinarySensor(coordinator)])
    # Per-appliance flags. One call per appliance: config_subentry_id is
    # per-call and ties the entity to the appliance device. Each flag only
    # exists where it can be judged: force-charge needs a car SoC sensor,
    # not-consuming needs a power sensor.
    for app in get_appliances(entry):
        entities = [CommandNotFollowedBinarySensor(coordinator, app)]
        if app.get(CONF_EV_SOC_SENSOR):
            entities.append(EVForceChargingBinarySensor(coordinator, app))
        if app.get(CONF_POWER_SENSOR):
            entities.append(NotConsumingBinarySensor(coordinator, app))
        async_add_entities(entities, config_subentry_id=app["subentry_id"])
    batt = get_battery(entry)
    if batt is not None:
        async_add_entities(
            [BatteryPeakBinarySensor(coordinator, batt)], config_subentry_id=batt["subentry_id"]
        )


class QuarterlyDemandBinarySensor(EMSEntity, BinarySensorEntity):
    """A quarter-hour demand warning flag (High / Critical)."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self,
        coordinator: QuarterlyDemandCoordinator,
        entry_id: str,
        key: str,
        translation_key: str,
    ) -> None:
        super().__init__(coordinator)
        self._key = key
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
    def is_on(self) -> bool:
        return bool(self.coordinator.data and self.coordinator.data.get(self._key))


class EVForceChargingBinarySensor(EMSApplianceEntity, BinarySensorEntity):
    """On while the car-SoC rule overrides this appliance's mode to `forced`.

    "On" means EMS *wants* to force-charge; the charger can still be held off
    by the quarter-hour peak gate — which is exactly the diagnostic needed when
    a plugged-in car isn't charging. Hence no BATTERY_CHARGING device class: it
    would read "Charging" while nothing flows.
    """

    _attr_translation_key = "force_charging"
    _attr_icon = "mdi:ev-station"

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance) -> None:
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_force_charging"

    @property
    def available(self) -> bool:
        # None during the startup warm-up: no decision has been taken yet.
        data = self.coordinator.data
        return bool(
            super().available
            and data
            and data.get("forced_appliance_ids") is not None
        )

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data or {}
        return self._appliance_id in (data.get("forced_appliance_ids") or [])


class NotConsumingBinarySensor(EMSApplianceEntity, BinarySensorEntity):
    """Problem: EMS switched this appliance on, but it isn't drawing anything.

    Set by the core after a grace period (start-up delay), never on a power
    sensor dropout, and not while the car is nearly full — tapering off there
    is normal. Off when EMS isn't commanding (Critical shed, auto-switching
    off); unavailable during the startup warm-up.
    """

    _attr_translation_key = "not_consuming"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance) -> None:
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_not_consuming"

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return bool(
            super().available
            and data
            and data.get("not_consuming_appliance_ids") is not None
        )

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data or {}
        return self._appliance_id in (data.get("not_consuming_appliance_ids") or [])


class GridStaleBinarySensor(EMSEntity, BinarySensorEntity):
    """Problem: none of the grid sensors has reported for a while.

    The same condition as the "grid sensors have stopped reporting" repairs
    issue. While it lasts EMS holds the setpoints and cannot see the
    quarter-hour peak coming. Unavailable until the first cycle has run.
    """

    _attr_translation_key = "grid_stale"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: SolarApplianceCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{DOMAIN}_{coordinator.config_entry.entry_id}_grid_stale"
        )

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.grid_stale is not None

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.grid_stale)


class CommandNotFollowedBinarySensor(EMSApplianceEntity, BinarySensorEntity):
    """Problem: this appliance does not do what EMS commands.

    On while one of the repairs issues "commands are failing", "does not
    follow its on/off command" or "does not follow its ampere setpoint"
    stands for it: the appliance may draw more or less than EMS counts on.
    """

    _attr_translation_key = "command_not_followed"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance) -> None:
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_command_not_followed"

    @property
    def is_on(self) -> bool:
        return self._appliance_id in self.coordinator.command_failing_ids


class BatteryPeakBinarySensor(EMSApplianceEntity, BinarySensorEntity):
    """On while the home battery discharges to keep the quarter under its peak.

    Nothing managed is left to cut, the house alone would end the quarter
    over the High limit (``peak_need`` > 0) and the battery is discharging:
    for the peak itself (its ``peak`` decision), or above its reserve for
    the house, which takes the peak with it.
    ``covers_peak`` says whether it gives all of what the house is over:
    then it holds the quarter, otherwise (at its maximum) it only lowers it
    and the peak warning goes out as without a battery. Unavailable while
    the battery has not been read.
    """

    _attr_translation_key = "battery_peak"
    _attr_icon = "mdi:home-battery"
    _unrecorded_attributes = frozenset({"peak_need", "discharge_power"})

    def __init__(self, coordinator: SolarApplianceCoordinator, batt) -> None:
        super().__init__(coordinator)
        self._appliance_id = batt["subentry_id"]
        self._appliance_name = batt[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_battery_peak"

    @property
    def _battery(self) -> dict | None:
        data = self.coordinator.battery_data
        return data if data and data.get("uid") == self._appliance_id else None

    @property
    def available(self) -> bool:
        return bool(super().available and self._battery)

    @property
    def is_on(self) -> bool:
        data = self._battery
        return bool(data and data.get("peak"))

    @property
    def extra_state_attributes(self):
        data = self._battery
        if not data:
            return None
        return {
            "covers_peak": bool(data.get("covers_peak")),
            "peak_need": data.get("peak_need_w"),
            # As on the status sensor: what the battery reports, not the
            # setpoint.
            "discharge_power": data.get("discharge_w"),
        }
