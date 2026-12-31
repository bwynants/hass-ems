"""Number platform: per-appliance runtime settings (persistent)."""
from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTime

from .const import (
    DOMAIN, CONF_NAME, CONF_EV_SOC_SENSOR, CONF_FORCE_CHARGE_BELOW_SOC,
    DEFAULT_FORCE_CHARGE_BELOW_SOC,
    CONF_CHARGE_ONCE_SOC, CONF_CHARGE_ONCE_HOURS,
    CONF_BATTERY_RESERVE_SOC, CONF_BATTERY_BOOST_SOC, CONF_BATTERY_CRITICAL_SOC,
    get_appliances, get_battery,
)
from .ems_core import battery, charge_once
from .entity import EMSApplianceEntity
from .coordinator import SolarApplianceCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, entry: ConfigEntry, async_add_entities):
    coordinator: SolarApplianceCoordinator = hass.data[DOMAIN][entry.entry_id]
    # One call per appliance (config_subentry_id is per-call, see select.py).
    for app in get_appliances(entry):
        entities = [ChargeOnceHoursNumber(coordinator, app)]
        # Only for EV chargers: the levels are meaningless without a car SoC.
        if app.get(CONF_EV_SOC_SENSOR):
            entities += [
                EVForceChargeBelowSocNumber(coordinator, app),
                ChargeOnceSocNumber(coordinator, app),
            ]
        async_add_entities(entities, config_subentry_id=app["subentry_id"])
    batt = get_battery(entry)
    if batt is not None:
        async_add_entities(
            [
                BatteryReserveSocNumber(coordinator, batt),
                BatteryCriticalSocNumber(coordinator, batt),
                BatteryBoostSocNumber(coordinator, batt),
                ChargeOnceHoursNumber(coordinator, batt),
                ChargeOnceSocNumber(coordinator, batt),
            ],
            config_subentry_id=batt["subentry_id"],
        )


class EVForceChargeBelowSocNumber(EMSApplianceEntity, NumberEntity):
    """Car SoC (%) below which a plugged-in car is charged as `forced`.

    0 (the default) disables the override. Persisted in the appliance subentry
    like the runtime mode, and applied live on the next cycle — no reload.
    """

    _attr_translation_key = "force_charge_below_soc"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:battery-charging-medium"

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance):
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_force_charge_below_soc"

    @property
    def native_value(self) -> float:
        value = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, CONF_FORCE_CHARGE_BELOW_SOC, None, DEFAULT_FORCE_CHARGE_BELOW_SOC,
        )
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(DEFAULT_FORCE_CHARGE_BELOW_SOC)

    async def async_set_native_value(self, value: float) -> None:
        if not await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id,
            CONF_FORCE_CHARGE_BELOW_SOC,
            int(round(value)),
            title=self._appliance_name,
        ):
            _LOGGER.warning(
                "Could not persist force-charge threshold for %s", self._appliance_name
            )
        self.async_write_ha_state()


class _ChargeOnceNumber(EMSApplianceEntity, NumberEntity):
    """A setting of the one-off charge, persisted in the appliance subentry."""

    _conf_key: str
    _default: float

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance):
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_{self._conf_key}"

    @property
    def native_value(self) -> float:
        value = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, self._conf_key, None, self._default,
        )
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(self._default)

    async def async_set_native_value(self, value: float) -> None:
        if not await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id, self._conf_key, int(round(value)),
            title=self._appliance_name,
        ):
            _LOGGER.warning(
                "Could not persist %s for %s", self._conf_key, self._appliance_name
            )
        self.async_write_ha_state()


class ChargeOnceSocNumber(_ChargeOnceNumber):
    """The state of charge (%) at which a one-off charge is done."""

    _conf_key = CONF_CHARGE_ONCE_SOC
    _default = charge_once.DEFAULT_STOP_SOC
    _attr_translation_key = "charge_once_soc"
    _attr_native_min_value = 10
    _attr_native_max_value = 100
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:battery-charging-high"


class ChargeOnceHoursNumber(_ChargeOnceNumber):
    """The longest a one-off charge lasts (hours); 0 is no limit."""

    _conf_key = CONF_CHARGE_ONCE_HOURS
    _default = charge_once.DEFAULT_MAX_HOURS
    _attr_translation_key = "charge_once_hours"
    _attr_native_min_value = 0
    _attr_native_max_value = 48
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:timer-outline"


class BatteryReserveSocNumber(_ChargeOnceNumber):
    """The state of charge (%) the home battery keeps for a quarter-hour peak.

    Below it the battery only discharges for a peak, and is charged back up
    to it before anything else.
    """

    _conf_key = CONF_BATTERY_RESERVE_SOC
    _default = battery.DEFAULT_RESERVE_SOC
    _attr_translation_key = "battery_reserve_soc"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:battery-lock"

    def __init__(self, coordinator: SolarApplianceCoordinator, batt):
        super().__init__(coordinator, batt)
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_battery_reserve_soc"


class BatteryCriticalSocNumber(BatteryReserveSocNumber):
    """The state of charge (%) at which the grid charges the battery in the
    peak tariff period too.

    The reserve is otherwise restored in the cheap period only. 0 (the
    default): never in the peak period. Of no use on a single tariff.
    """

    _conf_key = CONF_BATTERY_CRITICAL_SOC
    _default = 0
    _attr_translation_key = "battery_critical_soc"
    _attr_icon = "mdi:battery-alert-variant-outline"

    def __init__(self, coordinator: SolarApplianceCoordinator, batt):
        super().__init__(coordinator, batt)
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_battery_critical_soc"


class BatteryBoostSocNumber(_ChargeOnceNumber):
    """The state of charge (%) down to which a boost may take the battery.

    A boost is a one-off charge that asked for the battery. It never goes
    under the peak reserve, whatever is set here; unset, it is the reserve.
    """

    _conf_key = CONF_BATTERY_BOOST_SOC
    _default = battery.DEFAULT_RESERVE_SOC
    _attr_translation_key = "battery_boost_soc"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:battery-arrow-down"

    def __init__(self, coordinator: SolarApplianceCoordinator, batt):
        super().__init__(coordinator, batt)
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_battery_boost_soc"

    @property
    def native_value(self) -> float:
        """What is in force: the setting, but never under the reserve."""
        reserve = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, CONF_BATTERY_RESERVE_SOC, None, battery.DEFAULT_RESERVE_SOC
        )
        value = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, CONF_BATTERY_BOOST_SOC, None, reserve
        )
        try:
            return max(float(value), float(reserve))
        except (TypeError, ValueError):
            return float(battery.DEFAULT_RESERVE_SOC)
