"""Select platform for runtime mode changes (persistent)."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from .const import (
    DOMAIN, CONF_RUNTIME_MODE, CONF_RUNTIME_MODES, CONF_NAME,
    CONF_EV_SOC_SENSOR, CONF_SUN_HOLDBACK, get_appliances,
)
from . import ems_core
from .ems_core import charge_once, holdback
from .entity import EMSApplianceEntity
from .coordinator import SolarApplianceCoordinator

async def async_setup_entry(hass, entry: ConfigEntry, async_add_entities):
    coordinator: SolarApplianceCoordinator = hass.data[DOMAIN][entry.entry_id]
    # One call per appliance: config_subentry_id is per-call, and it is what
    # makes both the appliance device and this entity belong to the subentry.
    for app in get_appliances(entry):
        entities = [
            SolarApplianceModeSelect(coordinator, app),
            ChargeOnceSelect(coordinator, app),
        ]
        # EV chargers also get the sun hold-back switch (off / shadow / on).
        if app.get(CONF_EV_SOC_SENSOR):
            entities.append(SunHoldbackSelect(coordinator, app))
        async_add_entities(entities, config_subentry_id=app["subentry_id"])


class SolarApplianceModeSelect(EMSApplianceEntity, SelectEntity):
    """Persistent mode selector for each appliance."""

    # The appliance device carries the user-provided name, so the entity name is
    # just the translated "Mode" suffix; the same key translates the options.
    _attr_translation_key = "appliance_mode"

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance):
        super().__init__(coordinator)
        self.appliance = appliance
        # The config subentry id: the stable identity for uniqueness/persistence.
        self._appliance_id = appliance["subentry_id"]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_mode"
        self._appliance_name = appliance[CONF_NAME]

    @property
    def options(self) -> list[str]:
        """The modes on offer; ``off_peak`` only with a cheap tariff period."""
        return ems_core.modes_for(self.coordinator.dual_tariff)

    @property
    def current_option(self) -> str:
        """The mode the appliance is run in."""
        return self.coordinator.appliance_mode(self._appliance_id)

    async def async_select_option(self, option: str) -> None:
        """Change mode and save persistently."""
        if option not in self.options:
            return
        # A mode chosen by hand stands: a one-off charge that is waiting or
        # running is dropped.
        if option != self.current_option:
            self.coordinator.cancel_charge_once(self._appliance_id, "mode chosen by hand")

        # Persist to the subentry when available
        if await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id,
            CONF_RUNTIME_MODE,
            option,
            title=self._appliance_name,
        ):
            return

        # If subentry update isn't available or failed, fall back to options to avoid losing user change
        entry = self.coordinator.config_entry
        options = dict(entry.options)
        runtime_modes = dict(options.get(CONF_RUNTIME_MODES, {}))
        runtime_modes[self._appliance_id] = option
        options[CONF_RUNTIME_MODES] = runtime_modes
        # Suppress the reload the update listener would otherwise do: a mode
        # change is applied live via async_refresh, so a full rebuild would only
        # reset coordinator state for no reason (mirrors the coordinator's own
        # options writes).
        if self.hass.config_entries.async_update_entry(entry, options=options):
            self.coordinator.suppress_reloads += 1
        await self.coordinator.async_refresh()


class ChargeOnceSelect(EMSApplianceEntity, SelectEntity):
    """A one-off charge on grid power: off, now, or at the next off-peak period.

    The mode is left as it is: while the charge runs the appliance is driven
    as *Always on*, and the select goes back to ``off`` by itself when the
    charge is done (see ``ems_core.charge_once``). The choice is runtime
    state, kept by the coordinator across restarts.
    """

    _attr_translation_key = "charge_once"
    _attr_icon = "mdi:battery-charging-high"

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance):
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_charge_once"

    @property
    def options(self) -> list[str]:
        """The choices on offer; ``next_off_peak`` only with a cheap tariff period."""
        return charge_once.choices_for(self.coordinator.dual_tariff)

    @property
    def current_option(self) -> str:
        choice = self.coordinator.charge_once_state(self._appliance_id).choice
        return choice if choice in self.options else charge_once.OFF

    @property
    def extra_state_attributes(self) -> dict:
        """Where the charge stands: waiting, active or paused, and since when."""
        state = self.coordinator.charge_once_state(self._appliance_id)
        return {
            "phase": state.phase,
            "started_at": state.started_at.isoformat() if state.started_at else None,
        }

    async def async_select_option(self, option: str) -> None:
        if option not in self.options:
            return
        await self.coordinator.async_set_charge_once(self._appliance_id, option)
        self.async_write_ha_state()


class SunHoldbackSelect(EMSApplianceEntity, SelectEntity):
    """Sun hold-back for an EV charger: off, shadow (plan and review only) or on.

    Persisted in the appliance subentry like the mode, and applied on the
    next cycle without a reload.
    """

    _attr_translation_key = "sun_holdback"
    _attr_icon = "mdi:weather-sunny-alert"
    _attr_options = list(holdback.MODES)

    def __init__(self, coordinator: SolarApplianceCoordinator, appliance):
        super().__init__(coordinator)
        self._appliance_id = appliance["subentry_id"]
        self._appliance_name = appliance[CONF_NAME]
        self._attr_unique_id = f"{DOMAIN}_{self._appliance_id}_sun_holdback"

    @property
    def current_option(self) -> str:
        value = self.coordinator.get_appliance_persistent_setting(
            self._appliance_id, CONF_SUN_HOLDBACK, None, holdback.MODE_OFF
        )
        return value if value in holdback.MODES else holdback.MODE_OFF

    async def async_select_option(self, option: str) -> None:
        if option not in holdback.MODES:
            return
        await self.coordinator.async_set_appliance_persistent_setting(
            self._appliance_id, CONF_SUN_HOLDBACK, option, title=self._appliance_name
        )
        self.async_write_ha_state()
