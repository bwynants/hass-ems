"""Number platform: per-appliance runtime settings (persistent)."""
from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTime

from .const import (
    DOMAIN, CONF_NAME, CONF_EV_SOC_SENSOR, CONF_FORCE_CHARGE_BELOW_SOC,
    DEFAULT_FORCE_CHARGE_BELOW_SOC, CONF_CHARGE_TARGET_SOC, DEFAULT_CHARGE_TARGET_SOC,
    CONF_CHARGE_ONCE_SOC, CONF_CHARGE_ONCE_HOURS,
    get_appliances,
)
from .ems_core import charge_once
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
                ChargeTargetSocNumber(coordinator, app),
                ChargeOnceSocNumber(coordinator, app),
            ]
        async_add_entities(entities, config_subentry_id=app["subentry_id"])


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


class ChargeTargetSocNumber(EMSApplianceEntity, NumberEntity):
    """The state of charge (%) the car should reach: the sun hold-back's target.

    Only the hold-back uses it: it is what the expected sun is subtracted
    from to get the level the night may charge to from the grid. Persisted in
    the appliance subentry and applied on the next cycle.
    """

    _attr_translation_key = "charge_target_soc"
    _attr_native_min_value = 10
    _attr_native_max_value = 100
    _attr_native_step = 5
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER
    _attr_icon = "mdi:battery-arrow-up"

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance):
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_charge_target_soc"

    @property
    def native_value(self) -> float:
        value = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, CONF_CHARGE_TARGET_SOC, None, DEFAULT_CHARGE_TARGET_SOC,
        )
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(DEFAULT_CHARGE_TARGET_SOC)

    async def async_set_native_value(self, value: float) -> None:
        if not await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id, CONF_CHARGE_TARGET_SOC, int(round(value)),
            title=self._appliance_name,
        ):
            _LOGGER.warning("Could not persist the charge target for %s", self._appliance_name)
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
